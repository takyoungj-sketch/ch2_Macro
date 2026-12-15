"""주문 하나의 환불 대기 걸기(refund-hold), 환불 반영(refund-apply), 확인 표시 끄기(review-off).

지시서 PAY-S3D2 v2, PAY-S3D3 v1.

billing_refund.run이 부른다. 접속·확인 문구 머리말·예외 처리는 그쪽 것을 쓴다.
잠금 순서는 갱신·웹훅과 같다: 구독 잠금(advisory) → 회원 행. 토스 조회는 구독 잠금을 쥔 채 트랜잭션 밖에서 한다.
원장은 payment_ledger 모듈의 함수로만 쓴다. 전체 주문번호·이메일·고객키·빌링키·회원 ID는 결과에 넣지 않는다.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.platform import billing_refund as admin
from app.platform import billing_report, payment_ledger
from app.platform import web_subscription as ws
from app.platform.billing_period import aware
from app.platform.billing_refund import Refused
from app.platform.toss_client import order_label
from app.platform.toss_webhook import _CANCEL_STATUSES, _NO_CHANGE_STATUSES, _is_amount

ACTOR = "script"
_ELIGIBLE = {
    "refund-hold": (("approved", "partial_canceled"), "not_holdable"),
    "refund-apply": (("approved", "partial_canceled", "canceled"), "not_refundable"),
    "review-off": (("approved", "partial_canceled", "canceled"), "not_reviewable"),
}


class _Toss(NamedTuple):
    """토스 조회로 확인한 결제. status는 원장 상태 이름, total은 누적 취소액이다."""

    status: str
    total: int
    canceled_at: datetime | None


class _Plan(NamedTuple):
    access: str
    n: int  # 1: 원장에 취소를 적는다, 0: 이미 적혀 있다


def run(
    engine: Engine, command: str, order: str, access: str | None, why: str | None, prefix: str,
    confirm: str | None, state,
) -> dict[str, Any]:
    """confirm이 None이면 미리보기."""
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        ledger, sub = _load(conn, command, order)
        if confirm is None and command == "refund-hold":
            return _preview_hold(order, ledger, sub, prefix)
    if confirm is None and command == "review-off":
        return _preview_review(order, ledger, sub, _ask_review(order, ledger), why, prefix)
    if confirm is None:
        toss = _ask_toss(order, ledger)
        plan = _judge(ledger, sub, toss)
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            plan = _choose(conn, order, ledger, plan, access)
        return _preview_refund(order, ledger, sub, toss, plan, access, prefix)

    sid = int(ledger["subscription_id"])
    lock = ws._acquire_billing_lock(engine, sid)
    if lock is None:
        raise Refused("busy")
    try:
        if command == "refund-hold":
            return _apply_hold(engine, order, ledger, prefix, confirm, state)
        if command == "review-off":
            return _apply_review(engine, order, ledger, _ask_review(order, ledger), why, prefix, confirm, state)
        toss = _ask_toss(order, ledger)
        return _apply_refund(engine, order, ledger, toss, access, prefix, confirm, state)
    finally:
        ws._release_billing_lock(lock, sid)


# ---------------------------------------------------------------- 읽기

def _load(db, command: str, order: str, *, lock: bool = False) -> tuple[dict[str, Any], dict[str, Any] | None]:
    for_update = "FOR UPDATE" if lock else ""
    ledger = db.execute(
        text(
            f"""
            SELECT user_id, subscription_id, amount_krw, status, review_needed, cancel_total_krw,
                   period_end, updated_at,
                   history @> CAST('[{{"reason": "refund_pending"}}]' AS jsonb) AS hold_recorded,
                   EXISTS (
                       SELECT 1 FROM payment_ledger o
                       WHERE o.user_id = l.user_id AND o.order_id <> l.order_id
                         AND (o.review_needed OR o.status IN ('attempted', 'unknown'))
                   ) AS other_locks
            FROM payment_ledger l WHERE order_id = :oid
            {for_update}
            """
        ),
        {"oid": order},
    ).mappings().first()
    allowed, reason = _ELIGIBLE[command]
    if ledger is None or ledger["status"] not in allowed:
        raise Refused(reason)
    if command == "review-off" and ledger["status"] != "canceled" and ledger["period_end"] is None:
        raise Refused(reason)  # 승인 뒤 이용기간을 못 넣은 건은 다른 길로 푼다
    sub = db.execute(
        text(
            f"""
            SELECT id, status, cancel_at_period_end, external_id = :oid AS is_current, updated_at,
                   next_billing_at, {admin._HAS_KEY} AS has_key
            FROM subscriptions WHERE id = :sid AND user_id = :uid AND source = 'web_toss'
            {for_update}
            """
        ),
        {"oid": order, "sid": ledger["subscription_id"], "uid": ledger["user_id"]},
    ).mappings().first()
    return dict(ledger), None if sub is None else dict(sub)


def _lookup(order: str, ledger: dict[str, Any]) -> tuple[str, dict]:
    """토스 판정과 응답. 총액이 원장과 같은 응답만. 판정은 billing_report의 것을 그대로 쓴다."""
    billing_report.quiet_http_logs()  # 조회 주소에 주문번호가 들어 있다
    kind, payment = billing_report.toss_state(order)
    if payment is None or not _is_amount(payment.get("totalAmount"), ledger["amount_krw"]):
        raise Refused("lookup_unknown")
    return kind, payment


def _ask_toss(order: str, ledger: dict[str, Any]) -> _Toss:
    """취소가 확인된 응답만 돌려준다."""
    kind, payment = _lookup(order, ledger)
    status = str(payment.get("status") or "")
    if status not in _CANCEL_STATUSES:
        raise Refused("not_canceled_at_toss" if status in _NO_CHANGE_STATUSES else "lookup_unknown")
    total = billing_report._consistent_cancel_total(payment, status)
    if total is None:
        raise Refused("lookup_unknown")
    return _Toss(kind, total, _last_canceled_at(payment["cancels"]))


def _ask_review(order: str, ledger: dict[str, Any]) -> _Toss | None:
    """승인 또는 취소가 확인된 응답. 표시가 꺼져 있으면 끌 것이 없어 묻지 않는다."""
    if not ledger["review_needed"]:
        return None
    kind, payment = _lookup(order, ledger)
    total = None
    if kind in _ELIGIBLE["review-off"][0]:
        total = billing_report._consistent_cancel_total(payment, str(payment.get("status") or ""))
    if total is None:
        raise Refused("lookup_unknown")
    return _Toss(kind, total, None)


def _last_canceled_at(cancels: list[dict]) -> datetime | None:
    """가장 늦은 취소 시각. 하나라도 읽지 못하면 None(호출부가 지금 시각을 쓴다)."""
    try:
        return max(aware(datetime.fromisoformat(item["canceledAt"].replace("Z", "+00:00"))) for item in cancels)
    except Exception:  # noqa: BLE001 - 보관 기한 계산에만 쓴다
        return None


# ---------------------------------------------------------------- 판정

def _is_current(sub: dict[str, Any] | None) -> bool:
    """구독이 지금 이 주문으로 이용 중인가."""
    return sub is not None and sub["status"] == "active" and bool(sub["is_current"])


def _judge(ledger: dict[str, Any], sub: dict[str, Any] | None, toss: _Toss) -> _Plan:
    recorded = int(ledger["cancel_total_krw"])
    if toss.total == recorded and toss.status == ledger["status"]:
        # 확인 표시가 켜져 있어도 끄지 않는다. 새로 건 대기인지 늦은 웹훅인지 금액으로는 알 수 없다.
        return _Plan("unchanged", 0)
    if toss.total <= recorded or ledger["status"] == "canceled":
        raise Refused("lookup_unknown")
    if toss.status == "partial_canceled":
        access = "keep"
    elif sub is None:
        access = "no_subscription"
    elif not _is_current(sub):
        access = "unchanged_not_current"
    else:
        access = "choice_required"
    return _Plan(access, 1)


def _choose(db, order: str, ledger: dict[str, Any], plan: _Plan, access: str | None) -> _Plan:
    """운영자가 고른 이용권 처리(revoke·keep)를 계획에 넣는다. 맞지 않으면 거절."""
    if access is None:
        return plan
    if plan.access != "choice_required":
        raise Refused("access_choice_not_applicable")
    if access == "revoke" and _other_payment_covers(db, order, ledger):
        raise Refused("other_payment_covers")
    return plan._replace(access=access)


def _check_review(ledger: dict[str, Any], toss: _Toss | None) -> None:
    """토스와 원장의 상태·누적 취소액이 같을 때만 지나간다. 총액은 _lookup에서, 전액 여부는 취소 합 판정에서 봤다."""
    if toss is None:
        return
    recorded = int(ledger["cancel_total_krw"])
    if toss.total > recorded:
        raise Refused("refund_not_applied")
    if toss.total != recorded or toss.status != ledger["status"]:
        raise Refused("lookup_unknown")


def _other_payment_covers(db, order: str, ledger: dict[str, Any]) -> bool:
    """같은 회원의 다른 유효 결제가 지금 기간을 받치는가."""
    return bool(
        db.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM payment_ledger
                    WHERE user_id = :uid AND order_id <> :oid
                      AND status IN ('approved', 'partial_canceled') AND period_end > :now
                )
                """
            ),
            {"uid": ledger["user_id"], "oid": order, "now": datetime.now(timezone.utc)},
        ).scalar()
    )


# ---------------------------------------------------------------- 문구·출력

def _phrase(
    prefix: str, command: str, order: str, ledger: dict[str, Any], sub: dict[str, Any] | None, n: int, *extra
) -> str:
    state = [
        order, ledger["status"], ledger["review_needed"], ledger["cancel_total_krw"],
        admin._iso(ledger["period_end"]), admin._iso(ledger["updated_at"]),
        *(("missing",) if sub is None else (
            sub["status"], sub["cancel_at_period_end"], bool(sub["is_current"]), admin._iso(sub["updated_at"]),
        )),
        *extra,
    ]
    fp = hashlib.sha256("|".join(map(str, state)).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}{command.upper()} sub={ledger['subscription_id']} n={n} fp={fp}"


def _refund_phrase(prefix, order, ledger, sub, toss: _Toss, plan: _Plan, access: str | None) -> str:
    return _phrase(prefix, "refund-apply", order, ledger, sub, plan.n, toss.status, toss.total, access)


def _review_phrase(prefix, order, ledger, sub, toss: _Toss | None, why: str) -> str:
    return _phrase(
        prefix, "review-off", order, ledger, sub, int(ledger["review_needed"]),
        *((None, None) if toss is None else (toss.status, toss.total)), why,
        None if sub is None else admin._iso(sub["next_billing_at"]),
    )


def _head(command: str, order: str, ledger: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True, "command": command, "committed": False,
        "order": order_label(order), "sub": int(ledger["subscription_id"]),
    }


def _subscription(sub: dict[str, Any] | None) -> dict[str, Any]:
    if sub is None:
        return {"status": "missing", "cancel_at_period_end": None}
    return {"status": sub["status"], "cancel_at_period_end": sub["cancel_at_period_end"]}


def _billing(ledger: dict[str, Any], sub: dict[str, Any] | None, *, turns_off: bool) -> dict[str, Any]:
    """청구에 관한 지금 값. 표시가 꺼지면 다음 갱신 작업에서 바로 청구될 수 있으면 경고를 더한다."""
    if sub is None:
        return {"billing": None}
    due = sub["next_billing_at"]
    body: dict[str, Any] = {
        "billing": {"next_billing_at": admin._iso(due), "has_key": sub["has_key"], "other_locks": ledger["other_locks"]},
    }
    if (
        turns_off and not ledger["other_locks"] and sub["has_key"]
        and sub["status"] in ("active", "pending") and not sub["cancel_at_period_end"]
        and due is not None and timedelta(0) <= datetime.now(timezone.utc) - due <= ws.OVERDUE_LIMIT
    ):
        body["charge_warning"] = "due_within_48h"
    return body


def _refund_body(order, before, after, sub, toss: _Toss, plan: _Plan) -> dict[str, Any]:
    # 이 반영으로 표시가 꺼지는가. 끄는 조건은 payment_ledger.record_cancel과 같다.
    turns_off = (
        bool(plan.n) and before["review_needed"] and plan.access != "revoke"
        and (toss.status == "canceled" or before["period_end"] is not None)
    )
    body = {
        **_head("refund-apply", order, before),
        "ledger": {"from": before["status"], "to": toss.status, "cancel_total_krw": toss.total},
        "toss_status": toss.status,
        "access": plan.access,
        "review_needed": after["review_needed"],
        "subscription": _subscription(sub),
        **_billing(after, sub, turns_off=turns_off),
    }
    if not plan.n:
        body["reason"] = "already_applied"
    return body


def _review_body(order, before, after, sub, toss: _Toss | None, why: str) -> dict[str, Any]:
    body = {
        **_head("review-off", order, before),
        "ledger": {"status": before["status"], "cancel_total_krw": before["cancel_total_krw"]},
        "toss_status": None if toss is None else toss.status,
        "review_needed": after["review_needed"],
        "why": why,
        "subscription": _subscription(sub),
        **_billing(after, sub, turns_off=before["review_needed"]),
    }
    if not before["review_needed"]:
        body["reason"] = "not_flagged"
    return body


# ---------------------------------------------------------------- 미리보기

def _hold_n(ledger: dict[str, Any]) -> int:
    return 0 if ledger["review_needed"] and ledger["hold_recorded"] else 1


def _hold_body(order: str, ledger: dict[str, Any], sub: dict[str, Any] | None) -> dict[str, Any]:
    return {
        **_head("refund-hold", order, ledger),
        "ledger": {"status": ledger["status"], "cancel_total_krw": ledger["cancel_total_krw"]},
        "review_needed": ledger["review_needed"],
        "subscription": _subscription(sub),
    }


def _preview_hold(order, ledger, sub, prefix: str) -> dict[str, Any]:
    n = _hold_n(ledger)
    return {
        **_hold_body(order, ledger, sub), "will_change": n,
        "confirm": _phrase(prefix, "refund-hold", order, ledger, sub, n),
    }


def _preview_refund(order, ledger, sub, toss, plan: _Plan, access, prefix: str) -> dict[str, Any]:
    """review_needed와 subscription은 지금 값이다."""
    body = {**_refund_body(order, ledger, ledger, sub, toss, plan), "will_change": plan.n}
    if plan.access == "choice_required":
        return {**body, "needs": "--revoke 또는 --keep-access"}
    return {**body, "confirm": _refund_phrase(prefix, order, ledger, sub, toss, plan, access)}


def _preview_review(order, ledger, sub, toss: _Toss | None, why: str, prefix: str) -> dict[str, Any]:
    """review_needed는 지금 값이다."""
    _check_review(ledger, toss)
    return {
        **_review_body(order, ledger, ledger, sub, toss, why), "will_change": int(ledger["review_needed"]),
        "confirm": _review_phrase(prefix, order, ledger, sub, toss, why),
    }


# ---------------------------------------------------------------- 반영

class _Writing:
    """회원 행을 잠근 쓰기 트랜잭션. 잠금을 못 얻거나 교착으로 끊기면 busy. 커밋은 commit으로만 한다."""

    def __init__(self, engine: Engine, user_id: int, state) -> None:
        self._engine, self._user_id, self._state = engine, user_id, state

    def __enter__(self):
        self.conn = self._engine.connect()
        try:
            self.conn.execute(text(f"SET LOCAL lock_timeout = '{admin._LOCK_TIMEOUT}'"))
            self.conn.execute(text("SELECT 1 FROM users WHERE id = :uid FOR UPDATE"), {"uid": self._user_id})
        except BaseException as exc:
            self.__exit__(type(exc), exc, None)
            raise
        return self

    def __exit__(self, _kind, exc, _tb) -> None:
        self.conn.close()  # 커밋하지 않았으면 전부 되돌아간다
        # 커밋 도중의 오류(committed가 None)는 반영 여부를 알 수 없어 busy로 바꾸지 않는다.
        if (
            self._state.committed is False and isinstance(exc, DBAPIError)
            and getattr(exc.orig, "pgcode", None) in admin._BUSY_CODES
        ):
            raise Refused("busy") from None

    def commit(self) -> None:
        self._state.committed = None
        self.conn.commit()
        self._state.committed = True


def _apply_hold(engine, order, seen, prefix, confirm, state) -> dict[str, Any]:
    with _Writing(engine, seen["user_id"], state) as tx:
        ledger, sub = _load(tx.conn, "refund-hold", order, lock=True)
        n = _hold_n(ledger)
        if _phrase(prefix, "refund-hold", order, ledger, sub, n) != confirm:
            raise Refused("state_changed")
        if n:
            if not payment_ledger.flag_refund_pending(tx.conn, order, at=datetime.now(timezone.utc), actor=ACTOR):
                raise Refused("state_changed")
            ledger, sub = _load(tx.conn, "refund-hold", order)
            tx.commit()
    return {**_hold_body(order, ledger, sub), "committed": bool(n), "changed": n}


def _apply_refund(engine, order, seen, toss: _Toss, access, prefix, confirm, state) -> dict[str, Any]:
    with _Writing(engine, seen["user_id"], state) as tx:
        db = tx.conn
        ledger, sub = _load(db, "refund-apply", order, lock=True)
        judged = _judge(ledger, sub, toss)
        try:
            plan = _choose(db, order, ledger, judged, access)
            if plan.access == "choice_required":
                raise Refused("access_choice_required")
        except Refused:
            if not judged.n:
                raise  # 이미 반영된 주문의 플래그는 문구와 상관없이 같은 답을 한다
            # 플래그가 틀린 것인지, 미리보기 뒤 상태가 바뀌어 안 맞게 된 것인지 문구로 가른다.
            here = {_refund_phrase(prefix, order, ledger, sub, toss, judged, pick) for pick in (None, "revoke", "keep")}
            if confirm.startswith(f"{prefix}REFUND-APPLY sub=") and confirm not in here:
                raise Refused("state_changed") from None
            raise
        if _refund_phrase(prefix, order, ledger, sub, toss, plan, access) != confirm:
            raise Refused("state_changed")
        after, after_sub = ledger, sub
        if plan.n:
            at = datetime.now(timezone.utc)
            _write(db, order, ledger, toss, plan, at)
            after, after_sub = _load(db, "refund-apply", order)
            tx.commit()
    body = {
        **_refund_body(order, ledger, after, after_sub, toss, plan),
        "committed": bool(plan.n), "changed": plan.n,
    }
    if plan.access == "revoke":
        body["key_left"] = _drop_key(engine, int(sub["id"]))
        body["billing"]["has_key"] = body["key_left"]
    return body


def _apply_review(engine, order, seen, toss: _Toss | None, why, prefix, confirm, state) -> dict[str, Any]:
    with _Writing(engine, seen["user_id"], state) as tx:
        ledger, sub = _load(tx.conn, "review-off", order, lock=True)
        try:
            _check_review(ledger, toss)
        except Refused:
            # 미리보기는 맞을 때만 문구를 준다. 이 명령의 문구를 들고 왔으면 그 뒤에 바뀐 것이다.
            if confirm.startswith(f"{prefix}REVIEW-OFF sub="):
                raise Refused("state_changed") from None
            raise
        if _review_phrase(prefix, order, ledger, sub, toss, why) != confirm:
            raise Refused("state_changed")
        after, after_sub, n = ledger, sub, int(ledger["review_needed"])
        if n:
            if not payment_ledger.turn_review_off(
                tx.conn, order, status=ledger["status"], cancel_total_krw=int(ledger["cancel_total_krw"]),
                why=why, at=datetime.now(timezone.utc), actor=ACTOR,
            ):
                raise Refused("state_changed")
            after, after_sub = _load(tx.conn, "review-off", order)
            tx.commit()
    return {**_review_body(order, ledger, after, after_sub, toss, why), "committed": bool(n), "changed": n}


def _write(db, order: str, ledger: dict[str, Any], toss: _Toss, plan: _Plan, at: datetime) -> None:
    if not payment_ledger.record_cancel(
        db, order, to_status=toss.status, cancel_total_krw=toss.total,
        canceled_at=toss.canceled_at or at, at=at, basis="lookup", actor=ACTOR,
    ):
        raise Refused("state_changed")
    if plan.access != "revoke":
        return
    values = {"sid": ledger["subscription_id"], "uid": ledger["user_id"], "oid": order, "at": at}
    ended = db.execute(
        text(
            """
            UPDATE subscriptions
            SET status = 'expired', cancel_at_period_end = TRUE,
                current_period_end = LEAST(current_period_end, :at), updated_at = now()
            WHERE id = :sid AND user_id = :uid AND source = 'web_toss'
              AND status = 'active' AND external_id = :oid
            """
        ),
        values,
    )
    if ended.rowcount != 1:
        raise Refused("state_changed")
    db.execute(
        text(
            """
            UPDATE entitlements
            SET expires_at = LEAST(expires_at, :at), updated_at = now()
            WHERE source_sub = :sid AND user_id = :uid
            """
        ),
        values,
    )


def _drop_key(engine: Engine, sid: int) -> bool:
    """끝난 구독의 빌링키를 한 번 지워 본다. 남았거나 남았는지 모르면 True. 이미 커밋한 뒤라 예외를 올리지 않는다."""
    has_key = text("SELECT toss_billing_key FROM subscriptions WHERE id = :sid")
    try:
        with Session(engine) as db:
            admin._refuse_shared_key(db, sid)  # 살아 있는 다른 구독이 쓰는 키는 지우지 않는다
            key = db.execute(has_key, {"sid": sid}).scalar()
            db.rollback()  # 토스 호출은 트랜잭션 밖에서 한다
            if not key:
                return False
            ws._drop_billing_key(db, sid, key)
            return bool(db.execute(has_key, {"sid": sid}).scalar())
    except Exception:  # noqa: BLE001 - 구독은 이미 끝났다. drop-key로 마무리한다
        return True
