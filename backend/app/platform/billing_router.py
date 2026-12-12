"""Play Billing RTDN · 웹 PG(토스) — entitlement 갱신."""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.platform.db import get_platform_db
from app.platform.deps import CurrentUser, get_optional_user, require_user
from app.platform.access import resolve_access
from app.platform import toss_webhook as webhook
from app.platform.entitlements import activate_subscription, create_subscription, list_entitlements, apply_staff_entitlements
from app.platform.toss_client import TossApiError, confirm_payment, log_code, toss_configured
from app.platform.web_subscription import (
    AUTOPAY_TERMS_VERSION,
    ORDER_NAME,
    activate_with_billing_key,
    billing_gate,
    create_billing_pending,
    ensure_toss_customer_key,
    get_web_subscription,
    has_blocking_subscription,
    in_trial,
    set_cancel_at_period_end,
)

router = APIRouter(prefix="/billing", tags=["platform-billing"])
_log = logging.getLogger(__name__)

PLAY_SKU_MAP = {
    "fieldnote_monthly": "fieldnote",
    "fieldnote_yearly": "fieldnote",
    "macro_monthly": "macro",
    "macro_yearly": "macro",
    "bundle_monthly": "bundle",
    "bundle_yearly": "bundle",
}

_LEGACY_PLANS = [
    {"id": "fieldnote_monthly", "product": "fieldnote", "price": 10000, "interval": "month"},
    {"id": "fieldnote_yearly", "product": "fieldnote", "price": 100000, "interval": "year"},
    {"id": "macro_monthly", "product": "macro", "price": 10000, "interval": "month"},
    {"id": "macro_yearly", "product": "macro", "price": 100000, "interval": "year"},
    {"id": "bundle_monthly", "product": "bundle", "price": 15000, "interval": "month"},
    {"id": "bundle_yearly", "product": "bundle", "price": 150000, "interval": "year"},
]
PLANS = [{"id": "ch2_monthly", "product": "bundle", "price": 10000, "interval": "month"}]
PLANS_BY_ID = {p["id"]: p for p in PLANS}
# Historical rows keep their original price in legacy read responses. Not saleable.
_HISTORICAL_PLANS_BY_ID = {p["id"]: p for p in _LEGACY_PLANS + PLANS}


def _play_stub_enabled() -> bool:
    return settings.ch2_deploy_env in {"local", "test"} and settings.play_billing_allow_stub


def _require_play_stub() -> None:
    if not _play_stub_enabled():
        raise HTTPException(410, "play_billing_disabled")


def _single_payment_disabled() -> None:
    raise HTTPException(410, "single_payment_disabled")

class PlayVerifyRequest(BaseModel):
    purchase_token: str = Field(min_length=10)
    product_id: str = Field(min_length=3)
    package_name: str = Field(default="com.ch2data.fieldnote")


class TossPrepareRequest(BaseModel):
    plan_id: str


class TossConfirmRequest(BaseModel):
    paymentKey: str = Field(min_length=8)
    orderId: str = Field(min_length=8)
    amount: int = Field(gt=0)


class TossBillingPrepareRequest(BaseModel):
    plan_id: str
    autopay_consent: bool = False
    terms_version: str = ""


class TossBillingActivateRequest(BaseModel):
    auth_key: str = Field(min_length=8)
    customer_key: str = Field(min_length=2)
    pending_id: str = Field(min_length=8)


class SubscriptionCancelRequest(BaseModel):
    cancel_at_period_end: bool = True


@contextmanager
def _db_errors_hidden(db, route: str):
    """DB 오류를 서버 기본 traceback으로 내보내지 않는다(메시지·바인드값에 빌링키가 실릴 수 있다).

    예외 종류만 로그에 남기고 500 billing_internal_error. ValueError·TossApiError는 그대로 지나간다.
    """
    try:
        yield
    except SQLAlchemyError as exc:
        try:
            db.rollback()
        except Exception as rollback_exc:  # noqa: BLE001
            _log.error("billing db rollback failed route=%s type=%s", route, type(rollback_exc).__name__)
        _log.error("billing db error route=%s type=%s", route, type(exc).__name__)
        raise HTTPException(500, "billing_internal_error") from None


def _period_end_for_plan(plan: dict) -> datetime:
    if plan["interval"] == "year":
        return datetime.now(timezone.utc) + timedelta(days=365)
    return datetime.now(timezone.utc) + timedelta(days=31)


@router.post("/play/verify", dependencies=[Depends(_require_play_stub)])
def verify_play_purchase(
    body: PlayVerifyRequest,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    """Stub grants require both an explicit local/test environment and opt-in."""
    _require_play_stub()
    product = PLAY_SKU_MAP.get(body.product_id)
    if not product:
        raise HTTPException(400, "unknown_product_id")
    period_end = _period_end_for_plan(_HISTORICAL_PLANS_BY_ID.get(body.product_id, {"interval": "month"}))
    external_id = f"{body.package_name}:{body.product_id}:{body.purchase_token[:48]}"
    sub_id = create_subscription(
        db,
        user_id=user.id,
        product=product,
        source="play",
        external_id=external_id,
        period_end=period_end,
    )
    ent = apply_staff_entitlements(user.role, list_entitlements(db, user.id))
    return {"ok": True, "subscription_id": sub_id, "entitlements": ent, "stub": True}


@router.post("/play/rtdn")
async def play_rtdn_webhook(request: Request, db: Session = Depends(get_platform_db)):
    """Google Play Real-time Developer Notifications — 받은 길이만 남긴다(권한 회수는 Play API 연동 후).

    인증 없이 열린 경로다. 알림에 구매 토큰이 실릴 수 있어 본문은 해석하지도 로그에 쓰지도 않는다(FN-017 F-17).
    """
    raw = await request.body()
    _log.info("Play RTDN received bytes=%s", len(raw))
    return {"ok": True}


@router.get("/toss/config")
def toss_config():
    key = (settings.toss_client_key or "").strip()
    return {
        "enabled": toss_configured(),
        "clientKey": key or None,
        "billing": True,
        "play_stub": _play_stub_enabled(),
    }


@router.get("/subscription/me")
def subscription_me(
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    access = resolve_access(db, user)
    sub = get_web_subscription(db, user.id) if access.mode == "legacy" or access.state == "admin" else access.subscription
    ent = access.products
    if not sub:
        return {"active": access.mode == "v2" and access.state in {"trial", "paid", "admin"}, "entitlements": ent}
    plan = _HISTORICAL_PLANS_BY_ID.get(str(sub.get("plan_id") or ""))
    return {
        "active": True if access.mode == "legacy" else access.state in {"trial", "paid", "admin"},
        "product": sub.get("product"),
        "plan_id": sub.get("plan_id"),
        "price": plan["price"] if plan else None,
        "status": sub.get("status"),
        "current_period_end": sub.get("current_period_end") if access.mode == "legacy" else access.period_end,
        "next_billing_at": sub.get("next_billing_at"),
        "cancel_at_period_end": bool(sub.get("cancel_at_period_end")),
        "entitlements": ent,
    }


@router.get("/status")
def billing_status(
    user: CurrentUser | None = Depends(get_optional_user),
    db: Session = Depends(get_platform_db),
):
    result = resolve_access(db, user).status()
    if billing_gate() != "open":
        result["billing_paused"] = True
    return result


@router.post("/subscription/cancel")
def subscription_cancel(
    body: SubscriptionCancelRequest,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    try:
        with _db_errors_hidden(db, "subscription_cancel"):
            ok = set_cancel_at_period_end(db, user.id, body.cancel_at_period_end)
    except ValueError as exc:
        code = str(exc)
        if code in {"review_pending", "billing_key_missing"}:
            raise HTTPException(409, code) from exc
        raise
    if not ok:
        raise HTTPException(404, "active_subscription_not_found")
    return {"ok": True, "cancel_at_period_end": bool(body.cancel_at_period_end)}


@router.post("/toss/billing/prepare")
def toss_billing_prepare(
    body: TossBillingPrepareRequest,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    if billing_gate() != "open":
        raise HTTPException(503, "billing_paused")
    plan = PLANS_BY_ID.get(body.plan_id)
    if not plan:
        raise HTTPException(400, "unknown_plan")
    if settings.ch2_policy_start is None:
        raise HTTPException(503, "policy_start_missing")
    if not toss_configured():
        raise HTTPException(503, "토스 결제 키가 아직 설정되지 않았습니다.")
    with _db_errors_hidden(db, "billing_prepare"):
        # 체험 → 동의 → 기존 구독 순서. 여기서 거절하면 준비 행도 고객키도 만들지 않는다.
        if in_trial(db, user.id):
            raise HTTPException(409, "trial_active")
        if not body.autopay_consent:
            raise HTTPException(400, "autopay_consent_required")
        if body.terms_version != AUTOPAY_TERMS_VERSION:
            raise HTTPException(409, "terms_version_mismatch")
        if has_blocking_subscription(db, user.id):
            raise HTTPException(409, "already_subscribed")
        # 확인 필요 잠금이면 준비 행도 고객키도 만들지 않는다(판정은 create_billing_pending 안, 회원 행 잠금).
        try:
            _, pending_id = create_billing_pending(
                db, user_id=user.id, plan_id=plan["id"], product=plan["product"],
                terms_version=AUTOPAY_TERMS_VERSION,
            )
        except ValueError as exc:
            if str(exc) == "payment_in_progress":
                raise HTTPException(409, "payment_in_progress") from exc
            raise
        customer_key = ensure_toss_customer_key(db, user.id)
    return {
        "clientKey": settings.toss_client_key,
        "customerKey": customer_key,
        "pendingId": pending_id,
        "planId": plan["id"],
        "amount": plan["price"],
        "orderName": ORDER_NAME,
    }


@router.post("/toss/billing/activate")
def toss_billing_activate(
    body: TossBillingActivateRequest,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    if billing_gate() != "open":
        raise HTTPException(503, "billing_paused")
    if not toss_configured():
        raise HTTPException(503, "토스 결제 키가 아직 설정되지 않았습니다.")
    with _db_errors_hidden(db, "billing_activate"):
        return _activate(body, user, db)


def _activate(body: TossBillingActivateRequest, user: CurrentUser, db: Session) -> dict:
    stored = ensure_toss_customer_key(db, user.id)
    if body.customer_key != stored:
        raise HTTPException(403, "customer_key_mismatch")
    row = db.execute(
        text(
            """
            SELECT plan_id FROM subscriptions
            WHERE source = 'web_toss' AND external_id = :ext AND user_id = :uid
            """
        ),
        {"ext": body.pending_id, "uid": user.id},
    ).mappings().first()
    if not row:
        raise HTTPException(404, "pending_not_found")
    plan = PLANS_BY_ID.get(str(row["plan_id"]))
    if not plan:
        raise HTTPException(400, "unknown_plan")
    try:
        result = activate_with_billing_key(
            db,
            user_id=user.id,
            pending_external_id=body.pending_id,
            auth_key=body.auth_key,
            customer_key=body.customer_key,
            amount=plan["price"],
            order_name=ORDER_NAME,
            user_email=user.email,
        )
    except ValueError as exc:
        code = str(exc)
        if code in {"pending_not_found", "not_pending"}:
            raise HTTPException(404, code) from exc
        if code == "forbidden":
            raise HTTPException(403, code) from exc
        if code in {"already_subscribed", "payment_in_progress", "trial_active", "pending_expired"}:
            raise HTTPException(409, code) from exc
        if code == "policy_start_missing":
            raise HTTPException(503, code) from exc
        raise HTTPException(400, code) from exc
    except TossApiError as exc:
        _log.warning("billing activate failed status=%s code=%s", exc.status_code, log_code(exc.code))
        raise HTTPException(400, "toss_billing_failed") from exc
    ent = apply_staff_entitlements(user.role, list_entitlements(db, user.id))
    return {
        "ok": True,
        "subscription_id": result["id"],
        "outcome": result["outcome"],
        "entitlements": ent,
    }


@router.post("/toss/prepare", dependencies=[Depends(_single_payment_disabled)])
def toss_prepare(
    body: TossPrepareRequest,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    _single_payment_disabled()
    if not (settings.toss_client_key or "").strip() or not (settings.toss_secret_key or "").strip():
        raise HTTPException(503, "토스 결제 키가 아직 설정되지 않았습니다.")
    plan = PLANS_BY_ID.get(body.plan_id)
    if not plan or plan["product"] not in {"macro", "bundle"}:
        raise HTTPException(400, "unknown_plan")
    order_id = f"ch2-{user.id}-{plan['id']}-{int(time.time())}"
    create_subscription(
        db,
        user_id=user.id,
        product=plan["product"],
        source="web_toss",
        external_id=order_id,
        period_end=_period_end_for_plan(plan),
        status="pending",
        grant=False,
    )
    return {
        "orderId": order_id,
        "amount": plan["price"],
        "orderName": f"CH2 {plan['product']} {plan['interval']}",
        "customerKey": f"ch2-user-{user.id}",
        "clientKey": settings.toss_client_key,
    }


@router.post("/toss/confirm", dependencies=[Depends(_single_payment_disabled)])
def toss_confirm(
    body: TossConfirmRequest,
    user: CurrentUser = Depends(require_user),
    db: Session = Depends(get_platform_db),
):
    _single_payment_disabled()
    if not (settings.toss_secret_key or "").strip():
        raise HTTPException(503, "토스 시크릿 키가 없습니다.")
    row = db.execute(
        text(
            """
            SELECT id, user_id, product, status
            FROM subscriptions
            WHERE source = 'web_toss' AND external_id = :oid
            """
        ),
        {"oid": body.orderId},
    ).mappings().first()
    if not row:
        raise HTTPException(404, "order_not_found")
    if int(row["user_id"]) != user.id:
        raise HTTPException(403, "forbidden")
    plan_amount = None
    for plan in PLANS:
        if plan["product"] == row["product"] and abs(plan["price"] - body.amount) < 1:
            plan_amount = plan["price"]
            break
    if plan_amount is None or plan_amount != body.amount:
        raise HTTPException(400, "amount_mismatch")
    try:
        confirm_payment(body.paymentKey, body.orderId, body.amount)
    except TossApiError as exc:
        _log.warning("Toss confirm failed status=%s body=%s", exc.status_code, exc.body[:500])
        raise HTTPException(400, "toss_confirm_failed") from exc
    sub_id = activate_subscription(db, external_id=body.orderId, source="web_toss")
    ent = apply_staff_entitlements(user.role, list_entitlements(db, user.id))
    return {"ok": True, "subscription_id": sub_id, "entitlements": ent}


async def _raw_body(request: Request) -> bytes:
    return await request.body()


@router.post("/toss/webhook")
def toss_webhook(
    request: Request,
    raw_body: bytes = Depends(_raw_body),
    db: Session = Depends(get_platform_db),
):
    """토스 웹훅. 이용권을 주지 않는다. 판정은 toss_webhook.py. 일시정지 중에도 처리한다."""
    secret = (settings.toss_webhook_secret or "").strip()
    if not secret:
        raise HTTPException(503, "toss_webhook_not_configured")
    now = datetime.now(timezone.utc)
    if not webhook.signature_ok(
        raw_body,
        request.headers.get(webhook.SIGNATURE_HEADER),
        request.headers.get(webhook.TRANSMISSION_TIME_HEADER),
        secret,
        now=now,
    ):
        raise HTTPException(401, "invalid_webhook_signature")
    try:
        payload = json.loads(raw_body)
    except ValueError as exc:
        raise HTTPException(400, "invalid_payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "invalid_payload")
    status, result = webhook.process_event(db, payload, now=now)
    if status != 200:
        raise HTTPException(status, result)
    return {"ok": True, "result": result}


@router.get("/plans")
def list_plans():
    return {"currency": "KRW", "plans": PLANS}
