"""토스 웹훅 판정. 설계 PAY-P1 §3 S15, PAY-P5A 지시서 1.

불변 규칙: 웹훅은 이용권을 주지 않는다. 구독을 active로 만들지 않는다. 원장 status를 바꾸지 않는다.
결제 상태 변경은 구독 행을 바꾸지 않는다. 취소가 확인되면 원장의 확인 필요 표시만 켜고, 어떤 경우에도 끄지 않는다.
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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.platform import payment_ledger
from app.platform.billing_period import KST
from app.platform.toss_client import TossApiError, get_payment_by_order, log_code, order_label
from app.platform.web_subscription import _acquire_billing_lock, _engine_of, _release_billing_lock

_log = logging.getLogger(__name__)

SIGNATURE_HEADER = "tosspayments-webhook-signature"
TRANSMISSION_TIME_HEADER = "tosspayments-webhook-transmission-time"
MAX_SKEW = timedelta(minutes=5)
PAYMENT_STATUS_CHANGED = "PAYMENT_STATUS_CHANGED"
BILLING_DELETED = "BILLING_DELETED"
_CANCEL_STATUSES = frozenset({"CANCELED", "PARTIAL_CANCELED"})
# 조회가 이 상태면 취소가 아니라고 확인된 것이다(200, 변화 없음). 그 밖의 상태·빈 값은 불명(503).
_NO_CHANGE_STATUSES = frozenset({"READY", "IN_PROGRESS", "WAITING_FOR_DEPOSIT", "DONE", "ABORTED", "EXPIRED"})
ACTOR = "webhook"
BASIS = "webhook_lookup"


def parse_transmission_time(value: str | None) -> datetime | None:
    """문서가 형식을 밝히지 않는다. ASCII 숫자만 epoch(초 또는 밀리초), 아니면 ISO 8601(오프셋 없으면 KST).

    어떤 입력에도 예외를 내지 않는다. 읽지 못하면 None(→ 401).
    """
    try:
        raw = (value or "").strip()
        if not raw or len(raw) > 64:
            return None
        if raw.isascii() and raw.isdigit():
            number = int(raw)
            seconds = number / 1000 if number > 10**11 else number
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=KST)
    except Exception:  # noqa: BLE001 - 형식 오류는 모두 서명 실패로 본다
        return None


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
    """(HTTP 상태, 결과 표식).

    결제 상태 변경의 200 이외 응답은 아무것도 바꾸지 않았다. 빌링키 삭제는 같은 키의 구독이 여럿이면
    앞 구독만 바뀐 채 503일 수 있다(재전송이 나머지를 처리하고, 이미 처리된 구독은 다시 바뀌지 않는다).
    """
    event = str(payload.get("eventType") or "")
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
    if event == PAYMENT_STATUS_CHANGED:
        return _payment_status_changed(db, data.get("orderId"), now=now)
    if event == BILLING_DELETED:
        return _billing_deleted(db, data.get("billingKey"))
    return 200, "ignored_event"


def _rollback_quietly(db: Session, where: str) -> None:
    try:
        db.rollback()
    except Exception as rollback_exc:  # noqa: BLE001
        _log.error("toss webhook rollback failed where=%s type=%s", where, type(rollback_exc).__name__)


def _db_failed(db: Session, exc: BaseException, where: str, *, rolled_back: bool = False) -> tuple[int, str]:
    """DB 오류는 메시지·traceback 없이 종류만 남긴다(바인드값·실패 행에 빌링키가 실릴 수 있다)."""
    if not rolled_back:
        _rollback_quietly(db, where)
    _log.error("toss webhook db error where=%s type=%s", where, type(exc).__name__)
    return 503, "db_error"


def _is_amount(value, expected: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value == int(expected)


def _payment_status_changed(db: Session, order_id, *, now: datetime) -> tuple[int, str]:
    if not isinstance(order_id, str) or not order_id:
        return 200, "ignored_no_order"
    try:
        row = db.execute(
            text(
                """
                SELECT order_id, user_id, subscription_id, amount_krw
                FROM payment_ledger WHERE order_id = :oid
                """
            ),
            {"oid": order_id},
        ).mappings().first()
        db.rollback()
    except SQLAlchemyError as exc:
        return _db_failed(db, exc, "ledger_read")
    if row is None:
        _log.info("toss webhook order not in ledger order=%s", order_label(order_id))
        return 200, "unknown_order"
    try:
        payment = get_payment_by_order(order_id)
    except TossApiError as exc:
        # 거래 없음은 HTTP 404 + NOT_FOUND_PAYMENT일 때만. 503 등에 같은 코드가 와도 불명.
        if exc.status_code == 404 and exc.code == "NOT_FOUND_PAYMENT":
            return 200, "no_payment"
        _log.warning("toss webhook lookup failed status=%s code=%s", exc.status_code, log_code(exc.code))
        return 503, "lookup_unavailable"
    except Exception as exc:  # noqa: BLE001 - 전송 오류·JSON 해석 실패 등 조회 중 예외는 모두 불명
        _log.warning("toss webhook lookup failed type=%s", type(exc).__name__)
        return 503, "lookup_unavailable"
    if not isinstance(payment, dict) or str(payment.get("orderId") or "") != order_id:
        return 503, "lookup_unavailable"
    status = str(payment.get("status") or "")
    if status in _NO_CHANGE_STATUSES:
        return 200, "no_change"
    if status not in _CANCEL_STATUSES:
        return 503, "lookup_unconfirmed"
    if not _is_amount(payment.get("totalAmount"), row["amount_krw"]):
        return 503, "lookup_unconfirmed"

    from app.platform import billing_report  # 그쪽이 이 모듈을 쓰므로 부를 때 가져온다

    cancel_total = billing_report._consistent_cancel_total(payment, status)
    sub_id = int(row["subscription_id"])
    try:
        lock = _acquire_billing_lock(_engine_of(db), sub_id)
    except SQLAlchemyError as exc:
        return _db_failed(db, exc, "lock")
    if lock is None:
        return 503, "busy"
    failure: SQLAlchemyError | None = None
    recorded = False
    try:
        # 잠금 순서: 구독 advisory lock → 회원 행. 갱신의 새 승인 직전 판정과 같은 회원 행을 잡는다.
        db.execute(text("SELECT 1 FROM users WHERE id = :uid FOR UPDATE"), {"uid": int(row["user_id"])})
        recorded = _already_recorded(db, order_id, status, cancel_total)
        if recorded:
            db.rollback()  # 쓴 것이 없다. 회원 행 잠금만 푼다
        else:
            payment_ledger.flag_cancel_signal(db, order_id, at=now, basis=BASIS, actor=ACTOR)
            db.commit()
    except SQLAlchemyError as exc:
        failure = exc
        _rollback_quietly(db, "cancel_signal")
    finally:
        _release_quietly(lock, sub_id)
    if failure is not None:
        return _db_failed(db, failure, "cancel_signal", rolled_back=True)
    if recorded:
        return 200, "already_recorded"
    _log.warning("BILLING_REVIEW cancel_signal order=%s", order_label(order_id))
    return 200, "cancel_signal"


def _already_recorded(db: Session, order_id: str, status: str, cancel_total: int | None) -> bool:
    """토스의 상태와 누적 취소액이 원장에 이미 그대로 적혀 있는가. 취소 합을 못 구했으면 아니다."""
    if cancel_total is None:
        return False
    ledger = db.execute(
        text("SELECT status, cancel_total_krw FROM payment_ledger WHERE order_id = :oid"), {"oid": order_id}
    ).mappings().first()
    return (
        ledger is not None
        and ledger["status"] == status.lower()
        and int(ledger["cancel_total_krw"]) == cancel_total
    )


def _release_quietly(lock, sub_id: int) -> None:
    try:
        _release_billing_lock(lock, sub_id)
    except Exception as exc:  # noqa: BLE001 - 연결을 닫으면 잠금도 풀린다
        _log.error("toss webhook lock release failed sub_id=%s type=%s", sub_id, type(exc).__name__)


def _billing_deleted(db: Session, billing_key) -> tuple[int, str]:
    if not isinstance(billing_key, str) or not billing_key:
        return 200, "ignored_no_key"
    try:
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
    except SQLAlchemyError as exc:
        return _db_failed(db, exc, "billing_key_read")
    if not ids:
        return 200, "unknown_key"
    for sub_id in ids:
        try:
            lock = _acquire_billing_lock(_engine_of(db), int(sub_id))
        except SQLAlchemyError as exc:
            return _db_failed(db, exc, "lock")
        if lock is None:
            return 503, "busy"
        failure: SQLAlchemyError | None = None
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
        except SQLAlchemyError as exc:
            failure = exc
            _rollback_quietly(db, "billing_key_delete")
        finally:
            _release_quietly(lock, int(sub_id))
        if failure is not None:
            return _db_failed(db, failure, "billing_key_delete", rolled_back=True)
        _log.warning("BILLING_REVIEW billing_key_deleted sub_id=%s", sub_id)
    return 200, "billing_key_deleted"
