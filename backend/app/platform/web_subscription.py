"""웹(토스) 월 구독 — 빌링키 발급·자동 갱신·해지 예약.

청구는 설계 §3.2다. 조회 → 해지 확인 → 청구. 토스 호출은 트랜잭션 밖에서 하고,
반영 UPDATE는 cancel_at_period_end를 건드리지 않는다.
"""

from __future__ import annotations

import logging
import re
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
    log_code,
    charge_billing,
    delete_billing_key,
    get_payment_by_order,
    issue_billing_key,
    order_label,
)

_log = logging.getLogger(__name__)

WEB_MONTH_PLAN_IDS = frozenset({"macro_monthly", "bundle_monthly"})
PLAN_ID = "ch2_monthly"
PRICE_KRW = 10000
ORDER_NAME = "CH2 월 구독"
# 화면(deploy/hub/subscribe/index.html)의 같은 이름 상수와 값이 같아야 한다. 약관이 확정되면 두 곳을 같이 바꾼다.
AUTOPAY_TERMS_VERSION = "2026-12-draft1"
PREPARE_TTL = timedelta(hours=1)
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


# 받는 형식은 하나뿐: YYYY-MM-DDTHH:MM:SS[.f{1,6}](Z|±HH:MM). 숫자는 ASCII만, 시·분·초·오프셋 범위를 여기서 본다.
_RESUMED_AT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(?:\.[0-9]{1,6})?"
    r"(?:Z|[+-](?:0[0-9]|1[0-4]):[0-5][0-9])"
)
OVERDUE_LIMIT = timedelta(hours=48)


def parse_billing_resumed_at(raw: str | None) -> datetime | None:
    """재개 기준 시각 문자열 해석(설정·환경을 읽지 않는다). 결제 문과 billing_report가 같이 쓴다.

    앞뒤 공백 제거 뒤 비면 None. 형식이 _RESUMED_AT 전체 일치가 아니거나 달·일이 틀리면 ValueError.
    """
    value = (raw or "").strip()
    if not value:
        return None
    if not _RESUMED_AT.fullmatch(value):
        raise ValueError("resumed_at_invalid")
    try:
        parsed = datetime.fromisoformat(value)  # 13월·2월 30일 같은 달·일 오류
    except ValueError as exc:
        raise ValueError("resumed_at_invalid") from exc
    if parsed.tzinfo is None:
        raise ValueError("resumed_at_invalid")
    return parsed


def billing_resumed_at() -> datetime | None:
    """CH2_BILLING_RESUMED_AT 해석. 비면 None, 형식 오류면 ValueError."""
    return parse_billing_resumed_at(settings.ch2_billing_resumed_at)


def billing_gate(now: datetime | None = None) -> str:
    """새 출금(신청·갱신)을 열어도 되는가. open이 아니면 막는다."""
    if settings.ch2_billing_paused:
        return "paused"
    try:
        resumed = billing_resumed_at()
    except ValueError:
        return "resumed_at_invalid"
    if resumed is None:
        return "resumed_at_unset"
    if resumed > aware(now or datetime.now(timezone.utc)):
        return "resumed_at_future"
    return "open"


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


def in_trial(db: Session, user_id: int, now: datetime | None = None) -> bool:
    """체험이 끝나기 전인가. 체험 끝 시각과 같으면 False(access.py와 같은 경계).

    회원 created_at만 읽는다. 정책 시행일이 없으면 ValueError("policy_start_missing").
    """
    created_at = db.execute(
        text("SELECT created_at FROM users WHERE id = :uid"),
        {"uid": user_id},
    ).scalar()
    db.rollback()
    if created_at is None:
        return False  # 회원 행이 없으면 준비 행 INSERT가 외래키로 막힌다
    trial_end = trial_end_for(created_at)
    if trial_end is None:
        raise ValueError("policy_start_missing")
    return aware(now or datetime.now(timezone.utc)) < trial_end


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
    # 비어 있을 때만 쓴다. 동시 요청이면 먼저 저장된 값을 모두가 받는다.
    db.execute(
        text(
            """
            UPDATE users SET toss_customer_key = :k, updated_at = now()
            WHERE id = :uid AND (toss_customer_key IS NULL OR toss_customer_key = '')
            """
        ),
        {"k": key, "uid": user_id},
    )
    db.commit()
    stored = db.execute(
        text("SELECT toss_customer_key FROM users WHERE id = :uid"),
        {"uid": user_id},
    ).scalar()
    return str(stored) if stored else key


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
    terms_version: str | None = None,
    now: datetime | None = None,
) -> tuple[int, str]:
    """준비 행. 1시간 안에 만든 빌링키 없는 같은 상품 준비 행이 있으면 그 행을 돌려준다.

    회원 행을 잠그고 판정해 동시 요청에도 행이 하나만 생긴다. 확인 필요 잠금이면
    아무것도 만들지 않고 ValueError("payment_in_progress"). 이미 있는 중복 행은 정리하지 않는다.
    terms_version이 있으면 새 행에도 재사용 행에도 동의 시각(now)과 약관 판을 새로 쓴다.
    """
    consent_at = aware(now or datetime.now(timezone.utc)) if terms_version else None
    db.execute(text("SELECT 1 FROM users WHERE id = :uid FOR UPDATE"), {"uid": user_id})
    if payment_ledger.has_open_review(db, user_id):
        db.rollback()
        raise ValueError("payment_in_progress")
    reusable = db.execute(
        text(
            """
            SELECT id, external_id FROM subscriptions
            WHERE user_id = :uid AND source = 'web_toss' AND status = 'pending'
              AND plan_id = :plan
              AND (toss_billing_key IS NULL OR toss_billing_key = '')
              AND external_id IS NOT NULL
              AND created_at >= now() - INTERVAL '1 hour'
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """
        ),
        {"uid": user_id, "plan": plan_id},
    ).mappings().first()
    if reusable:
        if terms_version:
            # 재사용은 다시 동의한 것이다.
            db.execute(
                text(
                    """
                    UPDATE subscriptions
                    SET autopay_consent_at = :consent_at, autopay_terms_version = :terms
                    WHERE id = :sid
                    """
                ),
                {"consent_at": consent_at, "terms": terms_version, "sid": int(reusable["id"])},
            )
        db.commit()
        return int(reusable["id"]), str(reusable["external_id"])
    external_id = f"ch2-bill-prep-{user_id}-{int(time.time())}-{secrets.token_hex(4)}"
    row = db.execute(
        text(
            """
            INSERT INTO subscriptions (
                user_id, product, source, external_id, status,
                plan_id, current_period_end, cancel_at_period_end,
                autopay_consent_at, autopay_terms_version
            )
            VALUES (:uid, :product, 'web_toss', :ext, 'pending', :plan, NULL, FALSE, :consent_at, :terms)
            RETURNING id
            """
        ),
        {
            "uid": user_id, "product": product, "ext": external_id, "plan": plan_id,
            "consent_at": consent_at, "terms": terms_version or None,
        },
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
            SELECT s.id, s.user_id, s.product, s.plan_id, s.status, u.created_at,
                   s.autopay_consent_at, s.autopay_terms_version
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
    # 아래 거절은 모두 빌링키 발급 호출 전이다. 체험 중에는 카드를 받지 않는다.
    if now < trial_end:
        raise ValueError("trial_active")
    consent_at = row["autopay_consent_at"]
    if consent_at is None or row["autopay_terms_version"] != AUTOPAY_TERMS_VERSION:
        raise ValueError("autopay_consent_required")
    if now - aware(consent_at) > PREPARE_TTL:
        raise ValueError("pending_expired")
    # 빌링키 발급 호출 전에 막는다. 회원 행 잠금 안에서 한 번 더 본다.
    locked = payment_ledger.has_open_review(db, user_id)
    db.rollback()
    if locked:
        raise ValueError("payment_in_progress")

    issued = issue_billing_key(auth_key, customer_key)
    billing_key = str(issued.get("billingKey") or "")
    if not billing_key:
        raise ValueError("billing_key_missing")

    discarded = False

    def discard_issued_key() -> None:
        nonlocal discarded
        if discarded:
            return
        discarded = True
        try:
            delete_billing_key(billing_key)
        except Exception as exc:  # noqa: BLE001 - cleanup must not replace the user-facing result
            status = exc.status_code if isinstance(exc, TossApiError) else None
            code = exc.code if isinstance(exc, TossApiError) else None
            _log.warning("orphan Toss billing key cleanup failed status=%s code=%s", status, log_code(code))

    due = now
    try:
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
        if payment_ledger.has_open_review(db, user_id):
            db.rollback()
            discard_issued_key()
            raise ValueError("payment_in_progress")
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
    except ValueError:
        raise
    except Exception:
        # 저장 커밋 전 DB 오류. 발급된 키가 토스에만 남지 않게 지우고 같은 예외를 올린다.
        try:
            db.rollback()
        except Exception as rollback_exc:  # noqa: BLE001 - 원래 예외를 올린다
            _log.error("activate rollback failed type=%s", type(rollback_exc).__name__)
        discard_issued_key()
        raise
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
    """R2·R3의 해지 예약. 행 잠금이나 토스 호출을 기다리지 않는다.

    해지 신청(True)은 항상 된다(어떤 잠금도 기다리지 않는다). 해지 예약 취소(False)는 회원 행을
    잠근 채 판정·쓰기를 한다. 빌링키가 비었으면(UPDATE 시점 포함) ValueError("billing_key_missing"),
    확인 필요 잠금이면 ValueError("review_pending").
    """
    if not cancel:
        db.execute(text("SELECT 1 FROM users WHERE id = :uid FOR UPDATE"), {"uid": user_id})
    row = db.execute(
        text(
            """
            SELECT id, toss_billing_key FROM subscriptions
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
    if not cancel:
        if not str(row[1] or ""):
            db.rollback()
            raise ValueError("billing_key_missing")
        if payment_ledger.has_open_review(db, user_id):
            db.rollback()
            raise ValueError("review_pending")
    if cancel:
        db.execute(
            text(
                """
                UPDATE subscriptions
                SET cancel_at_period_end = TRUE, updated_at = now()
                WHERE id = :sid AND user_id = :uid
                """
            ),
            {"sid": row[0], "uid": user_id},
        )
        db.commit()
        return True
    undone = db.execute(
        text(
            """
            UPDATE subscriptions
            SET cancel_at_period_end = FALSE, updated_at = now()
            WHERE id = :sid AND user_id = :uid
              AND toss_billing_key IS NOT NULL AND toss_billing_key <> ''
            """
        ),
        {"sid": row[0], "uid": user_id},
    )
    if undone.rowcount != 1:
        db.rollback()
        raise ValueError("billing_key_missing")
    db.commit()
    return True


def renew_due_subscriptions(db: Session, *, now: datetime | None = None) -> int:
    """next_billing_at이 지난 R2/R3를 조회 먼저로 처리한다. 반영 건수를 반환한다.

    구독 하나에서 예외가 나도 다음 구독을 처리한다. 하나라도 예외가 있었으면 모두 처리한 뒤
    첫 예외를 다시 올린다(기존 호출부의 동작). 그 예외에는 renewal_granted(반영 건수)와
    renewal_errors(오류 건수)를 붙인다.
    """
    now = aware(now or datetime.now(timezone.utc))
    gate = billing_gate(now)
    if gate != "open":
        # 갱신 전체 거절. 구독을 읽지도, 토스를 부르지도 않는다.
        _log.error("BILLING_BLOCKED gate=%s", gate)
        return 0
    _expire_keyless_active(db, now)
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
    failures: list[Exception] = []
    for sub_id in ids:
        try:
            if _process_due(db, int(sub_id), now) == "approved":
                granted += 1
        except Exception as exc:  # noqa: BLE001 - one subscription must not stop the others
            failures.append(exc)
            _log.error("renew error sub_id=%s type=%s", sub_id, type(exc).__name__)
            try:
                db.rollback()
            except Exception as rollback_exc:  # noqa: BLE001
                _log.error("renew rollback failed sub_id=%s type=%s", sub_id, type(rollback_exc).__name__)
    if failures:
        first = failures[0]
        first.renewal_granted = granted  # type: ignore[attr-defined]
        first.renewal_errors = len(failures)  # type: ignore[attr-defined]
        raise first
    return granted


def _expire_keyless_active(db: Session, now: datetime) -> None:
    """빌링키가 지워진 active 구독을 기간이 끝난 뒤 expired로 닫는다. 토스·원장·이용권은 건드리지 않는다."""
    closed = db.execute(
        text(
            """
            UPDATE subscriptions
            SET status = 'expired', updated_at = now()
            WHERE source = 'web_toss' AND status = 'active'
              AND (toss_billing_key IS NULL OR toss_billing_key = '')
              AND current_period_end IS NOT NULL AND current_period_end <= :now
            """
        ),
        {"now": now},
    )
    count = closed.rowcount or 0
    db.commit()
    if count >= 1:
        _log.info("renew expired keyless active subscriptions count=%s", count)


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
        ledger_status = payment_ledger.status_of(db, order_id)
        db.rollback()
        kind, payment = _lookup(order_id)
        if ledger_status == "void":
            # 종결한 주문으로는 승인 호출도 반영도 하지 않는다. 승인이 보이면 표시만 남긴다.
            if kind == "approved":
                payment_ledger.flag_approval_after_void(db, order_id, at=now, basis="lookup")
                db.commit()
            _log.warning("BILLING_REVIEW void_order sub_id=%s order=%s", sub_id, order_label(order_id))
            return "blocked"
        cancel = bool(row["cancel_at_period_end"])
        if kind == "absent":
            # 새 출금 허용 조건(설계 §3.1). 순서: 문 → 해지 예약 → 재개 전 → 48시간 → 확인 필요 잠금 → 재확인.
            gate = billing_gate(now)
            if gate != "open":
                _log.error("BILLING_BLOCKED gate=%s sub_id=%s", gate, sub_id)
                return "blocked"
            if cancel:
                if _mark_expired(db, row, order_id, now):
                    _drop_billing_key(db, sub_id, billing_key)
                return "expired"
            resumed = billing_resumed_at()
            reason = None
            if resumed is not None and due < resumed:
                reason = "before_resume"
            elif now - due > OVERDUE_LIMIT:
                reason = "overdue_48h"
            if reason is not None:
                if _mark_expired(db, row, order_id, now, reason=reason, require_cancel=False):
                    _drop_billing_key(db, sub_id, billing_key)
                return "expired"
            # 새 승인 호출 직전. 회원 행 잠금 → 확인 필요 판정 → 재확인 → 시도 기록 → 커밋을 한 트랜잭션으로 한다.
            # 웹훅의 취소 반영도 같은 회원 행을 잡으므로 둘 중 먼저 커밋한 쪽이 이긴다.
            # 시도 커밋이 먼저면 이 주문의 승인 호출은 나가고, 신호는 다음 주문부터 막는다.
            db.execute(text("SELECT 1 FROM users WHERE id = :uid FOR UPDATE"), {"uid": int(row["user_id"])})
            if payment_ledger.has_open_review(db, int(row["user_id"]), current_order_id=order_id):
                db.rollback()
                _log.warning("BILLING_REVIEW blocked sub_id=%s order=%s", sub_id, order_label(order_id))
                return "blocked"
            # 결제가 있었던 주문이면 거래 없음이라는 답을 믿지 않는다.
            recorded = payment_ledger.status_of(db, order_id)
            if recorded in ("approved", "partial_canceled", "canceled"):
                db.rollback()
                _log.warning(
                    "BILLING_REVIEW paid_order sub_id=%s order=%s ledger=%s", sub_id, order_label(order_id), recorded
                )
                return "blocked"
            # 조회(최대 30초) 동안 바뀐 해지 예약·상태·빌링키를 시도 기록 전에 다시 본다.
            fresh = db.execute(
                text(
                    """
                    SELECT status, next_billing_at, cancel_at_period_end, toss_billing_key
                    FROM subscriptions WHERE id = :sid
                    """
                ),
                {"sid": sub_id},
            ).mappings().first()
            if (
                fresh is None
                or str(fresh["status"]) != str(row["status"])
                or fresh["next_billing_at"] is None
                or aware(fresh["next_billing_at"]) != due
                or str(fresh["toss_billing_key"] or "") != billing_key
            ):
                db.rollback()
                return "skipped"
            if bool(fresh["cancel_at_period_end"]):
                db.rollback()
                if _mark_expired(db, row, order_id, now):
                    _drop_billing_key(db, sub_id, billing_key)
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
            if payment.get("status") == "CANCELED":
                return _close_canceled(db, row, order_id, payment, basis="lookup", now=now)
            if _mark_past_due(db, row, order_id, basis="lookup", code=_failure_code(payment), now=now):
                _drop_billing_key(db, sub_id, billing_key)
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
                if _mark_past_due(db, row, order_id, basis="charge_response", code=str(exc.code), now=now):
                    _drop_billing_key(db, sub_id, billing_key)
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
            if payment.get("status") == "CANCELED":
                return _close_canceled(db, row, order_id, payment, basis="charge_response", now=now)
            if _mark_past_due(db, row, order_id, basis="charge_response", code=_failure_code(payment), now=now):
                _drop_billing_key(db, sub_id, billing_key)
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
        # 거래 없음은 HTTP 404 + NOT_FOUND_PAYMENT일 때만. 장애 응답에 같은 코드가 와도 불명(새 승인 호출 금지).
        if exc.status_code == 404 and exc.code == "NOT_FOUND_PAYMENT":
            return "absent", None
        return "unknown", None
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
    """예외를 밖으로 올리지 않는다. 해제 SQL이 실패하면 세션 잠금이 남았을 수 있으니 연결을 풀에 돌려주지 않고 버린다."""
    try:
        released = conn.execute(
            text("SELECT pg_advisory_unlock(:ns, CAST(:sid AS integer))"),
            {"ns": ADVISORY_NS, "sid": int(sub_id)},
        ).scalar()
    except Exception as exc:  # noqa: BLE001 - 끝난 결제 처리 결과를 예외로 덮지 않는다
        _log.error("billing lock release failed sub_id=%s type=%s", sub_id, type(exc).__name__)
        try:
            conn.invalidate()
        except Exception as inv_exc:  # noqa: BLE001
            _log.error("billing lock invalidate failed sub_id=%s type=%s", sub_id, type(inv_exc).__name__)
        try:
            conn.close()
        except Exception as close_exc:  # noqa: BLE001
            _log.error("billing lock close failed sub_id=%s type=%s", sub_id, type(close_exc).__name__)
        return
    if released is False:
        _log.warning("billing lock not held at release sub_id=%s", sub_id)
    try:
        conn.close()
    except Exception as close_exc:  # noqa: BLE001
        _log.error("billing lock close failed sub_id=%s type=%s", sub_id, type(close_exc).__name__)


def _mark_unknown(db: Session, order_id: str, now: datetime, *, basis: str, reason: str) -> None:
    """구독은 그대로 두고 원장에만 미확정을 남긴다."""
    payment_ledger.record_unknown(db, order_id, at=now, basis=basis, reason=reason)
    db.commit()


def _failure_code(payment: dict | None) -> str:
    """원장에 적을 실패 코드. 아는 코드만 그대로 쓰고, 아니면 결제 상태값이다. 바깥 값은 남기지 않는다."""
    data = payment or {}
    failure = data.get("failure")
    code = failure.get("code") if isinstance(failure, dict) else None
    if isinstance(code, str) and code in _DECLINE_CODES:
        return code
    status = data.get("status")
    return status if status in ("ABORTED", "EXPIRED") else "declined"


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


def _mark_past_due(db: Session, row, order_id: str, *, basis: str, code: str, now: datetime) -> bool:
    """확실한 실패를 반영한다. 구독 행이 실제로 past_due가 됐으면 True."""
    updated = db.execute(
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
    return updated.rowcount == 1


def _close_canceled(db: Session, row, order_id: str, payment: dict, *, basis: str, now: datetime) -> str:
    """승인된 뒤 전액 취소된 결제. 구독은 실패처럼 past_due로 끝내고, 원장에는 승인과 전액 취소를 적는다.

    구독과 원장은 한 트랜잭션이다. 전액 취소로 확인되지 않거나 하나라도 어긋나면 아무것도 닫지 않고 미확정으로 둔다.
    """
    sub_id = int(row["id"])
    period_end = db.execute(
        text("SELECT period_end FROM payment_ledger WHERE order_id = :oid"), {"oid": order_id}
    ).scalar()
    db.rollback()
    if period_end is not None:
        _log.warning("BILLING_REVIEW canceled_after_grant sub_id=%s order=%s", sub_id, order_label(order_id))
        return "blocked"
    closed = ended = False
    if _is_full_cancel(payment, order_id):
        payment_key = payment.get("paymentKey")
        try:
            updated = db.execute(
                text(
                    """
                    UPDATE subscriptions
                    SET status = 'past_due', updated_at = now()
                    WHERE id = :sid AND status = :status AND next_billing_at = :due
                    """
                ),
                {"sid": sub_id, "status": row["status"], "due": row["next_billing_at"]},
            )
            payment_ledger.record_grant_failed(
                db, order_id, at=now, basis=basis, reason="grant_failed_canceled",
                payment_key=str(payment_key) if payment_key else None, approved_at=_approved_at(payment, now),
            )
            payment_ledger.record_cancel(
                db, order_id, to_status="canceled", cancel_total_krw=PRICE_KRW,
                canceled_at=_last_canceled_at(payment, now), at=now, basis=basis, actor="system",
            )
            # 이미 전액 취소로 적힌 행이면 위 두 함수는 아무것도 바꾸지 않는다. 바꾼 수가 아니라 끝 상태를 본다.
            ledger = db.execute(
                text("SELECT status, cancel_total_krw, review_needed FROM payment_ledger WHERE order_id = :oid"),
                {"oid": order_id},
            ).first()
            closed = ledger is not None and tuple(ledger) == ("canceled", PRICE_KRW, False)
            if closed:
                db.commit()
                ended = updated.rowcount == 1
            else:
                db.rollback()
        except Exception as exc:  # noqa: BLE001 - 되돌리고 미확정으로 남긴다. 다음 실행이 다시 조회한다
            closed = False
            db.rollback()
            _log.error("billing cancel close failed sub_id=%s type=%s", sub_id, type(exc).__name__)
    if not closed:
        # 다음 조회가 거래 없음으로 바뀌어도 다시 청구하지 않게 표시를 켠다. 커밋은 아래 미확정 기록과 함께 한다.
        payment_ledger.flag_cancel_signal(db, order_id, at=now, basis=basis, actor="system")
        _mark_unknown(db, order_id, now, basis=basis, reason="canceled_unconfirmed")
        _warn_if_stale(sub_id, order_id, aware(row["next_billing_at"]), now)
        return "unknown"
    if ended:
        _drop_billing_key(db, sub_id, str(row["toss_billing_key"] or ""))
    return "declined"


def _is_full_cancel(payment: dict, order_id: str) -> bool:
    """이 주문의 10,000원이 전액 취소됐다고 앞뒤가 맞게 답했는가."""
    from app.platform import billing_report  # 그쪽이 이 모듈을 쓰므로 부를 때 가져온다

    total = payment.get("totalAmount")
    if not (
        payment.get("orderId") in (None, "", order_id)
        and type(total) is int
        and total == PRICE_KRW
        and billing_report._consistent_cancel_total(payment, "CANCELED") == PRICE_KRW
    ):
        return False
    # 같은 취소 거래가 두 번 적힌 응답은 합을 믿을 수 없다. 키가 없는 항목은 세지 않는다.
    keys = [key for item in payment["cancels"] if isinstance(key := item.get("transactionKey"), str) and key]
    return len(keys) == len(set(keys))


def _last_canceled_at(payment: dict, fallback: datetime) -> datetime:
    """가장 늦은 취소 시각. 항목 순서를 믿지 않는다. 하나라도 읽지 못하면 fallback."""
    try:
        return max(aware(datetime.fromisoformat(item["canceledAt"])) for item in payment["cancels"])
    except (KeyError, TypeError, ValueError):  # TypeError: 문자열이 아닌 값
        return fallback


def _mark_expired(
    db: Session,
    row,
    order_id: str,
    now: datetime,
    *,
    reason: str = "absent_confirmed_cancel",
    require_cancel: bool = True,
) -> bool:
    """청구 없이 expired로 닫는다. 구독 행이 실제로 바뀌었으면 True.

    해지 예약 길은 cancel_at_period_end = TRUE를 조건으로 하고, 재개 전·48시간 길(require_cancel=False)은
    id·status·next_billing_at만 본다.
    """
    cancel_clause = "AND cancel_at_period_end = TRUE" if require_cancel else ""
    updated = db.execute(
        text(
            f"""
            UPDATE subscriptions
            SET status = 'expired', updated_at = now()
            WHERE id = :sid AND status = :status AND next_billing_at = :due
              {cancel_clause}
            """
        ),
        {"sid": int(row["id"]), "status": row["status"], "due": row["next_billing_at"]},
    )
    applied = updated.rowcount == 1
    if applied:
        # 이전 시도의 행이 있을 때만 닫힌다. 행이 없으면 만들지 않는다.
        payment_ledger.record_void(db, order_id, at=now, reason=reason, basis="lookup")
    db.commit()
    return applied


def _drop_billing_key(db: Session, sub_id: int, billing_key: str) -> None:
    """끝난 구독(expired·past_due)의 빌링키를 토스에서 지우고, 성공하면 DB에서도 비운다.

    상태·원장 커밋 뒤, 트랜잭션 밖에서(구독 잠금은 쥔 채) 부른다. 실패하면 키를 DB에 두고 로그 한 줄만 남긴다.
    재시도하지 않고 예외를 올리지 않는다. 빌링키 값은 로그에 쓰지 않는다.
    """
    if not billing_key:
        return
    try:
        delete_billing_key(billing_key)
    except Exception as exc:  # noqa: BLE001 - 결제 처리 결과를 삭제 실패로 덮지 않는다
        status = exc.status_code if isinstance(exc, TossApiError) else None
        code = exc.code if isinstance(exc, TossApiError) else None
        _log.warning(
            "BILLING_REVIEW billing_key_delete_failed sub_id=%s status=%s code=%s",
            sub_id, status, log_code(code),
        )
        return
    try:
        db.execute(
            text(
                """
                UPDATE subscriptions
                SET toss_billing_key = NULL, updated_at = now()
                WHERE id = :sid AND toss_billing_key = :bk AND status IN ('expired', 'past_due')
                """
            ),
            {"sid": int(sub_id), "bk": billing_key},
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        _log.warning("BILLING_REVIEW billing_key_clear_failed sub_id=%s type=%s", sub_id, type(exc).__name__)
        try:
            db.rollback()
        except Exception as rollback_exc:  # noqa: BLE001
            _log.error("billing key clear rollback failed sub_id=%s type=%s", sub_id, type(rollback_exc).__name__)


def _warn_if_stale(sub_id: int, order_id: str, due: datetime, now: datetime) -> None:
    if due <= now - timedelta(hours=24):
        _log.warning("billing result unknown for over 24h sub_id=%s order_id=%s", sub_id, order_label(order_id))
