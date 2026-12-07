"""웹(토스) 월 구독 — 빌링키 발급·자동 갱신·해지 예약.

청구는 설계 §3.2다. 조회 → 해지 확인 → 청구. 토스 호출은 트랜잭션 밖에서 하고,
반영 UPDATE는 cancel_at_period_end를 건드리지 않는다.
"""

from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.platform import payment_ledger
from app.platform.billing_period import KST, anchor, aware, next_period_end
from app.platform.entitlements import grant_bundle, upsert_entitlement
from app.platform.toss_client import (
    TossApiError,
    charge_billing,
    delete_billing_key,
    get_payment_by_order,
    issue_billing_key,
)

_log = logging.getLogger(__name__)

WEB_MONTH_PLAN_IDS = frozenset({"macro_monthly", "bundle_monthly"})
PLAN_ID = "ch2_monthly"
PRICE_KRW = 10000
ORDER_NAME = "CH2 월 구독"
ADVISORY_NS = 6006
_DECLINED_STATUSES = frozenset({"ABORTED", "EXPIRED", "CANCELED"})
_DECLINE_CODES = frozenset({
    "INVALID_STOPPED_CARD",
    "INVALID_REJECT_CARD",
    "INVALID_CARD_EXPIRATION",
    "INVALID_CARD_NUMBER",
    "INVALID_BILL_KEY_REQUEST",
    "NOT_SUPPORTED_CARD_TYPE",
    "NOT_SUPPORTED_INSTALLMENT_PLAN_CARD_OR_MERCHANT",
    "INVALID_CARD_INSTALLMENT_PLAN",
    "NOT_MATCHES_CUSTOMER_KEY",
    "BELOW_MINIMUM_AMOUNT",
    "NOT_REGISTERED_CARD_COMPANY",
    "NOT_SUPPORTED_MONTHLY_INSTALLMENT_PLAN",
    "INVALID_CARD_LOST_OR_STOLEN",
    "REJECT_CARD_PAYMENT",
    "REJECT_ACCOUNT_PAYMENT",
    "REJECT_CARD_COMPANY",
    "EXCEED_MAX_AUTH_COUNT",
    "KYC_BLOCKED",
})


def period_end_monthly(now: datetime | None = None) -> datetime:
    """옛 31일 계산. 새 청구 기간은 billing_period.py만 쓴다."""
    base = now or datetime.now(timezone.utc)
    return base + timedelta(days=31)


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def order_id_for(sub_id: int, due_at: datetime, created_at: datetime) -> str:
    """구독 행의 created_at만으로 세대를 고정한다. 호출 시각이나 난수를 넣지 않는다."""
    created = aware(created_at).astimezone(timezone.utc)
    micros = (created - _EPOCH) // timedelta(microseconds=1)
    day = aware(due_at).astimezone(KST).strftime("%Y%m%d")
    return f"ch2-{int(sub_id)}-{micros}-{day}"


def trial_end_for(created_at: datetime) -> datetime | None:
    start = settings.ch2_policy_start
    if start is None:
        return None
    return max(aware(created_at), aware(start)) + timedelta(days=30)


def interpret_lookup(*, payment: dict | None = None, error_code: str | None = None, transport: bool = False) -> str:
    if transport:
        return "unknown"
    if error_code == "NOT_FOUND_PAYMENT":
        return "absent"
    if error_code or not payment:
        return "unknown"
    status = str(payment.get("status") or "")
    try:
        amount = int(payment.get("totalAmount"))
    except (TypeError, ValueError):
        amount = None
    if status == "DONE" and amount == PRICE_KRW:
        return "approved"
    if status in _DECLINED_STATUSES:
        return "declined"
    return "unknown"


def interpret_charge_failure(status_code: int, error_code: str | None) -> str:
    if status_code in {400, 403} and error_code in _DECLINE_CODES:
        return "declined"
    return "unknown"


def ensure_toss_customer_key(db: Session, user_id: int) -> str:
    row = db.execute(
        text("SELECT toss_customer_key FROM users WHERE id = :uid"),
        {"uid": user_id},
    ).mappings().first()
    if row and row.get("toss_customer_key"):
        return str(row["toss_customer_key"])
    key = f"ch2.{secrets.token_urlsafe(18)}"
    db.execute(
        text("UPDATE users SET toss_customer_key = :k, updated_at = now() WHERE id = :uid"),
        {"k": key, "uid": user_id},
    )
    db.commit()
    return key


def expire_other_web_subs(db: Session, user_id: int, keep_id: int) -> None:
    """빌링키가 없는 준비 행(R1)만 닫는다. 키 있는 행과 past_due는 남긴다."""
    db.execute(
        text(
            """
            UPDATE subscriptions
            SET status = 'expired', updated_at = now()
            WHERE user_id = :uid AND source = 'web_toss' AND id <> :keep
              AND status = 'pending'
              AND (toss_billing_key IS NULL OR toss_billing_key = '')
            """
        ),
        {"uid": user_id, "keep": keep_id},
    )


def has_blocking_subscription(db: Session, user_id: int) -> bool:
    """해지 예약이 없는 R2/R3가 있으면 새 카드 등록을 막는다."""
    row = db.execute(
        text(
            """
            SELECT id FROM subscriptions
            WHERE user_id = :uid AND source = 'web_toss' AND cancel_at_period_end = FALSE
              AND (
                (status = 'pending' AND toss_billing_key IS NOT NULL AND toss_billing_key <> '')
                OR status = 'active'
              )
            LIMIT 1
            """
        ),
        {"uid": user_id},
    ).first()
    db.rollback()
    return row is not None


def create_billing_pending(
    db: Session,
    *,
    user_id: int,
    plan_id: str,
    product: str,
) -> tuple[int, str]:
    external_id = f"ch2-bill-prep-{user_id}-{int(time.time())}-{secrets.token_hex(4)}"
    row = db.execute(
        text(
            """
            INSERT INTO subscriptions (
                user_id, product, source, external_id, status,
                plan_id, current_period_end, cancel_at_period_end
            )
            VALUES (:uid, :product, 'web_toss', :ext, 'pending', :plan, NULL, FALSE)
            RETURNING id
            """
        ),
        {"uid": user_id, "product": product, "ext": external_id, "plan": plan_id},
    ).mappings().first()
    db.commit()
    return int(row["id"]), external_id


def activate_with_billing_key(
    db: Session,
    *,
    user_id: int,
    pending_external_id: str,
    auth_key: str,
    customer_key: str,
    amount: int,
    order_name: str,
    user_email: str | None,
    now: datetime | None = None,
) -> dict:
    now = aware(now or datetime.now(timezone.utc))
    row = db.execute(
        text(
            """
            SELECT s.id, s.user_id, s.product, s.plan_id, s.status, u.created_at
            FROM subscriptions s
            JOIN users u ON u.id = s.user_id
            WHERE s.source = 'web_toss' AND s.external_id = :ext
            """
        ),
        {"ext": pending_external_id},
    ).mappings().first()
    db.rollback()
    if not row:
        raise ValueError("pending_not_found")
    if int(row["user_id"]) != user_id:
        raise ValueError("forbidden")
    if str(row["status"]) != "pending":
        raise ValueError("not_pending")
    if int(amount) != PRICE_KRW or order_name != ORDER_NAME:
        raise ValueError("plan_not_billable")
    trial_end = trial_end_for(row["created_at"])
    if trial_end is None:
        raise ValueError("policy_start_missing")

    issued = issue_billing_key(auth_key, customer_key)
    billing_key = str(issued.get("billingKey") or "")
    if not billing_key:
        raise ValueError("billing_key_missing")

    def discard_issued_key() -> None:
        try:
            delete_billing_key(billing_key)
        except Exception as exc:  # noqa: BLE001 - cleanup must not replace the user-facing result
            status = exc.status_code if isinstance(exc, TossApiError) else None
            code = exc.code if isinstance(exc, TossApiError) else None
            _log.warning("orphan Toss billing key cleanup failed status=%s code=%s", status, code)

    due = trial_end if now < trial_end else now
    db.execute(text("SELECT 1 FROM users WHERE id = :uid FOR UPDATE"), {"uid": user_id})
    open_row = db.execute(
        text(
            """
            SELECT id FROM subscriptions
            WHERE user_id = :uid AND id <> :sid AND source = 'web_toss'
              AND (
                status = 'active'
                OR (status = 'pending' AND toss_billing_key IS NOT NULL AND toss_billing_key <> '')
              )
            LIMIT 1
            """
        ),
        {"uid": user_id, "sid": int(row["id"])},
    ).first()
    if open_row:
        db.rollback()
        discard_issued_key()
        raise ValueError("already_subscribed")
    saved = db.execute(
        text(
            """
            UPDATE subscriptions
            SET toss_billing_key = :bk, next_billing_at = :due, updated_at = now()
            WHERE id = :sid AND user_id = :uid AND source = 'web_toss' AND status = 'pending'
              AND (toss_billing_key IS NULL OR toss_billing_key = '')
            """
        ),
        {"bk": billing_key, "due": due, "sid": int(row["id"]), "uid": user_id},
    )
    if saved.rowcount != 1:
        db.rollback()
        discard_issued_key()
        raise ValueError("already_subscribed")
    db.commit()
    if now < trial_end:
        return {"id": int(row["id"]), "outcome": "scheduled"}
    outcome = _process_due(db, int(row["id"]), now)
    return {"id": int(row["id"]), "outcome": outcome}


def get_web_subscription(db: Session, user_id: int) -> dict | None:
    row = db.execute(
        text(
            """
            SELECT id, product, plan_id, status, current_period_end,
                   next_billing_at, cancel_at_period_end, created_at
            FROM subscriptions
            WHERE user_id = :uid AND source = 'web_toss'
              AND status IN ('active', 'past_due')
            ORDER BY updated_at DESC
            LIMIT 1
            """
        ),
        {"uid": user_id},
    ).mappings().first()
    if not row:
        return None
    return dict(row)


def set_cancel_at_period_end(db: Session, user_id: int, cancel: bool) -> bool:
    """R2·R3의 해지 예약. 행 잠금이나 토스 호출을 기다리지 않는다."""
    row = db.execute(
        text(
            """
            SELECT id FROM subscriptions
            WHERE user_id = :uid AND source = 'web_toss' AND status IN ('pending', 'active')
              AND (
                status = 'active'
                OR (toss_billing_key IS NOT NULL AND toss_billing_key <> '')
              )
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """
        ),
        {"uid": user_id},
    ).first()
    if not row:
        db.rollback()
        return False
    db.execute(
        text(
            """
            UPDATE subscriptions
            SET cancel_at_period_end = :c, updated_at = now()
            WHERE id = :sid AND user_id = :uid
            """
        ),
        {"c": cancel, "sid": row[0], "uid": user_id},
    )
    db.commit()
    return True


def renew_due_subscriptions(db: Session, *, now: datetime | None = None) -> int:
    """next_billing_at이 지난 R2/R3를 조회 먼저로 처리한다. 반영 건수를 반환한다."""
    now = aware(now or datetime.now(timezone.utc))
    ids = db.execute(
        text(
            """
            SELECT id FROM subscriptions
            WHERE source = 'web_toss'
              AND status IN ('pending', 'active')
              AND toss_billing_key IS NOT NULL AND toss_billing_key <> ''
              AND next_billing_at IS NOT NULL AND next_billing_at <= :now
            ORDER BY id
            """
        ),
        {"now": now},
    ).scalars().all()
    db.rollback()
    granted = 0
    for sub_id in ids:
        if _process_due(db, int(sub_id), now) == "approved":
            granted += 1
    return granted


def _process_due(db: Session, sub_id: int, now: datetime) -> str:
    lock = _acquire_billing_lock(_engine_of(db), sub_id)
    if lock is None:
        return "skipped"
    try:
        loaded = _reread(db, sub_id)
        db.rollback()
        if loaded is None or not _still_due(loaded, now):
            return "skipped"
        row = dict(loaded)
        plan_id = str(row["plan_id"] or "")
        if plan_id != PLAN_ID:
            _log.warning("renew skip sub_id=%s unknown plan_id=%s", sub_id, plan_id)
            return "skipped"
        customer_key = str(row["toss_customer_key"] or "")
        billing_key = str(row["toss_billing_key"] or "")
        if not customer_key or not billing_key:
            _log.warning("renew skip sub_id=%s missing billing customer", sub_id)
            return "skipped"
        if row.get("created_at") is None:
            _log.warning("renew skip sub_id=%s missing created_at", sub_id)
            return "skipped"
        due = aware(row["next_billing_at"])
        order_id = order_id_for(sub_id, due, row["created_at"])
        kind, payment = _lookup(order_id)
        cancel = bool(row["cancel_at_period_end"])
        if kind == "absent" and cancel:
            _mark_expired(db, row, order_id, now)
            return "expired"
        # 원장 행은 이미 일어난 결제(승인·실패)를 확인했거나 승인 호출 직전일 때만 만든다.
        # 원장은 승인 호출보다 먼저 커밋한다. 조회가 불명이면 있는 행만 갱신한다.
        if kind != "unknown":
            payment_ledger.record_attempt(
                db,
                order_id=order_id,
                user_id=int(row["user_id"]),
                subscription_id=sub_id,
                plan_id=plan_id,
                amount_krw=PRICE_KRW,
                kind="first" if str(row["status"]) == "pending" else "renewal",
                at=now,
                reason=f"lookup_{kind}",
                basis="lookup",
            )
            db.commit()
        if kind == "unknown":
            _mark_unknown(db, order_id, now, basis="lookup", reason="lookup_unknown")
            _warn_if_stale(sub_id, order_id, due, now)
            return "unknown"
        if kind == "approved":
            granted = _grant(db, row, order_id, payment=payment, basis="lookup", now=now)
            return "approved" if granted else "unknown"
        if kind == "declined":
            _mark_past_due(db, row, order_id, basis="lookup", code=_failure_code(payment), now=now)
            return "declined"
        try:
            payment = charge_billing(
                billing_key,
                customer_key=customer_key,
                amount=PRICE_KRW,
                order_id=order_id,
                order_name=ORDER_NAME,
                customer_email=str(row["email"] or "") or None,
                idempotency_key=order_id,
            )
        except TossApiError as exc:
            if interpret_charge_failure(exc.status_code, exc.code) == "declined":
                _mark_past_due(db, row, order_id, basis="charge_response", code=str(exc.code), now=now)
                return "declined"
            _mark_unknown(
                db, order_id, now, basis="charge_response", reason=exc.code or f"http_{exc.status_code}"
            )
            _warn_if_stale(sub_id, order_id, due, now)
            return "unknown"
        except httpx.TransportError:
            _mark_unknown(db, order_id, now, basis="charge_response", reason="transport_error")
            _warn_if_stale(sub_id, order_id, due, now)
            return "unknown"
        charged = interpret_lookup(payment=payment)
        if charged == "approved":
            granted = _grant(db, row, order_id, payment=payment, basis="charge_response", now=now)
            return "approved" if granted else "unknown"
        if charged == "declined":
            _mark_past_due(db, row, order_id, basis="charge_response", code=_failure_code(payment), now=now)
            return "declined"
        _mark_unknown(db, order_id, now, basis="charge_response", reason="unconfirmed_response")
        _warn_if_stale(sub_id, order_id, due, now)
        return "unknown"
    finally:
        _release_billing_lock(lock, sub_id)


def _lookup(order_id: str) -> tuple[str, dict | None]:
    try:
        payment = get_payment_by_order(order_id)
    except TossApiError as exc:
        return interpret_lookup(error_code=exc.code), None
    except httpx.TransportError:
        return "unknown", None
    echoed = payment.get("orderId") if isinstance(payment, dict) else None
    if echoed not in (None, "") and str(echoed) != order_id:
        return "unknown", payment
    return interpret_lookup(payment=payment), payment


def _still_due(row, now: datetime) -> bool:
    if str(row["status"]) not in {"pending", "active"}:
        return False
    if not str(row["toss_billing_key"] or ""):
        return False
    due = row["next_billing_at"]
    return due is not None and aware(due) <= now


def _reread(db: Session, sub_id: int):
    return db.execute(
        text(
            """
            SELECT s.id, s.user_id, s.product, s.plan_id, s.status, s.created_at,
                   s.current_period_end, s.next_billing_at, s.cancel_at_period_end,
                   s.toss_billing_key, u.toss_customer_key, u.email, u.created_at AS user_created_at
            FROM subscriptions s
            JOIN users u ON u.id = s.user_id
            WHERE s.id = :sid AND s.source = 'web_toss'
            """
        ),
        {"sid": sub_id},
    ).mappings().first()


def _engine_of(db: Session) -> Engine:
    bind = db.get_bind()
    return bind if isinstance(bind, Engine) else bind.engine


def _acquire_billing_lock(engine: Engine, sub_id: int):
    """잠금만 하는 연결을 풀에 돌려주지 않고 보유한다. 다른 쿼리는 하지 않는다."""
    conn = engine.connect()
    conn.execution_options(isolation_level="AUTOCOMMIT")
    locked = conn.execute(
        text("SELECT pg_try_advisory_lock(:ns, CAST(:sid AS integer))"),
        {"ns": ADVISORY_NS, "sid": int(sub_id)},
    ).scalar()
    if not locked:
        conn.close()
        return None
    return conn


def _release_billing_lock(conn, sub_id: int) -> None:
    try:
        conn.execute(
            text("SELECT pg_advisory_unlock(:ns, CAST(:sid AS integer))"),
            {"ns": ADVISORY_NS, "sid": int(sub_id)},
        )
    finally:
        conn.close()


def _mark_unknown(db: Session, order_id: str, now: datetime, *, basis: str, reason: str) -> None:
    """구독은 그대로 두고 원장에만 미확정을 남긴다."""
    payment_ledger.record_unknown(db, order_id, at=now, basis=basis, reason=reason)
    db.commit()


def _failure_code(payment: dict | None) -> str:
    """실패 코드만 뽑는다. 없으면 결제 상태값을 쓴다."""
    data = payment or {}
    failure = data.get("failure")
    code = failure.get("code") if isinstance(failure, dict) else None
    return str(code or data.get("status") or "declined")


def _approved_at(payment: dict | None, fallback: datetime) -> datetime:
    try:
        return aware(datetime.fromisoformat(str((payment or {}).get("approvedAt"))))
    except ValueError:
        return fallback


def _grant(
    db: Session,
    row,
    order_id: str,
    *,
    payment: dict | None = None,
    basis: str = "charge_response",
    now: datetime | None = None,
) -> bool:
    applied_at = aware(now or datetime.now(timezone.utc))
    payment_key = (payment or {}).get("paymentKey")
    evidence = {
        "at": applied_at,
        "basis": basis,
        "payment_key": str(payment_key) if payment_key else None,
        "approved_at": _approved_at(payment, applied_at),
    }
    trial_end = trial_end_for(row["user_created_at"])
    if trial_end is None:
        _log.error("billing grant skipped sub_id=%s policy_start_missing", row["id"])
        _keep_approval(db, order_id, "grant_failed_policy_start", evidence)
        return False
    due = aware(row["next_billing_at"])
    old_end = aware(row["current_period_end"]) if row["current_period_end"] else due
    period_end = next_period_end(anchor({"created_at": row["created_at"]}, trial_end), old_end)
    try:
        updated = db.execute(
            text(
                """
                UPDATE subscriptions
                SET status = 'active', external_id = :oid, current_period_end = :end,
                    next_billing_at = :end, updated_at = now()
                WHERE id = :sid AND status = :status AND next_billing_at = :due
                """
            ),
            {
                "oid": order_id,
                "end": period_end,
                "sid": int(row["id"]),
                "status": row["status"],
                "due": row["next_billing_at"],
            },
        )
        if updated.rowcount != 1:
            _log.info("billing grant skipped sub_id=%s already applied", row["id"])
            _keep_approval(db, order_id, "grant_failed_not_updated", evidence)
            return False
        sub_id = int(row["id"])
        user_id = int(row["user_id"])
        expire_other_web_subs(db, user_id, sub_id)
        if str(row["product"]) == "bundle":
            grant_bundle(db, user_id=user_id, expires_at=period_end, source_sub_id=sub_id)
        else:
            upsert_entitlement(
                db, user_id=user_id, product=str(row["product"]), expires_at=period_end, source_sub_id=sub_id
            )
        payment_ledger.record_approved(
            db, order_id, period_start=old_end, period_end=period_end, **evidence
        )
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        _log.warning("billing grant conflict sub_id=%s order_id=%s", row["id"], order_id)
        _keep_approval(db, order_id, "grant_failed_conflict", evidence)
        return False


def _keep_approval(db: Session, order_id: str, reason: str, evidence: dict) -> None:
    """반영 트랜잭션을 버리고, 승인 사실만 따로 커밋한다. 구독·이용권은 건드리지 않는다."""
    db.rollback()
    payment_ledger.record_grant_failed(db, order_id, reason=reason, **evidence)
    db.commit()


def _mark_past_due(db: Session, row, order_id: str, *, basis: str, code: str, now: datetime) -> None:
    db.execute(
        text(
            """
            UPDATE subscriptions
            SET status = 'past_due', updated_at = now()
            WHERE id = :sid AND status = :status AND next_billing_at = :due
            """
        ),
        {"sid": int(row["id"]), "status": row["status"], "due": row["next_billing_at"]},
    )
    payment_ledger.record_declined(db, order_id, at=now, basis=basis, code=code)
    db.commit()


def _mark_expired(db: Session, row, order_id: str, now: datetime) -> None:
    updated = db.execute(
        text(
            """
            UPDATE subscriptions
            SET status = 'expired', updated_at = now()
            WHERE id = :sid AND status = :status AND next_billing_at = :due
              AND cancel_at_period_end = TRUE
            """
        ),
        {"sid": int(row["id"]), "status": row["status"], "due": row["next_billing_at"]},
    )
    if updated.rowcount == 1:
        # 이전 시도의 행이 있을 때만 닫힌다. 행이 없으면 만들지 않는다.
        payment_ledger.record_void(db, order_id, at=now, reason="absent_confirmed_cancel", basis="lookup")
    db.commit()


def _warn_if_stale(sub_id: int, order_id: str, due: datetime, now: datetime) -> None:
    if due <= now - timedelta(hours=24):
        _log.warning("billing result unknown for over 24h sub_id=%s order_id=%s", sub_id, order_id)
