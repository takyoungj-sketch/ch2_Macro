"""PAY-S3D4: 멈춘 결제 시도 닫기(attempt-settle) · 회원 단위 청구 경고 · 환불 금액 구분.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 건너뛴다). 틀은 PAY-S3D2·S3D3 시험의 것이다.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import test_pay_s3d2_refund as s3d2
from app.config import settings
from app.platform import billing_refund as admin
from app.platform import billing_refund_orders as orders
from app.platform import billing_report, toss_webhook
from app.platform import billing_router as billing
from app.platform import payment_ledger as pl
from app.platform import web_subscription as ws
from app.platform.db import get_platform_db
from app.platform.deps import CurrentUser, require_user
from app.platform.entitlements import list_entitlements
from app.platform.toss_client import TossApiError, order_label
from test_access_v2 import START
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_pay_s3d1_admin import KEY, _add, _lock_is_free, _set, _table
from test_pay_s3d2_refund import (
    NOW, PAYMENT_KEY, RAW, _apply, _everything, _item, _ledger_row, _member, _only_ledger_changed, _order,
    _preview, _reasons, _refused, _seed, _sql, _webhook,
)
from test_pay_s3d2_refund import cli, toss  # noqa: F401 - fixtures
from test_pay_s3d3_review import HOUR, WHY, _flag, _locked, _now, _two_orders
from test_pay_s3d3_review import charges  # noqa: F401 - fixture

SETTLE = "attempt-settle"
APPROVED_AT = NOW - 3 * HOUR
# 토스 답 → (원장에 적히는 상태, toss_status, 토스 취소 합)
TABLE = {
    "absent": ("void", "absent", 0),
    "ABORTED": ("declined", "declined", 0),
    "EXPIRED": ("declined", "declined", 0),
    "DONE": ("approved", "approved", 0),
    "PARTIAL_CANCELED": ("approved", "partial_canceled", 3000),
    "CANCELED": ("approved", "canceled", 10000),
}


@pytest.fixture(autouse=True)
def _frame(monkeypatch):
    """S3D2의 cli가 새 명령의 문구와 출력 칸도 보게 한다."""
    monkeypatch.setattr(s3d2, "PHRASE", re.compile(
        r"TEST (REFUND-HOLD|REFUND-APPLY|REVIEW-OFF|ATTEMPT-SETTLE) sub=[0-9]+ n=[01] fp=[0-9a-f]{12}"))
    monkeypatch.setattr(s3d2, "KEYS", s3d2.KEYS | {"why"})


def _answer(toss, name):  # noqa: F811
    """토스 조회의 답을 정한다."""
    if name == "absent":
        toss.payment = TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}')
    elif name in ("PARTIAL_CANCELED", "CANCELED"):
        toss.refund(TABLE[name][2])
        toss.payment["approvedAt"] = APPROVED_AT.isoformat()
    else:
        toss.payment = {
            "status": name, "totalAmount": 10000, "balanceAmount": 10000, "cancels": None, "secret": RAW,
            "paymentKey": PAYMENT_KEY, "approvedAt": APPROVED_AT.isoformat() if name == "DONE" else None,
        }
        if name == "ABORTED":
            toss.payment["failure"] = {"code": "REJECT_CARD_PAYMENT", "message": RAW}


def _stuck(
    db, n=1, *, ledger="unknown", status="active", key=None, due=NOW - HOUR, at=NOW - 25 * HOUR, order=None,  # noqa: F811
    **kwargs,
):
    """승인 호출 뒤 답을 모르는 채 남은 이번 회차 주문. 기본은 키가 비어 갱신이 집지 않는 구독이고 시도한 지 하루가 지났다."""
    sub_id = _add(db, n, status=status, key=key, due=due, end=due if status == "active" else None, **kwargs)
    order = order or ws.order_id_for(sub_id, due, START)
    pl.record_attempt(
        db, order_id=order, user_id=100 + n, subscription_id=sub_id, plan_id="ch2_monthly", amount_krw=10000,
        kind="renewal", at=at, reason="lookup_absent", basis="lookup",
    )
    if ledger != "attempted":
        pl.record_unknown(db, order, at=at, basis="charge_response", reason="transport_error")
        _sql(db, "UPDATE payment_ledger SET status = :s WHERE order_id = :o", s=ledger, o=order)
    db.commit()
    return sub_id, order


def _amounts(recorded, at_toss):
    return {
        "paid_krw": 10000, "recorded_cancel_krw": recorded, "toss_cancel_krw": at_toss,
        "increase_krw": at_toss - recorded, "remaining_krw": 10000 - at_toss,
    }


def _argv(cli, order):  # noqa: F811
    return (SETTLE, "--order", order, "--apply", "--confirm", _preview(cli, SETTLE, order)["confirm"])


def _renewal_sees(monkeypatch, toss):  # noqa: F811
    """갱신의 조회도 같은 토스 대역을 본다."""
    monkeypatch.setattr(ws, "get_payment_by_order", toss.lookup)


# ---------------------------------------------------------------- 닫기

@pytest.mark.parametrize("answer", TABLE)
@pytest.mark.parametrize("ledger", ["attempted", "unknown"])
def test_settle_writes_what_toss_says_and_nothing_else(cli, db, toss, monkeypatch, ledger, answer):  # noqa: F811
    monkeypatch.setattr(settings, "ch2_billing_paused", True)  # 결제 일시정지와 상관없다
    to, toss_status, total = TABLE[answer]
    sub_id, order = _stuck(db, ledger=ledger)
    _member(db, 2)  # 다른 회원
    _seed(db, sub_id, _order(sub_id))  # 같은 구독의 다른 주문
    _answer(toss, answer)
    before = _everything(db)
    preview = _preview(cli, SETTLE, order)
    assert _everything(db) == before
    assert preview["confirm"].startswith(f"TEST ATTEMPT-SETTLE sub={sub_id} n=1 fp=")
    body = _apply(cli, SETTLE, order)
    expected = {
        "ok": True, "command": SETTLE, "committed": True, "order": order_label(order), "sub": sub_id,
        "ledger": {"from": ledger, "to": to}, "toss_status": toss_status, "review_needed": to == "approved",
        "subscription": {"status": "active", "cancel_at_period_end": False},
        "billing": {"next_billing_at": admin._iso(NOW - HOUR), "has_key": False, "other_locks": False}, "changed": 1,
    }
    if to == "approved":
        expected.update(amounts=_amounts(0, total), next="refund-apply")
    assert body == expected
    assert preview == {**{k: v for k, v in expected.items() if k != "changed"}, "committed": False,
                       "will_change": 1, "confirm": preview["confirm"]}
    after = _everything(db)
    _only_ledger_changed(before, after)
    assert after["payment_ledger"][1:] == before["payment_ledger"][1:]
    row, old = after["payment_ledger"][0], before["payment_ledger"][0]
    changed = {"status": to, "history": row["history"], "updated_at": row["updated_at"],
               "retain_until": row["retain_until"]}
    reason = {"void": "settled_absent", "approved": "grant_failed_settled"}.get(to)
    if to == "declined":
        reason = changed["failed_code"] = answer  # 토스의 실패 코드가 아니라 상태값
    if to == "approved":
        changed.update(review_needed=True, toss_payment_key=PAYMENT_KEY, approved_at=APPROVED_AT)
    assert row == {**old, **changed}
    assert row["period_end"] is None and row["retain_until"] is not None
    assert row["history"][:-1] == old["history"]
    assert row["history"][-1] == {"at": row["history"][-1]["at"], "from": ledger, "to": to, "reason": reason,
                                  "basis": "lookup", "actor": "script"}
    assert not any(list_entitlements(db, 101).values())
    db.rollback()
    assert _locked(db) is (to == "approved")
    # 두 번째. 상태가 대상이 아니라 토스를 부르지 않는다
    asked = toss.lookups
    _refused(cli, db, "not_settleable", SETTLE, "--order", order)
    _refused(cli, db, "not_settleable", SETTLE, "--order", order, "--apply", "--confirm", preview["confirm"])
    assert toss.lookups == asked


@pytest.mark.parametrize("answer", ["absent", "ABORTED"])
def test_another_open_order_keeps_the_member_locked(cli, db, toss, answer):  # noqa: F811
    sub_id, order = _stuck(db)
    _seed(db, sub_id, _order(sub_id), status="attempted", period_end=None)
    _answer(toss, answer)
    assert _apply(cli, SETTLE, order)["billing"]["other_locks"] is True
    assert _locked(db)


@pytest.mark.parametrize("status", ["ABORTED", "EXPIRED"])
@pytest.mark.parametrize("code", [PAYMENT_KEY, RAW * 20, {"secret": RAW}, [RAW], 7, "", None, "REJECT_CARD_PAYMENT"])
def test_only_the_toss_status_is_recorded_as_the_failure(cli, db, toss, status, code):  # noqa: F811
    """바깥 값은 원장에 남기지 않는다. 출력·로그·이력의 비밀값은 cli가 본다."""
    _sub_id, order = _stuck(db)
    _answer(toss, status)
    toss.payment["failure"] = {"code": code, "message": RAW}
    _apply(cli, SETTLE, order)
    row = _ledger_row(db, order)
    assert (row["status"], row["failed_code"], row["toss_payment_key"]) == ("declined", status, None)
    assert row["history"][-1]["reason"] == status


@pytest.mark.parametrize("change", [{"approvedAt": None}, {"approvedAt": ""}, "missing"])
@pytest.mark.parametrize("status", ["ABORTED", "EXPIRED"])
def test_a_failure_without_an_approval_time_is_closed(cli, db, toss, status, change):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, status)
    if change == "missing":
        del toss.payment["approvedAt"]
    else:
        toss.payment.update(change)
    assert _apply(cli, SETTLE, order)["ledger"]["to"] == "declined"


# ---------------------------------------------------------------- 거래 없음은 하루 뒤에만

def _tried(db, order, ago):  # noqa: F811
    _sql(db, "UPDATE payment_ledger SET attempted_at = now() - CAST(:a AS interval) WHERE order_id = :o", a=ago, o=order)


@pytest.mark.parametrize("ledger", ["attempted", "unknown"])
def test_absent_closes_only_after_a_day(cli, db, toss, ledger):  # noqa: F811
    _sub_id, order = _stuck(db, ledger=ledger)
    _answer(toss, "absent")
    _tried(db, order, "23 hours 59 minutes")
    _refused(cli, db, "too_recent", SETTLE, "--order", order)
    _refused(cli, db, "too_recent", SETTLE, "--order", order, "--apply", "--confirm", "TEST x")
    _tried(db, order, "24 hours 1 minute")
    assert _apply(cli, SETTLE, order)["ledger"]["to"] == "void"


def test_the_day_is_checked_again_when_applying(cli, db, toss):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, "absent")
    argv = _argv(cli, order)
    _tried(db, order, "1 hour")  # 문구 재료는 그대로다
    _refused(cli, db, "state_changed", *argv)


@pytest.mark.parametrize("answer", [name for name in TABLE if name != "absent"])
def test_other_answers_do_not_wait_a_day(cli, db, toss, answer):  # noqa: F811
    _sub_id, order = _stuck(db, at=NOW - HOUR)
    _answer(toss, answer)
    assert _apply(cli, SETTLE, order)["ledger"]["to"] == TABLE[answer][0]


def test_a_fresh_signup_whose_key_was_deleted_is_not_closed(cli, db, toss):  # noqa: F811
    """닫으면 준비 행이 재사용돼 같은 주문번호가 다시 생기고 구독이 멈추던 순서(검수 차단 2). 첫 단계에서 막힌다."""
    due = _now() - timedelta(minutes=2)
    created = due - timedelta(minutes=30)
    sub_id, order = _stuck(db, status="pending", key=f"{KEY}-1", due=due, created=created, at=due,
                           order=ws.order_id_for(1, due, created))
    assert sub_id == 1
    signal = {"eventType": "BILLING_DELETED", "data": {"billingKey": f"{KEY}-1"}}
    assert toss_webhook.process_event(db, signal, now=_now()) == (200, "billing_key_deleted")
    _answer(toss, "absent")
    _refused(cli, db, "too_recent", SETTLE, "--order", order)
    _refused(cli, db, "too_recent", SETTLE, "--order", order, "--apply", "--confirm", "TEST x")


# ---------------------------------------------------------------- 확인 표시가 켜진 미확정 행

@pytest.mark.parametrize("answer", ["absent", "ABORTED", "EXPIRED"])
def test_a_marked_attempt_is_not_closed_without_a_payment(cli, db, toss, answer):  # noqa: F811
    _sub_id, order = _stuck(db)
    toss.refund(3000)
    assert _webhook(db, order) == (200, "cancel_signal")
    _answer(toss, answer)
    _refused(cli, db, "flagged_needs_check", SETTLE, "--order", order)
    _refused(cli, db, "flagged_needs_check", SETTLE, "--order", order, "--apply", "--confirm", "TEST x")


@pytest.mark.parametrize("answer", ["DONE", "PARTIAL_CANCELED", "CANCELED"])
def test_a_marked_attempt_with_a_payment_has_a_way_out(cli, db, toss, answer):  # noqa: F811
    _sub_id, order = _stuck(db)
    toss.refund(3000)
    assert _webhook(db, order) == (200, "cancel_signal")
    _answer(toss, answer)
    body = _apply(cli, SETTLE, order)
    assert (body["ledger"]["to"], body["review_needed"], body["next"]) == ("approved", True, "refund-apply")
    toss.refund(10000)
    assert _apply(cli, "refund-apply", order)["review_needed"] is False and not _locked(db)


def test_the_order_of_refusals(cli, db, toss):  # noqa: F811
    sub_id, order = _stuck(db, key=f"{KEY}-1", at=NOW - HOUR)
    _flag(db, order)
    toss.payment = None
    _refused(cli, db, "lookup_unknown", SETTLE, "--order", order)
    _answer(toss, "absent")
    _refused(cli, db, "renewal_will_handle", SETTLE, "--order", order)
    _set(db, sub_id, "toss_billing_key = NULL")
    _refused(cli, db, "too_recent", SETTLE, "--order", order)
    _answer(toss, "ABORTED")
    _refused(cli, db, "flagged_needs_check", SETTLE, "--order", order)


def test_settle_without_a_subscription_row(cli, db, toss):  # noqa: F811
    _seed(db, 77, _order(77), status="unknown", period_end=None, user_id=999)
    _answer(toss, "absent")
    body = _apply(cli, SETTLE, _order(77))
    assert (body["changed"], body["billing"], body["subscription"]["status"]) == (1, None, "missing")


def test_an_unreadable_approval_time_uses_now(cli, db, toss):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, "DONE")
    toss.payment.update(approvedAt="not-a-time", paymentKey=None)
    _apply(cli, SETTLE, order)
    row = _ledger_row(db, order)
    assert abs(row["approved_at"] - _now()) < timedelta(minutes=5) and row["toss_payment_key"] is None


# ---------------------------------------------------------------- 승인으로 적은 뒤의 길

@pytest.mark.parametrize("hold", [False, True])
@pytest.mark.parametrize("first", ["DONE", "PARTIAL_CANCELED", "CANCELED"])
def test_the_way_from_approved_to_closed(cli, db, toss, first, hold):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, first)
    body = _apply(cli, SETTLE, order)
    assert (body["next"], body["amounts"]) == ("refund-apply", _amounts(0, TABLE[first][2]))
    before = _everything(db)
    _refused(cli, db, "not_reviewable", "review-off", "--order", order, *WHY)
    assert _locked(db)
    reasons = _reasons(_ledger_row(db, order))
    assert reasons[-1] == "grant_failed_settled"
    if hold:
        assert _apply(cli, "refund-hold", order)["review_needed"] is True
        reasons = [*reasons, "refund_pending"]
        assert _reasons(_ledger_row(db, order)) == reasons
    recorded = 0
    if first == "DONE":
        _refused(cli, db, "not_canceled_at_toss", "refund-apply", "--order", order)
    if first == "PARTIAL_CANCELED":
        body = _apply(cli, "refund-apply", order)
        assert (body["ledger"]["to"], body["review_needed"]) == ("partial_canceled", True)
        assert body["amounts"] == _amounts(0, 3000) and _locked(db)
        _refused(cli, db, "not_reviewable", "review-off", "--order", order, *WHY)
        recorded = 3000
        reasons = [*reasons, "refund_applied"]
    if first != "CANCELED":
        toss.refund(*((3000, 7000) if recorded else (10000,)))
    body = _apply(cli, "refund-apply", order)
    assert (body["ledger"]["to"], body["review_needed"]) == ("canceled", False)
    assert body["amounts"] == _amounts(recorded, 10000)
    assert _reasons(_ledger_row(db, order)) == [*reasons, "refund_applied"]
    assert not _locked(db) and _apply(cli, "refund-apply", order)["amounts"] == _amounts(10000, 10000)
    _only_ledger_changed(before, _everything(db))


def test_amounts_of_a_growing_refund(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    recorded = 0
    for amounts, flags in (((2000,), ()), ((2000, 3000), ()), ((2000, 3000, 5000), ("--keep-access",))):
        toss.refund(*amounts)
        for body in (_preview(cli, "refund-apply", order, *flags), _apply(cli, "refund-apply", order, *flags)):
            assert body["amounts"] == _amounts(recorded, sum(amounts))
        recorded = sum(amounts)


# ---------------------------------------------------------------- 닫은 뒤의 구독

@pytest.fixture
def signup(db, monkeypatch):  # noqa: F811
    """회원 101의 새 신청(prepare). 실제 라우터를 부른다."""
    monkeypatch.setattr(settings, "ch2_policy_start", START - timedelta(days=300))
    app = FastAPI()
    app.include_router(billing.router, prefix="/api")
    app.dependency_overrides[get_platform_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: CurrentUser(101, "member@example.invalid", "s3d4", "member")

    def prepare():
        _sql(db, "UPDATE users SET created_at = :t", t=NOW - timedelta(days=200))
        response = TestClient(app).post("/api/billing/toss/billing/prepare", json={
            "plan_id": "ch2_monthly", "autopay_consent": True, "terms_version": ws.AUTOPAY_TERMS_VERSION})
        return response.status_code, response.json().get("detail")

    return prepare


@pytest.mark.parametrize(("status", "left"), [("active", "expired"), ("pending", "pending")])
def test_a_keyless_subscription_after_the_settle(cli, db, toss, signup, status, left):  # noqa: F811
    """키 없는 active는 갱신 작업이 닫는다. 키 없는 pending은 그대로 남지만 새 신청을 막지 않는다."""
    sub_id, order = _stuck(db, status=status)
    _answer(toss, "absent")
    assert signup() == (409, "already_subscribed" if status == "active" else "payment_in_progress")
    _apply(cli, SETTLE, order)
    assert ws.renew_due_subscriptions(db) == 0  # 승인 호출이 나가면 대역이 시험을 실패시킨다
    assert _table(db)[0]["status"] == left
    assert signup() == (200, None)
    assert [row["id"] for row in _table(db)] == [sub_id, sub_id + 1]  # 새 준비 행


def test_a_partial_cancel_before_the_grant_on_a_live_key(cli, db, toss, charges, monkeypatch):  # noqa: F811
    _renewal_sees(monkeypatch, toss)
    sub_id, order = _stuck(db, key=f"{KEY}-1")
    _answer(toss, "PARTIAL_CANCELED")
    assert ws.renew_due_subscriptions(db) == 0  # 갱신은 부분 취소를 풀지 못한다
    assert _ledger_row(db, order)["status"] == "unknown"
    others = {name: rows for name, rows in _everything(db).items() if name in ("entitlements", "users")}
    subs = _table(db)

    body = _apply(cli, SETTLE, order)
    assert (body["ledger"]["to"], body["review_needed"]) == ("approved", True) and "charge_warning" not in body
    settled = _ledger_row(db, order)
    assert ws.renew_due_subscriptions(db) == 0
    assert charges == [] and _table(db) == subs and _ledger_row(db, order) == settled

    toss.refund(3000, 7000)
    body = _apply(cli, "refund-apply", order)
    assert (body["ledger"]["to"], body["review_needed"]) == ("canceled", False)
    closed = _ledger_row(db, order)
    assert toss.delete.calls == []
    assert ws.renew_due_subscriptions(db) == 0
    assert charges == [] and toss.delete.calls == [f"{KEY}-1"]
    assert _table(db, "payment_ledger") == [closed]  # 새 원장 행도, 이 행의 변화도 없다
    sub, = _table(db)
    assert sub == {**subs[0], "status": "past_due", "toss_billing_key": None, "updated_at": sub["updated_at"]}
    assert {name: _table(db, name) for name in others} == others
    assert ws.renew_due_subscriptions(db) == 0 and charges == [] and not _locked(db)


# ---------------------------------------------------------------- 갱신이 처리할 주문

@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize("status", ["active", "pending"])
@pytest.mark.parametrize("answer", TABLE)
def test_an_order_the_renewal_will_handle(cli, db, toss, monkeypatch, answer, status, paused):  # noqa: F811
    monkeypatch.setattr(settings, "ch2_billing_paused", paused)
    _sub_id, order = _stuck(db, status=status, key=f"{KEY}-1")
    _answer(toss, answer)
    if answer == "PARTIAL_CANCELED":
        before = _everything(db)
        assert _apply(cli, SETTLE, order)["ledger"]["to"] == "approved"
        _only_ledger_changed(before, _everything(db))
        return
    _refused(cli, db, "renewal_will_handle", SETTLE, "--order", order)
    _refused(cli, db, "renewal_will_handle", SETTLE, "--order", order, "--apply", "--confirm", "TEST x")


@pytest.mark.parametrize("answer", ["absent", "DONE"])
@pytest.mark.parametrize("case", ["no_key", "empty_key", "expired", "past_due", "future", "no_due", "other_order",
                                  "no_row", "other_member"])
def test_an_order_the_renewal_never_picks_up(cli, db, toss, answer, case):  # noqa: F811
    sub_id, order = _stuck(db, key=f"{KEY}-1")
    _answer(toss, answer)
    _refused(cli, db, "renewal_will_handle", SETTLE, "--order", order)
    if case == "no_row":
        _sql(db, "DELETE FROM subscriptions")
    elif case == "other_member":
        _add(db, 2, status="expired", key=None)
        _set(db, sub_id, "user_id = 102")
    else:
        _set(db, sub_id, {
            "no_key": "toss_billing_key = NULL", "empty_key": "toss_billing_key = ''", "expired": "status = 'expired'",
            "past_due": "status = 'past_due'", "future": "next_billing_at = now() + interval '1 hour'",
            "no_due": "next_billing_at = NULL", "other_order": "next_billing_at = next_billing_at - interval '1 day'",
        }[case])
    assert _apply(cli, SETTLE, order)["ledger"]["to"] == TABLE[answer][0]


def test_a_subscription_without_a_creation_time_is_left_to_the_renewal(cli, db, toss):  # noqa: F811
    _sub_id, order = _stuck(db, key=f"{KEY}-1")
    _answer(toss, "absent")
    _sql(db, "ALTER TABLE subscriptions ALTER COLUMN created_at DROP NOT NULL")
    try:
        _sql(db, "UPDATE subscriptions SET created_at = NULL")
        _refused(cli, db, "renewal_will_handle", SETTLE, "--order", order)
    finally:
        db.rollback()
        _sql(db, "UPDATE subscriptions SET created_at = now()")
        _sql(db, "ALTER TABLE subscriptions ALTER COLUMN created_at SET NOT NULL")


def test_the_renewals_own_functions_decide(cli, db, toss, monkeypatch):  # noqa: F811
    _sub_id, order = _stuck(db, key=f"{KEY}-1")
    _answer(toss, "absent")
    _refused(cli, db, "renewal_will_handle", SETTLE, "--order", order)
    with monkeypatch.context() as patch:
        patch.setattr(ws, "_still_due", lambda row, now: False)
        assert _preview(cli, SETTLE, order)["will_change"] == 1
    monkeypatch.setattr(ws, "order_id_for", lambda *a: "another-order")
    assert _preview(cli, SETTLE, order)["will_change"] == 1


# ---------------------------------------------------------------- 거절

@pytest.mark.parametrize("status", ["approved", "declined", "void", "canceled", "partial_canceled"])
def test_settle_refuses_other_states_without_asking_toss(cli, db, toss, status):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status, period_end=None)
    _answer(toss, "absent")
    for target in (order, "ch2-9-1-20261201"):
        _refused(cli, db, "not_settleable", SETTLE, "--order", target)
        _refused(cli, db, "not_settleable", SETTLE, "--order", target, "--apply", "--confirm", "TEST x")
    assert toss.lookups == 0


DOUBTFUL = [
    *((name, change) for name in ("ABORTED", "DONE", "PARTIAL_CANCELED", "CANCELED") for change in (
        {"orderId": "ch2-1-999999-20261201"}, {"orderId": ""}, {"orderId": None}, {"totalAmount": "10000"},
        {"totalAmount": 10000.0}, {"totalAmount": None}, {"balanceAmount": 1}, {"balanceAmount": None},
        {"cancels": [_item(cancelAmount=9999)]}, {"cancels": [_item(cancelStatus="IN_PROGRESS")]}, {"cancels": "x"},
    )),
    # 총액만 다르고 나머지는 앞뒤가 맞는다
    ("ABORTED", {"totalAmount": 9000, "balanceAmount": 9000}), ("DONE", {"totalAmount": 9000, "balanceAmount": 9000}),
    ("PARTIAL_CANCELED", {"totalAmount": 9000, "balanceAmount": 6000}),
    ("CANCELED", {"totalAmount": 9000, "cancels": [_item(cancelAmount=9000)]}),
    ("DONE", {"balanceAmount": 7000, "cancels": [_item(cancelAmount=3000)]}),
    ("ABORTED", {"balanceAmount": 7000, "cancels": [_item(cancelAmount=3000)]}),  # 실패라면서 취소가 있다
    ("ABORTED", {"balanceAmount": 0, "cancels": [_item()]}),
    *((name, {"approvedAt": at}) for name in ("ABORTED", "EXPIRED")  # 실패라면서 승인 시각이 있다
      for at in (APPROVED_AT.isoformat(), "not-a-time", 0)),
    *(("DONE", {"status": status}) for status in
      ("READY", "IN_PROGRESS", "WAITING_FOR_DEPOSIT", "SOMETHING", "", None)),
]


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize(("name", "change"), DOUBTFUL)
def test_doubtful_answers_close_nothing(cli, db, toss, name, change, live):  # noqa: F811
    _sub_id, order = _stuck(db, key=f"{KEY}-1" if live else None)  # 갱신이 처리할 주문이어도 답은 같다
    _answer(toss, name)
    toss.payment.update(change)
    _refused(cli, db, "lookup_unknown", SETTLE, "--order", order)
    _refused(cli, db, "lookup_unknown", SETTLE, "--order", order, "--apply", "--confirm", "TEST x")


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout(RAW), ValueError(RAW), None, [], TossApiError(500, json.dumps({"code": "X", "message": RAW})),
    TossApiError(404, '{"code":"NOT_FOUND"}'), TossApiError(404, ""), TossApiError(503, '{"code":"NOT_FOUND_PAYMENT"}'),
    TossApiError(400, '{"code":"NOT_FOUND_PAYMENT"}'),
])
def test_a_failed_lookup_closes_nothing(cli, db, toss, failure):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, "absent")
    argv = _argv(cli, order)
    toss.payment = failure
    _refused(cli, db, "lookup_unknown", SETTLE, "--order", order)
    _refused(cli, db, "lookup_unknown", *argv)


@pytest.mark.parametrize("argv", [
    (SETTLE,), (SETTLE, "--order", "short"), (SETTLE, "--sub", "1"), (SETTLE, "--order", "ORDER", "--sub", "1"),
    (SETTLE, "--order", "ORDER", *WHY), (SETTLE, "--order", "ORDER", "--revoke"),
    (SETTLE, "--order", "ORDER", "--keep-access"), (SETTLE, "--order", "ORDER", "--confirm", "TEST x"),
])
def test_bad_arguments(cli, db, toss, argv):  # noqa: F811
    _sub_id, order = _stuck(db)
    _refused(cli, db, "bad_arguments", *(order if arg == "ORDER" else arg for arg in argv))
    assert toss.lookups == 0


def test_common_refusals(cli, db, toss, monkeypatch):  # noqa: F811
    _sub_id, order = _stuck(db)
    _refused(cli, db, "confirm_required", SETTLE, "--order", order, "--apply")
    _refused(cli, db, "test_phrase_required", SETTLE, "--order", order, "--apply", "--confirm", "ATTEMPT-SETTLE")
    monkeypatch.setattr(settings, "toss_secret_key", "")
    _refused(cli, db, "toss_unconfigured", SETTLE, "--order", order)
    assert toss.lookups == 0


# ---------------------------------------------------------------- 재확인·잠금·실패

@pytest.mark.parametrize("change", [
    "ledger", "status", "mark", "subscription", "next_billing", "key", "cancel", "ended", "renewable",
    "DONE", "ABORTED", "PARTIAL_CANCELED", "CANCELED",
])
def test_a_change_after_the_preview_is_refused(cli, db, toss, change):  # noqa: F811
    sub_id, order = _stuck(db, ledger="attempted", due=NOW + HOUR if change == "renewable" else NOW - HOUR)
    _answer(toss, "absent")
    if change == "renewable":
        _set(db, sub_id, f"toss_billing_key = '{KEY}-1'")
    argv = _argv(cli, order)
    if change in TABLE:
        _answer(toss, change)
    elif change in ("ledger", "status", "mark"):
        _sql(db, "UPDATE payment_ledger SET " + {
            "ledger": "updated_at = updated_at + interval '1 microsecond'", "status": "status = 'unknown'",
            "mark": "review_needed = TRUE"}[change])
    else:
        _set(db, sub_id, {
            "subscription": "updated_at = updated_at + interval '1 microsecond'",
            "next_billing": "next_billing_at = next_billing_at + interval '1 microsecond'",
            "key": f"toss_billing_key = '{KEY}-1', next_billing_at = next_billing_at - interval '1 day'",
            "cancel": "cancel_at_period_end = TRUE", "ended": "status = 'expired'",
            "renewable": "next_billing_at = now() - interval '1 second'",
        }[change])
    _refused(cli, db, "state_changed", *argv)


@pytest.mark.parametrize(("before", "after"), [("PARTIAL_CANCELED", "CANCELED"), ("PARTIAL_CANCELED", "DONE")])
def test_a_live_key_order_that_is_no_longer_partial_is_refused(cli, db, toss, before, after):  # noqa: F811
    _sub_id, order = _stuck(db, key=f"{KEY}-1")
    _answer(toss, before)
    argv = _argv(cli, order)
    _answer(toss, after)
    _refused(cli, db, "state_changed", *argv)


def test_more_refund_after_the_preview_is_refused(cli, db, toss):  # noqa: F811
    _sub_id, order = _stuck(db)
    toss.refund(3000)
    argv = _argv(cli, order)
    toss.refund(3000, 1000)
    _refused(cli, db, "state_changed", *argv)


def test_a_used_phrase_does_not_work_on_a_reopened_row(cli, db, toss):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, "absent")
    argv = _argv(cli, order)
    assert cli(*argv)[1]["changed"] == 1
    _sql(db, "UPDATE payment_ledger SET status = 'unknown'")
    _refused(cli, db, "state_changed", *argv)


@pytest.mark.parametrize("own_phrase", [False, True])
def test_a_row_closed_while_toss_is_asked(cli, db, toss, own_phrase):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, "DONE")
    argv = _argv(cli, order) if own_phrase else (SETTLE, "--order", order, "--apply", "--confirm", "TEST x")
    db.commit()

    def close(_order):
        toss.hook = None
        _sql(db, "UPDATE payment_ledger SET status = 'void'")

    toss.hook = close
    code, body = cli(*argv)
    assert (code, body["committed"], body["reason"]) == (2, False, "state_changed" if own_phrase else "not_settleable")
    assert _ledger_row(db, order)["status"] == "void" and not _locked(db)


@pytest.mark.parametrize(("answer", "writer"), [
    ("absent", "record_void"), ("EXPIRED", "record_declined"), ("DONE", "record_grant_failed"),
])
@pytest.mark.parametrize("broken", ["nothing", "other_state"])
def test_a_write_that_did_not_land_is_undone(cli, db, toss, monkeypatch, answer, writer, broken):  # noqa: F811
    """원장 함수는 바꾼 행 수를 주지 않는다. 다시 읽은 상태가 다르면 전부 되돌린다."""
    _sub_id, order = _stuck(db)
    _answer(toss, answer)
    argv = _argv(cli, order)

    def write(conn, order_id, **_kwargs):
        if broken == "other_state":
            conn.execute(text("UPDATE payment_ledger SET status = 'partial_canceled' WHERE order_id = :o"),
                         {"o": order_id})

    monkeypatch.setattr(pl, writer, write)
    _refused(cli, db, "state_changed", *argv)


def test_settle_is_busy_while_another_connection_holds_a_lock(cli, db, platform, toss, monkeypatch):  # noqa: F811
    sub_id, order = _stuck(db)
    _answer(toss, "absent")
    argv = _argv(cli, order)
    looked = toss.lookups
    lock = ws._acquire_billing_lock(platform["engine"], sub_id)
    try:
        _refused(cli, db, "busy", *argv)
    finally:
        ws._release_billing_lock(lock, sub_id)
    assert toss.lookups == looked  # 구독 잠금을 잡은 뒤에만 토스에 묻는다
    monkeypatch.setattr(admin, "_LOCK_TIMEOUT", "200ms")
    for row in ("users WHERE id = 101", f"subscriptions WHERE id = {sub_id}", "payment_ledger WHERE user_id = 101"):
        with Session(platform["engine"]) as other:
            other.execute(text(f"SELECT 1 FROM {row} FOR UPDATE"))
            _refused(cli, db, "busy", *argv)
    assert _lock_is_free(platform, sub_id)
    assert cli(*argv)[1]["changed"] == 1 and toss.lookups > looked


def test_renewal_and_webhook_stay_out_while_settling(cli, db, platform, toss):  # noqa: F811
    sub_id, order = _stuck(db, key=f"{KEY}-1")
    _answer(toss, "PARTIAL_CANCELED")
    argv = _argv(cli, order)
    seen = []

    def during(_order):
        toss.hook = None
        with Session(platform["engine"]) as other:
            seen.append(_webhook(other, order))
            seen.append(ws._process_due(other, sub_id, _now()))

    toss.hook = during
    assert cli(*argv)[1]["changed"] == 1
    assert seen == [(503, "busy"), "skipped"]
    assert _webhook(db, order) == (200, "cancel_signal")  # 토스가 다시 보낸 것은 표시만 남긴다
    assert _ledger_row(db, order)["status"] == "approved" and _locked(db)


def test_settle_is_busy_while_the_renewal_runs(cli, db, toss, monkeypatch):  # noqa: F811
    sub_id, order = _stuck(db, key=f"{KEY}-1")
    _answer(toss, "PARTIAL_CANCELED")
    phrase = _preview(cli, SETTLE, order)["confirm"]
    seen = []

    def during(asked):
        seen.append(admin.run(SETTLE, order=order, apply=True, confirm=phrase))
        return {"orderId": asked, **toss.payment}

    monkeypatch.setattr(ws, "get_payment_by_order", during)
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    assert [(body["reason"], body["committed"]) for body in seen] == [("busy", False)]


@pytest.mark.parametrize("code", [None, "40P01"])
def test_an_error_during_the_commit_is_unknown(cli, db, toss, monkeypatch, code):  # noqa: F811
    _sub_id, order = _stuck(db)
    _answer(toss, "absent")
    argv = _argv(cli, order)

    class Broken(Exception):
        pgcode = code

    def commit(_conn):
        raise OperationalError("COMMIT", {}, Broken())

    monkeypatch.setattr(Connection, "commit", commit)
    got, body = cli(*argv)
    assert (got, body["reason"], "committed" in body) == (2, "internal_error type=OperationalError", False)


# ---------------------------------------------------------------- 청구 경고: 회원의 모든 구독

CASES = {"review-off": ("review-off", *WHY), "refund-apply": ("refund-apply",), SETTLE: (SETTLE,)}


def _old_order(db, toss, case):  # noqa: F811
    """한 회원의 끝난 구독의 예전 주문이 잠그고 있고, 다른 구독은 한 시간 전에 청구할 때가 됐다."""
    order, live = _two_orders(db)
    if case == SETTLE:
        _sql(db, "UPDATE payment_ledger SET status = 'unknown', period_end = NULL")
        _answer(toss, "absent")
    else:
        _flag(db, order)
        _answer(toss, "DONE" if case == "review-off" else "PARTIAL_CANCELED")
    return order, live


def _both(cli, case, order):  # noqa: F811
    command, *flags = CASES[case]
    return _preview(cli, command, order, *flags), _apply(cli, command, order, *flags)


@pytest.mark.parametrize("status", ["active", "pending"])
@pytest.mark.parametrize("case", CASES)
def test_another_subscription_of_the_member_is_warned_about(cli, db, toss, charges, case, status):  # noqa: F811
    order, live = _old_order(db, toss, case)
    _set(db, live, f"status = '{status}'")
    assert ws.renew_due_subscriptions(db) == 0 and charges == []
    for body in _both(cli, case, order):
        assert (body["charge_warning"], body["charge_subs"]) == ("due_within_48h", [live])
        assert body["billing"]["has_key"] is False and body["subscription"]["status"] == "expired"
    assert ws.renew_due_subscriptions(db) == 1
    assert len(charges) == 1 and charges[0].startswith(f"ch2-{live}-")


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("why_not", ["cancel", "no_key", "over_48h", "future", "other_member", "play"])
def test_no_warning_about_the_other_subscription(cli, db, toss, charges, case, why_not):  # noqa: F811
    order, live = _old_order(db, toss, case)
    if why_not == "other_member":
        _add(db, 2, status="expired", key=None)
        _set(db, live, "user_id = 102")
    else:
        _set(db, live, {
            "cancel": "cancel_at_period_end = TRUE", "no_key": "toss_billing_key = NULL", "play": "source = 'play'",
            "over_48h": "next_billing_at = now() - interval '48 hours 1 minute'",
            "future": "next_billing_at = now() + interval '1 hour'",
        }[why_not])
    for body in _both(cli, case, order):
        assert not {"charge_warning", "charge_subs"} & set(body)
        assert body["billing"]["other_locks"] is False
    if why_not != "other_member":  # 다른 회원의 구독은 이 명령과 상관없이 청구된다
        assert ws.renew_due_subscriptions(db) == 0 and charges == []


@pytest.mark.parametrize("ledger", ["attempted", "unknown"])
@pytest.mark.parametrize("case", CASES)
def test_the_live_subscriptions_own_open_order_does_not_hide_the_warning(
    cli, db, toss, charges, case, ledger,  # noqa: F811
):
    """검수 차단 1. 갱신은 자기 회차 주문의 미확정을 잠금으로 세지 않아, other_locks가 true여도 청구된다."""
    order, live = _old_order(db, toss, case)
    row = _table(db)[1]
    current = ws.order_id_for(live, row["next_billing_at"], row["created_at"])
    _seed(db, live, current, status=ledger, period_end=None)
    assert ws.renew_due_subscriptions(db) == 0 and charges == []
    for body in _both(cli, case, order):
        assert (body["charge_warning"], body["charge_subs"]) == ("due_within_48h", [live])
        assert body["billing"]["other_locks"] is True
    assert ws.renew_due_subscriptions(db) == 1 and charges == [current]


@pytest.mark.parametrize("case", CASES)
def test_another_lock_is_still_warned_about_but_not_charged(cli, db, toss, charges, case):  # noqa: F811
    """구독별로 잠금을 다시 따지지 않는다. 실제로는 막혀 있어도 경고하는 쪽이다."""
    order, live = _old_order(db, toss, case)
    _seed(db, live, _order(live), status="unknown", period_end=None)
    for body in _both(cli, case, order):
        assert body["charge_subs"] == [live] and body["billing"]["other_locks"] is True
    assert ws.renew_due_subscriptions(db) == 0 and charges == []


@pytest.mark.parametrize("answer", ["DONE", "PARTIAL_CANCELED", "CANCELED"])
def test_no_warning_when_the_settle_leaves_the_member_locked(cli, db, toss, charges, answer):  # noqa: F811
    order, _live = _old_order(db, toss, SETTLE)
    _answer(toss, answer)
    for body in _both(cli, SETTLE, order):
        assert not {"charge_warning", "charge_subs"} & set(body)
    assert ws.renew_due_subscriptions(db) == 0 and charges == []


def test_every_due_subscription_is_listed(cli, db, toss):  # noqa: F811
    order, live = _old_order(db, toss, SETTLE)
    ids = [db.execute(text(
        "INSERT INTO subscriptions (user_id, product, source, external_id, status, plan_id, next_billing_at, "
        "toss_billing_key) VALUES (101, 'bundle', 'web_toss', :e, 'pending', 'ch2_monthly', :d, :k) RETURNING id"
    ), {"e": f"s3d4-{n}", "d": NOW - n * HOUR, "k": f"{KEY}-{n}"}).scalar() for n in (2, 3)]
    db.commit()
    assert _preview(cli, SETTLE, order)["charge_subs"] == [live, *ids]


def test_revoke_leaves_its_own_subscription_out(cli, db, toss, charges):  # noqa: F811
    due = NOW - 2 * HOUR
    sub_id, order = _member(db, due=due, end=due)
    _set(db, sub_id, "created_at = now() - interval '40 days'")
    live = db.execute(text(
        "INSERT INTO subscriptions (user_id, product, source, external_id, status, plan_id, created_at, "
        "current_period_end, next_billing_at, toss_billing_key) "
        "VALUES (101, 'bundle', 'web_toss', 's3d4-now', 'pending', 'ch2_monthly', :c, :d, :d, :k) RETURNING id"
    ), {"c": NOW - timedelta(days=31), "d": NOW - HOUR, "k": f"{KEY}-now"}).scalar()
    db.commit()
    _apply(cli, "refund-hold", order)
    toss.refund(10000)
    assert _preview(cli, "refund-apply", order)["charge_subs"] == [sub_id, live]  # 아직 고르지 않았다
    assert _preview(cli, "refund-apply", order, "--keep-access")["charge_subs"] == [sub_id, live]
    assert _preview(cli, "refund-apply", order, "--revoke")["charge_subs"] == [live]
    body = _apply(cli, "refund-apply", order, "--revoke")
    assert (body["charge_warning"], body["charge_subs"]) == ("due_within_48h", [live])
    assert ws.renew_due_subscriptions(db) == 1 and charges[0].startswith(f"ch2-{live}-")


# ---------------------------------------------------------------- 그대로인 것

def test_the_earlier_phrases_are_the_same_text():
    """기준 커밋(4f4ae3f3)에서 같은 입력으로 뽑은 값."""
    at = datetime(2026, 12, 1, 3, 4, 5, 678901, tzinfo=timezone.utc)
    order = "ch2-7-1767323045123451-20261201"
    ledger = {"user_id": 101, "subscription_id": 7, "amount_krw": 10000, "status": "approved", "review_needed": True,
              "cancel_total_krw": 0, "period_end": at, "updated_at": at}
    sub = {"id": 7, "status": "active", "cancel_at_period_end": False, "is_current": True, "updated_at": at,
           "next_billing_at": at, "has_key": True}
    full, plan = orders._Toss("canceled", 10000, None), orders._Plan
    assert [
        orders._refund_phrase("TEST ", order, ledger, sub, orders._Toss("partial_canceled", 3000, at),
                              plan("keep", 1), None),
        orders._refund_phrase("TEST ", order, ledger, sub, full, plan("revoke", 1), "revoke"),
        orders._refund_phrase("TEST ", order, ledger, sub, full, plan("keep", 1), "keep"),
        orders._refund_phrase("", order, ledger, None, full, plan("no_subscription", 1), None),
        orders._review_phrase("TEST ", order, ledger, sub, orders._Toss("approved", 0, None), "no-refund"),
        orders._phrase("TEST ", "refund-hold", order, ledger, sub, 1),
    ] == [
        "TEST REFUND-APPLY sub=7 n=1 fp=2e2909392231", "TEST REFUND-APPLY sub=7 n=1 fp=f1f25629544c",
        "TEST REFUND-APPLY sub=7 n=1 fp=0f9461a3a36c", "REFUND-APPLY sub=7 n=1 fp=ebb1bcd9c327",
        "TEST REVIEW-OFF sub=7 n=1 fp=f9a327c0aeeb", "TEST REFUND-HOLD sub=7 n=1 fp=e7c2df5d0d25",
    ]


def test_the_report_names_the_new_reasons():
    assert billing_report._reason("settled_absent") == "settled_absent"
    assert billing_report._reason("grant_failed_settled") == "grant_failed"
