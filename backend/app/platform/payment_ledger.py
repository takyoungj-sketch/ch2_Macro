"""결제 거래 원장(payment_ledger) 쓰기. 설계 PAY-P1 §7.1.

여기 함수는 commit하지 않는다. 호출부가 구독·이용권 반영과 같은 트랜잭션으로 묶는다.
reason에는 상태나 오류 코드만 넣는다. 토스 응답 전문·빌링키·고객키·이메일은 넣지 않는다.
history는 덧붙이기만 한다.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

# 도착 상태별로 바꿀 수 있는 이전 상태. 승인된 거래는 실패·미확정으로 되돌아가지 않는다.
_ALLOWED_FROM = {
    "approved": ("attempted", "unknown", "declined"),
    "declined": ("attempted", "unknown"),
    "unknown": ("attempted",),
}


def record_attempt(
    db: Session,
    *,
    order_id: str,
    user_id: int,
    subscription_id: int,
    plan_id: str,
    amount_krw: int,
    kind: str,
    at: datetime,
    reason: str,
    basis: str,
    actor: str = "system",
) -> None:
    """주문 1건 = 1행. 같은 order_id가 있으면 그 행을 그대로 둔다."""
    db.execute(
        text(
            """
            INSERT INTO payment_ledger (
                order_id, user_id, subscription_id, plan_id, amount_krw, kind,
                attempted_at, consent_at, terms_version, status, history
            )
            VALUES (
                :oid, :uid, :sid, :plan, :amount, :kind, :at,
                (SELECT autopay_consent_at FROM subscriptions WHERE id = :sid),
                (SELECT autopay_terms_version FROM subscriptions WHERE id = :sid),
                'attempted',
                jsonb_build_array(jsonb_build_object(
                    'at', CAST(:at_text AS text), 'from', NULL, 'to', 'attempted',
                    'reason', CAST(:reason AS text), 'basis', CAST(:basis AS text),
                    'actor', CAST(:actor AS text)
                ))
            )
            ON CONFLICT (order_id) DO NOTHING
            """
        ),
        {
            "oid": order_id, "uid": user_id, "sid": subscription_id, "plan": plan_id,
            "amount": amount_krw, "kind": kind, "at": at, "at_text": _stamp(at),
            "reason": reason, "basis": basis, "actor": actor,
        },
    )


def record_approved(
    db: Session,
    order_id: str,
    *,
    at: datetime,
    basis: str,
    payment_key: str | None,
    approved_at: datetime,
    period_start: datetime,
    period_end: datetime,
    actor: str = "system",
) -> None:
    _transition(
        db, order_id, "approved", at=at, reason="approved", basis=basis, actor=actor,
        assignments="""
            toss_payment_key = :payment_key,
            approved_at = :approved_at,
            period_start = COALESCE(period_start, :period_start),
            period_end = COALESCE(period_end, :period_end),
            failed_code = NULL,
            retain_until = CAST(:approved_at AS timestamptz) + INTERVAL '5 years',
        """,
        values={
            "payment_key": payment_key[:200] if payment_key else None,
            "approved_at": approved_at,
            "period_start": period_start,
            "period_end": period_end,
        },
    )


def record_declined(
    db: Session,
    order_id: str,
    *,
    at: datetime,
    basis: str,
    code: str,
    actor: str = "system",
) -> None:
    _transition(
        db, order_id, "declined", at=at, reason=code, basis=basis, actor=actor,
        assignments="""
            failed_code = :code,
            retain_until = attempted_at + INTERVAL '5 years',
        """,
        values={"code": code[:80]},
    )


def record_unknown(
    db: Session,
    order_id: str,
    *,
    at: datetime,
    basis: str,
    reason: str,
    actor: str = "system",
) -> None:
    """처음 미확정이 될 때만 이력을 남기고, 확인 시각은 매번 갱신한다."""
    _transition(db, order_id, "unknown", at=at, reason=reason, basis=basis, actor=actor)
    db.execute(
        text(
            """
            UPDATE payment_ledger SET last_checked_at = :at, updated_at = now()
            WHERE order_id = :oid AND status = 'unknown'
            """
        ),
        {"oid": order_id, "at": at},
    )


def _transition(
    db: Session,
    order_id: str,
    to_status: str,
    *,
    at: datetime,
    reason: str,
    basis: str,
    actor: str,
    assignments: str = "",
    values: dict | None = None,
) -> None:
    # 오른쪽의 status는 바뀌기 전 값이다.
    statement = text(
        f"""
        UPDATE payment_ledger
        SET {assignments}
            history = history || jsonb_build_array(jsonb_build_object(
                'at', CAST(:at_text AS text), 'from', status, 'to', CAST(:to_status AS text),
                'reason', CAST(:reason AS text), 'basis', CAST(:basis AS text),
                'actor', CAST(:actor AS text)
            )),
            status = :to_status,
            updated_at = now()
        WHERE order_id = :oid AND status IN :from_statuses
        """
    ).bindparams(bindparam("from_statuses", expanding=True))
    db.execute(
        statement,
        {
            **(values or {}),
            "oid": order_id,
            "to_status": to_status,
            "from_statuses": list(_ALLOWED_FROM[to_status]),
            "at_text": _stamp(at),
            "reason": reason[:80],
            "basis": basis,
            "actor": actor,
        },
    )


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()
