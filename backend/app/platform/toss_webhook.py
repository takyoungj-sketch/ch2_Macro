"""토스 웹훅 판정. 설계 PAY-P1 §3 S15, PAY-P5A 지시서 1.

불변 규칙: 웹훅은 이용권을 주지 않는다. 구독을 active로 만들지 않는다. 원장 status를 바꾸지 않는다.
본문은 믿지 않는다. 결제 상태 변경은 주문번호만 꺼내 토스 조회로 확인한다.

서명(토스 문서 webhook-events): tosspayments-webhook-signature 의 각 "v1:" 값을 base64로 풀어
HMAC-SHA256("{본문}:{tosspayments-webhook-transmission-time}", 보안 키)와 비교한다.
문서가 해시 출력의 인코딩(원시 바이트/hex)을 밝히지 않아 두 형태를 모두 받는다. 둘 다 같은 키의 HMAC이다.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.platform import payment_ledger
from app.platform.billing_period import KST
from app.platform.toss_client import TossApiError, get_payment_by_order
from app.platform.web_subscription import _acquire_billing_lock, _engine_of, _release_billing_lock

_log = logging.getLogger(__name__)

SIGNATURE_HEADER = "tosspayments-webhook-signature"
TRANSMISSION_TIME_HEADER = "tosspayments-webhook-transmission-time"
MAX_SKEW = timedelta(minutes=5)
PAYMENT_STATUS_CHANGED = "PAYMENT_STATUS_CHANGED"
BILLING_DELETED = "BILLING_DELETED"
_CANCEL_STATUSES = frozenset({"CANCELED", "PARTIAL_CANCELED"})
ACTOR = "webhook"
BASIS = "webhook_lookup"


def _tail(order_id: str) -> str:
    return str(order_id)[-6:]


def parse_transmission_time(value: str | None) -> datetime | None:
    """문서가 형식을 밝히지 않는다. 숫자면 epoch(초 또는 밀리초), 아니면 ISO 8601(오프셋 없으면 KST)."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        number = int(raw)
        seconds = number / 1000 if number > 10**11 else number
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=KST)


def signature_ok(
    raw_body: bytes,
    signature_header: str | None,
    transmission_time: str | None,
    secret: str,
    *,
    now: datetime,
) -> bool:
    sent_at = parse_transmission_time(transmission_time)
    if sent_at is None or abs(now - sent_at) > MAX_SKEW:
        return False
    message = raw_body + b":" + (transmission_time or "").strip().encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest()
    accepted = (digest, digest.hex().encode("ascii"))
    for part in (signature_header or "").split(","):
        part = part.strip()
        if not part.startswith("v1:"):
            continue
        try:
            decoded = base64.b64decode(part[3:], validate=True)
        except (binascii.Error, ValueError):
            continue
        if any(hmac.compare_digest(decoded, candidate) for candidate in accepted):
            return True
    return False


def process_event(db: Session, payload: dict, *, now: datetime) -> tuple[int, str]:
    """(HTTP 상태, 결과 표식). 200이 아니면 아무것도 바꾸지 않았다."""
    event = str(payload.get("eventType") or "")
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
    if event == PAYMENT_STATUS_CHANGED:
        return _payment_status_changed(db, data.get("orderId"), now=now)
    if event == BILLING_DELETED:
        return _billing_deleted(db, data.get("billingKey"))
    return 200, "ignored_event"


def _payment_status_changed(db: Session, order_id, *, now: datetime) -> tuple[int, str]:
    if not isinstance(order_id, str) or not order_id:
        return 200, "ignored_no_order"
    row = db.execute(
        text("SELECT order_id, subscription_id FROM payment_ledger WHERE order_id = :oid"),
        {"oid": order_id},
    ).mappings().first()
    db.rollback()
    if row is None:
        _log.info("toss webhook order not in ledger order=%s", _tail(order_id))
        return 200, "unknown_order"
    try:
        payment = get_payment_by_order(order_id)
    except TossApiError as exc:
        if exc.code == "NOT_FOUND_PAYMENT":
            return 200, "no_payment"
        _log.warning("toss webhook lookup failed status=%s code=%s", exc.status_code, exc.code)
        return 503, "lookup_unavailable"
    except httpx.TransportError:
        _log.warning("toss webhook lookup failed transport")
        return 503, "lookup_unavailable"
    if not isinstance(payment, dict):
        return 503, "lookup_unavailable"
    echoed = payment.get("orderId")
    if echoed not in (None, "") and str(echoed) != order_id:
        return 503, "lookup_unavailable"
    if str(payment.get("status") or "") not in _CANCEL_STATUSES:
        return 200, "no_change"

    sub_id = row["subscription_id"]
    lock = None
    if sub_id is not None:
        lock = _acquire_billing_lock(_engine_of(db), int(sub_id))
        if lock is None:
            return 503, "busy"
    try:
        payment_ledger.flag_cancel_signal(db, order_id, at=now, basis=BASIS, actor=ACTOR)
        if sub_id is not None:
            db.execute(
                text(
                    """
                    UPDATE subscriptions
                    SET cancel_at_period_end = TRUE, updated_at = now()
                    WHERE id = :sid AND status IN ('pending', 'active') AND cancel_at_period_end = FALSE
                    """
                ),
                {"sid": int(sub_id)},
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if lock is not None:
            _release_billing_lock(lock, int(sub_id))
    _log.warning("BILLING_REVIEW cancel_signal order=%s", _tail(order_id))
    return 200, "cancel_signal"


def _billing_deleted(db: Session, billing_key) -> tuple[int, str]:
    if not isinstance(billing_key, str) or not billing_key:
        return 200, "ignored_no_key"
    ids = db.execute(
        text(
            """
            SELECT id FROM subscriptions
            WHERE source = 'web_toss' AND toss_billing_key = :bk
            ORDER BY id
            """
        ),
        {"bk": billing_key},
    ).scalars().all()
    db.rollback()
    if not ids:
        return 200, "unknown_key"
    for sub_id in ids:
        lock = _acquire_billing_lock(_engine_of(db), int(sub_id))
        if lock is None:
            return 503, "busy"
        try:
            db.execute(
                text(
                    """
                    UPDATE subscriptions
                    SET toss_billing_key = NULL, cancel_at_period_end = TRUE, updated_at = now()
                    WHERE id = :sid AND source = 'web_toss' AND toss_billing_key = :bk
                    """
                ),
                {"sid": int(sub_id), "bk": billing_key},
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            _release_billing_lock(lock, int(sub_id))
        _log.warning("BILLING_REVIEW billing_key_deleted sub_id=%s", sub_id)
    return 200, "billing_key_deleted"
