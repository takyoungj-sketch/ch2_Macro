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
# void(거래 없음 확정, 청구하지 않고 종결)에서는 어느 상태로도 가지 않는다.
_ALLOWED_FROM = {
    "approved": ("attempted", "unknown", "declined"),
    "declined": ("attempted", "unknown"),
    "unknown": ("attempted",),
    "void": ("attempted", "unknown"),
    "canceled": ("approved", "partial_canceled"),
    "partial_canceled": ("approved", "partial_canceled"),
}

# 반영 복구가 지우지 않는 확인 사유. 새 확인 사유를 만들면 여기에 더한다.
_STICKY_REVIEW_REASONS = ("cancel_signal", "approved_after_void", "refund_pending")
_STICKY_SQL = ", ".join(f"'{reason}'" for reason in _STICKY_REVIEW_REASONS)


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
    """승인과 이용기간 반영. 구독·이용권 반영과 같은 트랜잭션에서 부른다."""
    _transition(
        db, order_id, "approved", at=at, reason="approved", basis=basis, actor=actor,
        assignments="""
            toss_payment_key = :payment_key,
            approved_at = :approved_at,
            period_start = :period_start,
            period_end = :period_end,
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
    _recover_grant(
        db, order_id, at=at, basis=basis, actor=actor,
        period_start=period_start, period_end=period_end,
    )
    _flag_approval_after_void(db, order_id, at=at, basis=basis, actor=actor)


def record_grant_failed(
    db: Session,
    order_id: str,
    *,
    at: datetime,
    basis: str,
    reason: str,
    payment_key: str | None,
    approved_at: datetime,
    actor: str = "system",
) -> None:
    """승인은 확인됐지만 반영하지 못했다. 이용기간은 비우고 확인 필요를 켠다.

    이미 approved인 행(정상 중복 실행, 또는 앞서 남긴 실패)은 바꾸지 않는다.
    """
    _transition(
        db, order_id, "approved", at=at, reason=reason, basis=basis, actor=actor,
        assignments="""
            toss_payment_key = :payment_key,
            approved_at = :approved_at,
            failed_code = NULL,
            review_needed = TRUE,
            retain_until = CAST(:approved_at AS timestamptz) + INTERVAL '5 years',
        """,
        values={
            "payment_key": payment_key[:200] if payment_key else None,
            "approved_at": approved_at,
        },
    )
    _flag_approval_after_void(db, order_id, at=at, basis=basis, actor=actor)


def record_void(
    db: Session,
    order_id: str,
    *,
    at: datetime,
    reason: str,
    basis: str,
    actor: str = "system",
) -> None:
    """거래 없음이 확정됐고 더는 청구하지 않는 시도를 닫는다. 행이 없으면 아무것도 하지 않는다."""
    _transition(
        db, order_id, "void", at=at, reason=reason, basis=basis, actor=actor,
        assignments="retain_until = attempted_at + INTERVAL '5 years',",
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


def _recover_grant(
    db: Session,
    order_id: str,
    *,
    at: datetime,
    basis: str,
    actor: str,
    period_start: datetime,
    period_end: datetime,
) -> None:
    """approved + 이용기간 없음 → 이용기간 있음. 이용기간이 있는 행은 바꾸지 않는다.

    확인 필요 표시는 반영 실패(grant_failed_*) 때문에만 켜져 있을 때 끈다.
    이력에 다른 확인 사유(_STICKY_REVIEW_REASONS)가 있으면 이용기간만 채우고 표시는 둔다.
    """
    db.execute(
        text(
            f"""
            UPDATE payment_ledger
            SET period_start = :period_start,
                period_end = :period_end,
                review_needed = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM jsonb_array_elements(history) AS item
                        WHERE item->>'reason' IN ({_STICKY_SQL})
                    ) THEN review_needed
                    ELSE FALSE
                END,
                history = history || jsonb_build_array(jsonb_build_object(
                    'at', CAST(:at_text AS text), 'from', status, 'to', status,
                    'reason', 'grant_recovered', 'basis', CAST(:basis AS text),
                    'actor', CAST(:actor AS text)
                )),
                updated_at = now()
            WHERE order_id = :oid AND status = 'approved' AND period_end IS NULL
            """
        ),
        {
            "oid": order_id, "period_start": period_start, "period_end": period_end,
            "at_text": _stamp(at), "basis": basis, "actor": actor,
        },
    )


def has_open_review(db: Session, user_id: int, *, current_order_id: str | None = None) -> bool:
    """확인 필요 잠금(설계 §3.2). 잠금이면 그 회원에게 새로 청구하지 않는다.

    review_needed 행이나 attempted·unknown 행이 하나라도 있으면 잠금이다. void·declined·정상
    approved는 세지 않는다. current_order_id의 attempted·unknown은 세지 않지만 그 행의
    review_needed는 센다. 회원 행을 기준으로 읽는다(회원이 없으면 청구할 대상도 없다).
    """
    row = db.execute(
        text(
            """
            SELECT u.id FROM users u
            WHERE u.id = :uid AND EXISTS (
                SELECT 1 FROM payment_ledger l
                WHERE l.user_id = u.id
                  AND (
                    l.review_needed
                    OR (
                      l.status IN ('attempted', 'unknown')
                      AND l.order_id IS DISTINCT FROM CAST(:current AS text)
                    )
                  )
            )
            """
        ),
        {"uid": int(user_id), "current": current_order_id},
    ).first()
    return row is not None


def status_of(db: Session, order_id: str) -> str | None:
    value = db.execute(
        text("SELECT status FROM payment_ledger WHERE order_id = :oid"), {"oid": order_id}
    ).first()
    return str(value[0]) if value else None


def flag_cancel_signal(db: Session, order_id: str, *, at: datetime, basis: str, actor: str) -> bool:
    """토스 조회로 취소가 확인된 주문. 상태는 그대로 두고 확인 필요를 켠다. 이력은 한 번만."""
    result = db.execute(
        text(
            """
            UPDATE payment_ledger
            SET review_needed = TRUE,
                history = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM jsonb_array_elements(history) AS item
                        WHERE item->>'reason' = 'cancel_signal'
                    ) THEN history
                    ELSE history || jsonb_build_array(jsonb_build_object(
                        'at', CAST(:at_text AS text), 'from', status, 'to', status,
                        'reason', 'cancel_signal', 'basis', CAST(:basis AS text),
                        'actor', CAST(:actor AS text)
                    ))
                END,
                updated_at = now()
            WHERE order_id = :oid
              AND NOT (
                review_needed AND EXISTS (
                    SELECT 1 FROM jsonb_array_elements(history) AS item
                    WHERE item->>'reason' = 'cancel_signal'
                )
              )
            """
        ),
        {"oid": order_id, "at_text": _stamp(at), "basis": basis, "actor": actor},
    )
    return result.rowcount == 1


def flag_refund_pending(db: Session, order_id: str, *, at: datetime, actor: str) -> bool:
    """운영자가 환불하기로 한 주문. 상태는 그대로 두고 확인 필요를 켠다. 걸 때마다 이력을 하나 남긴다.

    표시가 켜져 있고 refund_pending 이력이 있으면 이미 건 것으로 보고 바꾸지 않는다.
    """
    result = db.execute(
        text(
            """
            UPDATE payment_ledger
            SET review_needed = TRUE,
                history = history || jsonb_build_array(jsonb_build_object(
                    'at', CAST(:at_text AS text), 'from', status, 'to', status,
                    'reason', 'refund_pending', 'basis', 'operator',
                    'actor', CAST(:actor AS text)
                )),
                updated_at = now()
            WHERE order_id = :oid AND status IN ('approved', 'partial_canceled')
              AND NOT (
                review_needed AND EXISTS (
                    SELECT 1 FROM jsonb_array_elements(history) AS item
                    WHERE item->>'reason' = 'refund_pending'
                )
              )
            """
        ),
        {"oid": order_id, "at_text": _stamp(at), "actor": actor},
    )
    return result.rowcount == 1


def record_cancel(
    db: Session,
    order_id: str,
    *,
    to_status: str,
    cancel_total_krw: int,
    canceled_at: datetime,
    at: datetime,
    basis: str,
    actor: str,
) -> bool:
    """토스 조회로 확인한 취소를 적는다. cancel_total_krw는 누적 합이고 전보다 늘어야 한다.

    전액이면 canceled, 미만이면 partial_canceled만 된다. 이용기간을 못 넣은 건의 부분 취소는 확인 필요를 그대로 둔다.
    """
    # 오른쪽의 status·cancel_total_krw는 바뀌기 전 값이다.
    statement = text(
        """
        UPDATE payment_ledger
        SET history = history || jsonb_build_array(jsonb_build_object(
                'at', CAST(:at_text AS text), 'from', status, 'to', CAST(:to_status AS text),
                'reason', 'refund_applied', 'basis', CAST(:basis AS text), 'actor', CAST(:actor AS text),
                'cancel_krw', CAST(:total AS integer) - COALESCE(cancel_total_krw, 0)
            )),
            status = :to_status,
            cancel_total_krw = :total,
            review_needed = CASE
                WHEN :to_status = 'canceled' OR period_end IS NOT NULL THEN FALSE
                ELSE review_needed
            END,
            retain_until = GREATEST(retain_until, CAST(:canceled_at AS timestamptz) + INTERVAL '5 years'),
            updated_at = now()
        WHERE order_id = :oid AND status IN :from_statuses
          AND COALESCE(cancel_total_krw, 0) < :total
          AND (
            (:to_status = 'canceled' AND :total = amount_krw)
            OR (:to_status = 'partial_canceled' AND :total < amount_krw)
          )
        """
    ).bindparams(bindparam("from_statuses", expanding=True))
    result = db.execute(
        statement,
        {
            "oid": order_id, "to_status": to_status, "from_statuses": list(_ALLOWED_FROM[to_status]),
            "total": int(cancel_total_krw), "canceled_at": canceled_at, "at_text": _stamp(at),
            "basis": basis, "actor": actor,
        },
    )
    return result.rowcount == 1


def turn_review_off(
    db: Session, order_id: str, *, status: str, cancel_total_krw: int, why: str, at: datetime, actor: str
) -> bool:
    """토스와 원장이 맞는 것을 확인한 주문의 확인 필요만 끈다. 상태·금액·보관 기한은 그대로 둔다.

    확인할 때 본 상태·취소 합과 지금 행이 같아야 한다. 이용기간을 못 넣은 승인·부분 취소는 끄지 않는다.
    """
    result = db.execute(
        text(
            """
            UPDATE payment_ledger
            SET review_needed = FALSE,
                history = history || jsonb_build_array(jsonb_build_object(
                    'at', CAST(:at_text AS text), 'from', status, 'to', status,
                    'reason', 'review_off', 'why', CAST(:why AS text), 'basis', 'lookup',
                    'actor', CAST(:actor AS text)
                )),
                updated_at = now()
            WHERE order_id = :oid AND review_needed
              AND status = :status AND COALESCE(cancel_total_krw, 0) = :total
              AND (
                status = 'canceled'
                OR (status IN ('approved', 'partial_canceled') AND period_end IS NOT NULL)
              )
            """
        ),
        {
            "oid": order_id, "status": status, "total": int(cancel_total_krw), "why": why,
            "at_text": _stamp(at), "actor": actor,
        },
    )
    return result.rowcount == 1


def flag_approval_after_void(db: Session, order_id: str, *, at: datetime, basis: str, actor: str = "system") -> None:
    """void 주문의 승인 확인. 상태·이용기간은 바꾸지 않는다."""
    _flag_approval_after_void(db, order_id, at=at, basis=basis, actor=actor)


def _flag_approval_after_void(db: Session, order_id: str, *, at: datetime, basis: str, actor: str) -> None:
    """void로 닫은 주문의 승인이 확인되면 사고다. 상태를 덮지 않고 확인 필요를 켜고 이력을 한 번 남긴다.

    표시가 이미 켜진 행(예: cancel_signal)에도 이력이 없으면 덧붙인다.
    """
    db.execute(
        text(
            """
            UPDATE payment_ledger
            SET review_needed = TRUE,
                history = history || jsonb_build_array(jsonb_build_object(
                    'at', CAST(:at_text AS text), 'from', status, 'to', status,
                    'reason', 'approved_after_void', 'basis', CAST(:basis AS text),
                    'actor', CAST(:actor AS text)
                )),
                updated_at = now()
            WHERE order_id = :oid AND status = 'void'
              AND NOT EXISTS (
                SELECT 1 FROM jsonb_array_elements(history) AS item
                WHERE item->>'reason' = 'approved_after_void'
              )
            """
        ),
        {"oid": order_id, "at_text": _stamp(at), "basis": basis, "actor": actor},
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
