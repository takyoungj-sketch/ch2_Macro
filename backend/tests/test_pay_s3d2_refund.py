"""PAY-S3D2 운영자 스크립트: 환불 대기 걸기(refund-hold) · 환불 반영(refund-apply).

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 건너뛴다).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import settings
from app.platform import billing_refund as admin
from app.platform import billing_refund_orders as orders
from app.platform import billing_report, toss_client, toss_webhook
from app.platform import payment_ledger as pl
from app.platform import web_subscription as ws
from app.platform.entitlements import list_entitlements
from app.platform.toss_client import TossApiError
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_pay_s3d1_admin import (
    CUSTOMER, EMAIL, KEY, FakeDelete, _add, _lock_is_free, _other_engine, _set, _table, script,
)

PAYMENT_KEY = "SECRET-payment-key-marker"
SECRET = "SECRET-toss-marker"
RAW = "SECRET-toss-response-marker"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
END = NOW + timedelta(days=20)
CANCELED_AT = NOW.isoformat()
PHRASE = re.compile(r"TEST REFUND-(HOLD|APPLY) sub=[0-9]+ n=[01] fp=[0-9a-f]{12}")
KEYS = {
    "ok", "command", "committed", "reason", "order", "sub", "ledger", "toss_status", "access", "review_needed",
    "subscription", "will_change", "changed", "confirm", "needs", "key_left", "targets",
    "billing", "charge_warning", "charge_subs", "amounts", "next",
}


# ---------------------------------------------------------------- 공통

class FakeToss:
    """주문 조회와 빌링키 삭제 대역."""

    def __init__(self):
        self.delete = FakeDelete()
        self.payment: object = None
        self.lookups = 0
        self.hook = None

    def lookup(self, order):
        self.lookups += 1
        if self.hook:
            self.hook(order)
        if isinstance(self.payment, Exception):
            raise self.payment
        if isinstance(self.payment, dict):
            return {"orderId": order, **self.payment}
        return self.payment

    def refund(self, *amounts, total=10000):
        done = sum(amounts)
        self.payment = {
            "status": "CANCELED" if done == total else "PARTIAL_CANCELED",
            "totalAmount": total, "balanceAmount": total - done, "paymentKey": PAYMENT_KEY, "secret": RAW,
            "cancels": [_item(cancelAmount=amount) for amount in amounts],
        }


def _item(**change):
    return {"cancelAmount": 10000, "cancelStatus": "DONE", "canceledAt": CANCELED_AT, **change}


def _not_found(_order):
    raise TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}')


@pytest.fixture
def toss(monkeypatch):
    fake = FakeToss()
    monkeypatch.setattr(ws, "delete_billing_key", fake.delete)
    monkeypatch.setattr(ws, "charge_billing", lambda *a, **k: pytest.fail("charged"))
    monkeypatch.setattr(ws, "issue_billing_key", lambda *a, **k: pytest.fail("issued"))
    monkeypatch.setattr(ws, "get_payment_by_order", _not_found)
    monkeypatch.setattr(billing_report, "get_payment_by_order", fake.lookup)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", fake.lookup)
    return fake


@pytest.fixture
def cli(db, platform, toss, monkeypatch, capfd, caplog):  # noqa: F811
    """스크립트를 부르고 (종료 코드, JSON)을 준다. 부를 때마다 출력·로그·이력에 비밀값과 전체 주문번호가 없는지 본다."""
    caplog.set_level("DEBUG")
    monkeypatch.setenv("U5_TEST_DATABASE_URL", platform["dsn"])
    monkeypatch.setattr(settings, "toss_client_key", "test-client")
    monkeypatch.setattr(settings, "toss_secret_key", SECRET)
    levels = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}

    def call(*argv):
        code = script.main([str(arg) for arg in argv])
        out, err = capfd.readouterr()
        assert out.endswith("\n") and out.count("\n") == 1
        body = json.loads(out)
        assert set(body) <= KEYS
        assert code == (0 if body["ok"] else 2)
        if "confirm" in body and "order" in body:
            assert PHRASE.fullmatch(body["confirm"])
        everything = (out + err + caplog.text).lower()
        rows = db.execute(text("SELECT order_id, history::text FROM payment_ledger")).all()
        db.rollback()
        for order_id, _history in rows:
            assert order_id.lower() not in everything
        everything += "".join(history for _order_id, history in rows).lower()
        for secret in (KEY, EMAIL, CUSTOMER, SECRET, PAYMENT_KEY, RAW, "traceback"):
            assert secret.lower() not in everything
        return code, body

    yield call
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


def _order(sub_id, n=1):
    return f"ch2-{sub_id}-176732304512345{n}-20261201"


def _sql(db, statement, **values):  # noqa: F811
    db.execute(text(statement), values)
    db.commit()


def _ledger_row(db, order):  # noqa: F811
    row = dict(db.execute(text("SELECT * FROM payment_ledger WHERE order_id = :o"), {"o": order}).mappings().one())
    db.rollback()
    return row


def _seed(db, sub_id, order, *, status="approved", period_end=END, user_id=None):  # noqa: F811
    """원장 한 줄. 승인을 거친 상태면 실제 기록 함수의 이력을 갖는다."""
    user_id = user_id or db.execute(text("SELECT user_id FROM subscriptions WHERE id = :s"), {"s": sub_id}).scalar()
    at = NOW - timedelta(days=10)
    pl.record_attempt(
        db, order_id=order, user_id=user_id, subscription_id=sub_id, plan_id="ch2_monthly", amount_krw=10000,
        kind="renewal", at=at, reason="lookup_absent", basis="lookup",
    )
    if status in ("approved", "partial_canceled", "canceled"):
        pl.record_approved(
            db, order, at=at, basis="charge_response", payment_key=PAYMENT_KEY,
            approved_at=at, period_start=at, period_end=END,
        )
    _sql(db, "UPDATE payment_ledger SET status = :s, period_end = :e WHERE order_id = :o",
         s=status, e=period_end, o=order)


def _member(db, n=1, *, current=True, ledger_status="approved", period_end=END, **kwargs):  # noqa: F811
    """이번 기간을 결제한 활성 구독과 그 이용권(이 구독이 준 것 하나, 다른 출처 하나)."""
    sub_id = _add(db, n, **{"end": END, "due": END, **kwargs})
    order = _order(sub_id)
    if current:
        _set(db, sub_id, f"external_id = '{order}'")
    _seed(db, sub_id, order, status=ledger_status, period_end=period_end)
    _sql(db, "INSERT INTO entitlements (user_id, product, source_sub, expires_at) "
             "VALUES (:u, 'macro', :s, :e), (:u, 'fieldnote', NULL, :e)", u=100 + n, s=sub_id, e=END)
    return sub_id, order


def _everything(db):  # noqa: F811
    return {name: _table(db, name) for name in ("payment_ledger", "subscriptions", "entitlements", "users")}


def _only_ledger_changed(before, after):
    assert {**after, "payment_ledger": 0} == {**before, "payment_ledger": 0}


def _refused(cli, db, reason, *argv):  # noqa: F811
    before = _everything(db)
    code, body = cli(*argv)
    assert (code, body["ok"], body["committed"], body["reason"]) == (2, False, False, reason)
    assert _everything(db) == before


def _preview(cli, command, order, *flags):
    code, body = cli(command, "--order", order, *flags)
    assert code == 0, body
    assert body["committed"] is False
    return body


def _apply(cli, command, order, *flags):
    phrase = _preview(cli, command, order, *flags)["confirm"]
    code, body = cli(command, "--order", order, *flags, "--apply", "--confirm", phrase)
    assert code == 0, body
    return body


def _webhook(db, order):  # noqa: F811
    return toss_webhook._payment_status_changed(db, order, now=datetime.now(timezone.utc))


def _reasons(row):
    return [item["reason"] for item in row["history"]]


# ---------------------------------------------------------------- refund-hold

@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("status", ["approved", "partial_canceled"])
def test_hold_marks_the_ledger_and_nothing_else(cli, db, toss, monkeypatch, cancel, status):  # noqa: F811
    monkeypatch.setattr(settings, "ch2_billing_paused", True)  # 결제 일시정지와 상관없다
    sub_id, order = _member(db, cancel=cancel, ledger_status=status)
    before = _everything(db)
    body = _preview(cli, "refund-hold", order)
    assert body["will_change"] == 1 and body["confirm"].startswith(f"TEST REFUND-HOLD sub={sub_id} n=1 fp=")
    assert body["order"] == f"ch2-{sub_id}-...-20261201"
    assert body["subscription"] == {"status": "active", "cancel_at_period_end": cancel}
    assert _everything(db) == before
    body = _apply(cli, "refund-hold", order)
    assert (body["committed"], body["changed"], body["review_needed"]) == (True, 1, True)
    after = _everything(db)
    _only_ledger_changed(before, after)
    row, old = after["payment_ledger"][0], before["payment_ledger"][0]
    assert row["history"][:-1] == old["history"]
    assert row["history"][-1] == {**row["history"][-1], "from": status, "to": status, "reason": "refund_pending",
                                  "basis": "operator", "actor": "script"}
    assert row == {**old, "review_needed": True, "history": row["history"], "updated_at": row["updated_at"]}
    body = _apply(cli, "refund-hold", order)  # 두 번째
    assert (body["ok"], body["committed"], body["changed"]) == (True, False, 0)
    assert _everything(db) == after and toss.lookups == 0


def test_hold_keeps_an_earlier_reason_and_records_itself_once(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(10000)
    assert _webhook(db, order) == (200, "cancel_signal")
    assert _apply(cli, "refund-hold", order)["changed"] == 1
    assert _reasons(_ledger_row(db, order))[-2:] == ["cancel_signal", "refund_pending"]
    before = _everything(db)
    assert _apply(cli, "refund-hold", order)["changed"] == 0
    assert _everything(db) == before


def _stays_on_hold(cli, db, sub_id, order):  # noqa: F811
    """같은 합을 다시 확인해도 아무것도 바뀌지 않고 새 출금·해지 예약 취소가 막혀 있다(FIX1 F1)."""
    before = _everything(db)
    for body in (_preview(cli, "refund-apply", order), _apply(cli, "refund-apply", order)):
        assert (body["reason"], body["review_needed"], body["committed"]) == ("already_applied", True, False)
        assert body.get("will_change", body.get("changed")) == 0
    assert _everything(db) == before
    with pytest.raises(ValueError, match="review_pending"):
        ws.set_cancel_at_period_end(db, 101, False)
    _set(db, sub_id, "cancel_at_period_end = FALSE")
    # 승인 호출이 나가면 대역이 시험을 실패시킨다
    assert ws._process_due(db, sub_id, END + timedelta(hours=1)) == "blocked"


@pytest.mark.parametrize("held_first", [False, True])
@pytest.mark.parametrize("late_webhook", [False, True])
def test_a_second_hold_survives_the_same_total(cli, db, toss, held_first, late_webhook):  # noqa: F811
    sub_id, order = _member(db)
    if held_first:
        _apply(cli, "refund-hold", order)
    toss.refund(2000)
    assert _apply(cli, "refund-apply", order)["review_needed"] is False
    body = _apply(cli, "refund-hold", order)
    assert (body["changed"], body["review_needed"]) == (1, True)
    assert _reasons(_ledger_row(db, order))[-2:] == ["refund_applied", "refund_pending"]
    assert _reasons(_ledger_row(db, order)).count("refund_pending") == 1 + held_first
    if late_webhook:
        assert _webhook(db, order) == (200, "already_recorded")
        assert _reasons(_ledger_row(db, order))[-1] == "refund_pending"
    _stays_on_hold(cli, db, sub_id, order)
    toss.refund(2000, 3000)  # 이번 환불이 끝나면 풀린다
    assert _apply(cli, "refund-apply", order)["review_needed"] is False


@pytest.mark.parametrize("status", ["attempted", "unknown", "void", "declined", "canceled"])
def test_hold_refuses_other_states(cli, db, status):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status)
    _refused(cli, db, "not_holdable", "refund-hold", "--order", order)
    _refused(cli, db, "not_holdable", "refund-hold", "--order", order, "--apply", "--confirm", "TEST x")


def test_unknown_orders_are_refused(cli, db):  # noqa: F811
    _member(db)
    _refused(cli, db, "not_holdable", "refund-hold", "--order", "ch2-9-1-20261201")
    _refused(cli, db, "not_refundable", "refund-apply", "--order", "ch2-9-1-20261201")


def test_hold_without_a_subscription_row(cli, db):  # noqa: F811
    _seed(db, 77, _order(77), user_id=999)  # 회원도 구독도 지워졌다
    body = _apply(cli, "refund-hold", _order(77))
    assert body["changed"] == 1 and body["subscription"] == {"status": "missing", "cancel_at_period_end": None}


def test_after_a_hold_no_new_charge_can_start(cli, db):  # noqa: F811
    sub_id, order = _member(db)
    _apply(cli, "refund-hold", order)
    _set(db, sub_id, "cancel_at_period_end = TRUE")
    with pytest.raises(ValueError, match="review_pending"):
        ws.set_cancel_at_period_end(db, 101, False)
    _set(db, sub_id, "cancel_at_period_end = FALSE")
    before = _everything(db)
    # 승인 호출이 나가면 대역이 시험을 실패시킨다
    assert ws._process_due(db, sub_id, END + timedelta(hours=1)) == "blocked"
    assert _everything(db) == before
    assert ws._process_due(db, sub_id, END + timedelta(hours=49)) == "expired"


def test_after_a_hold_a_new_signup_is_refused(cli, db):  # noqa: F811
    sub_id, order = _member(db)
    _apply(cli, "refund-hold", order)
    _set(db, sub_id, "status = 'expired'")
    before = _everything(db)
    with pytest.raises(ValueError, match="payment_in_progress"):
        ws.create_billing_pending(
            db, user_id=101, product="bundle", plan_id="ch2_monthly", terms_version=ws.AUTOPAY_TERMS_VERSION)
    db.rollback()
    assert _everything(db) == before


# ---------------------------------------------------------------- refund-apply: 이번 기간의 전액 환불

def test_a_full_refund_of_the_current_period_needs_a_choice(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(10000)
    before = _everything(db)
    body = _preview(cli, "refund-apply", order)
    assert body["access"] == "choice_required" and "confirm" not in body
    assert body["needs"] == "--revoke 또는 --keep-access"
    assert _everything(db) == before
    phrases = [_preview(cli, "refund-apply", order, flag)["confirm"] for flag in ("--revoke", "--keep-access")]
    assert len(set(phrases)) == 2
    for phrase in (*phrases, "TEST x"):
        _refused(cli, db, "access_choice_required", "refund-apply", "--order", order, "--apply", "--confirm", phrase)
    _refused(cli, db, "state_changed", "refund-apply", "--order", order, "--keep-access", "--apply",
             "--confirm", phrases[0])
    _refused(cli, db, "bad_arguments", "refund-apply", "--order", order, "--revoke", "--keep-access")
    assert toss.delete.calls == []


def test_revoke_ends_only_this_subscription(cli, db, platform, toss):  # noqa: F811
    sub_id, order = _member(db)
    _member(db, 2)
    _apply(cli, "refund-hold", order)
    toss.refund(10000)
    before = _everything(db)
    held = []
    toss.delete.hook = lambda key: held.append(
        (not _lock_is_free(platform, sub_id), _table(db)[0]["status"], _ledger_row(db, order)["status"]))
    body = _apply(cli, "refund-apply", order, "--revoke")
    assert body == {
        "ok": True, "command": "refund-apply", "committed": True, "order": f"ch2-{sub_id}-...-20261201", "sub": sub_id,
        "ledger": {"from": "approved", "to": "canceled", "cancel_total_krw": 10000}, "toss_status": "canceled",
        "amounts": {"paid_krw": 10000, "recorded_cancel_krw": 0, "toss_cancel_krw": 10000, "increase_krw": 10000,
                    "remaining_krw": 0},
        "access": "revoke", "review_needed": False, "changed": 1, "key_left": False,
        "subscription": {"status": "expired", "cancel_at_period_end": True},
        "billing": {"next_billing_at": admin._iso(END), "has_key": False, "other_locks": False},
    }
    assert toss.delete.calls == [f"{KEY}-1"] and held == [(True, "expired", "canceled")]  # 커밋 뒤, 잠금 안, 한 번
    after = _everything(db)
    row, old = after["payment_ledger"][0], before["payment_ledger"][0]
    assert (row["status"], row["cancel_total_krw"], row["review_needed"]) == ("canceled", 10000, False)
    assert row["history"][-1] == {**row["history"][-1], "from": "approved", "to": "canceled",
                                  "reason": "refund_applied", "cancel_krw": 10000, "actor": "script"}
    assert row["history"][:-1] == old["history"]
    assert row["retain_until"] == NOW.replace(year=NOW.year + 5)
    sub = after["subscriptions"][0]
    assert (sub["status"], sub["cancel_at_period_end"], sub["toss_billing_key"]) == ("expired", True, None)
    assert sub["current_period_end"] < END
    mine, other = after["entitlements"][:2]
    assert mine["expires_at"] == sub["current_period_end"] and other == before["entitlements"][1]
    for name in ("payment_ledger", "subscriptions"):
        assert after[name][1:] == before[name][1:]
    assert after["entitlements"][2:] == before["entitlements"][2:] and after["users"] == before["users"]
    assert list_entitlements(db, 101) == {"macro": False, "fieldnote": True}
    db.rollback()
    again = _apply(cli, "refund-apply", order)  # 다시
    assert (again["reason"], again["committed"], again["changed"]) == ("already_applied", False, 0)
    assert _everything(db) == after and len(toss.delete.calls) == 1


def test_revoke_never_moves_an_ended_date_later(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    past = NOW - timedelta(days=3)
    _sql(db, "UPDATE subscriptions SET current_period_end = :p", p=past)
    _sql(db, "UPDATE entitlements SET expires_at = :p", p=past)
    toss.refund(10000)
    _apply(cli, "refund-apply", order, "--revoke")
    assert _table(db)[0]["current_period_end"] == past
    assert _table(db, "entitlements")[0]["expires_at"] == past


@pytest.mark.parametrize(("status", "end", "user", "covers"), [
    ("approved", END, None, True), ("partial_canceled", END, None, True), ("canceled", END, None, False),
    ("void", END, None, False), ("approved", NOW - timedelta(seconds=1), None, False), ("approved", None, None, False),
    ("approved", END, 999, False),
])
def test_revoke_looks_for_another_valid_payment(cli, db, toss, status, end, user, covers):  # noqa: F811
    sub_id, order = _member(db)
    toss.refund(10000)
    phrase = _preview(cli, "refund-apply", order, "--revoke")["confirm"]
    _seed(db, sub_id, _order(sub_id, 2), status=status, period_end=end, user_id=user)
    argv = ("refund-apply", "--order", order, "--revoke")
    if covers:
        _refused(cli, db, "other_payment_covers", *argv)
        _refused(cli, db, "other_payment_covers", *argv, "--apply", "--confirm", phrase)
        assert toss.delete.calls == []
        assert _apply(cli, "refund-apply", order, "--keep-access")["access"] == "keep"
    else:
        assert cli(*argv, "--apply", "--confirm", phrase)[1]["access"] == "revoke"


@pytest.mark.parametrize("cancel", [False, True])
def test_keep_access_changes_only_the_ledger(cli, db, toss, cancel):  # noqa: F811
    _sub_id, order = _member(db, cancel=cancel)
    toss.refund(10000)
    before = _everything(db)
    body = _apply(cli, "refund-apply", order, "--keep-access")
    assert (body["access"], body["changed"], body["ledger"]["to"]) == ("keep", 1, "canceled")
    assert body["subscription"] == {"status": "active", "cancel_at_period_end": cancel}
    _only_ledger_changed(before, _everything(db))
    assert _ledger_row(db, order)["status"] == "canceled" and toss.delete.calls == []


@pytest.mark.parametrize("now", ["active", "expired", "renewed"])
@pytest.mark.parametrize("applied", ["--revoke", "--keep-access"])
def test_flags_on_an_applied_refund_always_get_the_same_answer(cli, db, toss, applied, now):  # noqa: F811
    """FIX1 I1: 구독이 그 뒤 어떻게 됐든 같다."""
    sub_id, order = _member(db)
    toss.refund(10000)
    used = _preview(cli, "refund-apply", order, applied)["confirm"]
    assert cli("refund-apply", "--order", order, applied, "--apply", "--confirm", used)[1]["changed"] == 1
    _set(db, sub_id, {
        "active": "status = 'active'", "expired": "status = 'expired'",
        "renewed": "status = 'active', external_id = 'ch2-1-1767323045123459-20270101'",
    }[now])
    for flag in ("--revoke", "--keep-access"):
        argv = ("refund-apply", "--order", order, flag)
        _refused(cli, db, "access_choice_not_applicable", *argv)
        _refused(cli, db, "access_choice_not_applicable", *argv, "--apply", "--confirm", used)
    before = _everything(db)
    body = _apply(cli, "refund-apply", order)
    assert (body["reason"], body["access"], body["changed"]) == ("already_applied", "unchanged", 0)
    assert _everything(db) == before


# ---------------------------------------------------------------- refund-apply: 원장만

@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize(("case", "access"), [
    ("partial", "keep"), ("past", "unchanged_not_current"), ("ended", "unchanged_not_current"),
    ("missing", "no_subscription"), ("other_member", "no_subscription"),
])
def test_other_refunds_touch_only_the_ledger(cli, db, toss, case, access, cancel):  # noqa: F811
    sub_id, order = _member(db, current=case != "past", cancel=cancel)
    if case == "ended":
        _set(db, sub_id, "status = 'expired'")
    if case == "missing":
        _sql(db, "UPDATE payment_ledger SET subscription_id = 77")
    if case == "other_member":
        _sql(db, "UPDATE payment_ledger SET user_id = 999")
    amount = 3000 if case == "partial" else 10000
    toss.refund(amount)
    for flag in ("--revoke", "--keep-access"):
        _refused(cli, db, "access_choice_not_applicable", "refund-apply", "--order", order, flag)
    before = _everything(db)
    phrase = _preview(cli, "refund-apply", order)["confirm"]
    _refused(cli, db, "access_choice_not_applicable", "refund-apply", "--order", order, "--revoke",
             "--apply", "--confirm", phrase)
    body = _apply(cli, "refund-apply", order)
    assert (body["access"], body["changed"], body["committed"]) == (access, 1, True)
    _only_ledger_changed(before, _everything(db))
    assert _ledger_row(db, order)["cancel_total_krw"] == amount and toss.delete.calls == []


def test_refunds_accumulate(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    for amounts, flags in (((2000,), ()), ((2000, 3000), ()), ((2000, 3000, 5000), ("--keep-access",))):
        toss.refund(*amounts)
        body = _apply(cli, "refund-apply", order, *flags)
        assert body["ledger"]["cancel_total_krw"] == sum(amounts)
        row = _ledger_row(db, order)
        assert (row["cancel_total_krw"], row["status"]) == (sum(amounts), body["toss_status"])
        before = _everything(db)
        again = _apply(cli, "refund-apply", order)
        assert (again["reason"], again["changed"], again["committed"]) == ("already_applied", 0, False)
        assert _everything(db) == before
    assert [item["cancel_krw"] for item in row["history"] if item["reason"] == "refund_applied"] == [2000, 3000, 5000]


# ---------------------------------------------------------------- refund-apply: 거절

@pytest.mark.parametrize(("change", "reason"), [
    ({"status": "DONE", "balanceAmount": 10000, "cancels": None}, "not_canceled_at_toss"),
    ({"status": "DONE"}, "not_canceled_at_toss"),
    ({"status": "ABORTED"}, "not_canceled_at_toss"),
    ({"status": "SOMETHING"}, "lookup_unknown"),
    ({"orderId": "ch2-1-999999-20261201"}, "lookup_unknown"),
    ({"orderId": ""}, "lookup_unknown"),
    ({"totalAmount": 9000, "cancels": [_item(cancelAmount=9000)]}, "lookup_unknown"),
    ({"totalAmount": "10000"}, "lookup_unknown"),
    ({"totalAmount": 10000.0}, "lookup_unknown"),
    ({"balanceAmount": 1}, "lookup_unknown"),
    ({"cancels": []}, "lookup_unknown"),
    ({"cancels": None}, "lookup_unknown"),
    ({"cancels": [_item(cancelStatus="IN_PROGRESS")]}, "lookup_unknown"),
    ({"cancels": [_item(cancelAmount=9999)]}, "lookup_unknown"),
    ({"cancels": [_item(cancelAmount="10000")]}, "lookup_unknown"),
    ({"status": "PARTIAL_CANCELED"}, "lookup_unknown"),
])
def test_doubtful_answers_change_nothing(cli, db, toss, change, reason):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(10000)
    phrase = _preview(cli, "refund-apply", order, "--keep-access")["confirm"]
    toss.payment.update(change)
    argv = ("refund-apply", "--order", order, "--keep-access")
    _refused(cli, db, reason, *argv)
    _refused(cli, db, reason, *argv, "--apply", "--confirm", phrase)


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout(RAW), TossApiError(500, json.dumps({"code": "X", "message": RAW})), ValueError(RAW), None, [],
    TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}'),
])
def test_a_failed_lookup_changes_nothing(cli, db, toss, failure):  # noqa: F811
    _sub_id, order = _member(db)
    toss.payment = failure
    _refused(cli, db, "lookup_unknown", "refund-apply", "--order", order)


@pytest.mark.parametrize("status", ["partial_canceled", "canceled"])
def test_a_smaller_total_than_recorded_is_doubtful(cli, db, toss, status):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status)
    _sql(db, "UPDATE payment_ledger SET cancel_total_krw = 5000")
    toss.refund(3000)
    _refused(cli, db, "lookup_unknown", "refund-apply", "--order", order)


@pytest.mark.parametrize("status", ["attempted", "unknown", "void", "declined"])
def test_refund_refuses_other_states_without_asking_toss(cli, db, toss, status):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status)
    _refused(cli, db, "not_refundable", "refund-apply", "--order", order)
    assert toss.lookups == 0


# ---------------------------------------------------------------- 웹훅과의 순서

@pytest.mark.parametrize("flag", ["--revoke", "--keep-access"])
def test_webhook_before_the_refund_is_applied(cli, db, toss, flag):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(10000)
    assert _webhook(db, order) == (200, "cancel_signal")
    body = _apply(cli, "refund-apply", order, flag)
    assert body["review_needed"] is False and body["subscription"]["cancel_at_period_end"] is (flag == "--revoke")
    assert _ledger_row(db, order)["review_needed"] is False


@pytest.mark.parametrize("amounts", [(10000,), (3000,)])
def test_a_late_webhook_mark_is_left_on(cli, db, toss, amounts):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(*amounts)
    _apply(cli, "refund-apply", order, *(("--keep-access",) if amounts == (10000,) else ()))
    for _time in (1, 2):
        assert _webhook(db, order) == (200, "already_recorded")
        before = _everything(db)
        assert before["payment_ledger"][0]["review_needed"] is False
        assert before["subscriptions"][0]["cancel_at_period_end"] is False
        for flag in ("--revoke", "--keep-access"):
            _refused(cli, db, "access_choice_not_applicable", "refund-apply", "--order", order, flag)
        body = _apply(cli, "refund-apply", order)
        assert (body["reason"], body["changed"], body["review_needed"]) == ("already_applied", 0, False)
        assert _everything(db) == before


def test_a_webhook_for_more_refund_is_applied(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(2000)
    _apply(cli, "refund-apply", order)
    toss.refund(2000, 3000)
    _webhook(db, order)
    body = _apply(cli, "refund-apply", order)
    assert "reason" not in body and body["ledger"]["cancel_total_krw"] == 5000


def test_a_grant_that_never_landed_keeps_the_mark_until_the_full_refund(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db, current=False, period_end=None)
    _sql(db, "UPDATE payment_ledger SET review_needed = TRUE")
    toss.refund(4000)
    assert _apply(cli, "refund-apply", order)["review_needed"] is True
    again = _apply(cli, "refund-apply", order)
    assert (again["reason"], again["changed"], again["review_needed"]) == ("already_applied", 0, True)
    toss.refund(4000, 6000)
    assert _apply(cli, "refund-apply", order)["review_needed"] is False


# ---------------------------------------------------------------- 재확인·잠금

@pytest.mark.parametrize("command", ["refund-hold", "refund-apply"])
@pytest.mark.parametrize("change", ["webhook", "ledger", "period", "subscription", "cancel", "ended"])
def test_a_change_after_the_preview_is_refused(cli, db, toss, command, change):  # noqa: F811
    sub_id, order = _member(db)
    toss.refund(10000)
    flags = ("--revoke",) if command == "refund-apply" else ()
    phrase = _preview(cli, command, order, *flags)["confirm"]
    if change == "webhook":
        _webhook(db, order)
    elif change in ("ledger", "period"):
        column = "updated_at" if change == "ledger" else "period_end"
        _sql(db, f"UPDATE payment_ledger SET {column} = {column} + interval '1 microsecond'")
    else:
        _set(db, sub_id, {
            "subscription": "updated_at = updated_at + interval '1 microsecond'",
            "cancel": "cancel_at_period_end = TRUE", "ended": "status = 'expired'",
        }[change])
    _refused(cli, db, "state_changed", command, "--order", order, *flags, "--apply", "--confirm", phrase)
    assert toss.delete.calls == []


@pytest.mark.parametrize("current", [True, False])
def test_a_larger_refund_after_the_preview_is_refused(cli, db, toss, current):  # noqa: F811
    _sub_id, order = _member(db, current=current)
    toss.refund(2000)
    phrase = _preview(cli, "refund-apply", order)["confirm"]
    for amounts in ((2000, 3000), (2000, 8000)):
        toss.refund(*amounts)
        _refused(cli, db, "state_changed", "refund-apply", "--order", order, "--apply", "--confirm", phrase)


@pytest.mark.parametrize("command", ["refund-hold", "refund-apply"])
def test_busy_while_another_connection_holds_a_lock(cli, db, platform, toss, monkeypatch, command):  # noqa: F811
    sub_id, order = _member(db, current=False)
    toss.refund(10000)
    phrase = _preview(cli, command, order)["confirm"]
    argv = (command, "--order", order, "--apply", "--confirm", phrase)
    looked = toss.lookups
    engine = _other_engine(platform)
    lock = ws._acquire_billing_lock(engine, sub_id)
    try:
        _refused(cli, db, "busy", *argv)
    finally:
        ws._release_billing_lock(lock, sub_id)
        engine.dispose()
    assert toss.lookups == looked  # 구독 잠금을 잡은 뒤에만 토스에 묻는다
    monkeypatch.setattr(admin, "_LOCK_TIMEOUT", "200ms")
    for row in ("users WHERE id = 101", f"subscriptions WHERE id = {sub_id}"):
        with Session(platform["engine"]) as other:
            other.execute(text(f"SELECT 1 FROM {row} FOR UPDATE"))
            _refused(cli, db, "busy", *argv)
    assert _lock_is_free(platform, sub_id)
    assert cli(*argv)[1]["changed"] == 1


def test_webhook_and_renewal_wait_while_a_refund_is_applied(cli, db, platform, toss):  # noqa: F811
    sub_id, order = _member(db)
    toss.refund(10000)
    phrase = _preview(cli, "refund-apply", order, "--revoke")["confirm"]
    seen = []

    def during(_order):
        toss.hook = None
        with Session(platform["engine"]) as other:
            seen.append(_webhook(other, order))
            seen.append(ws._process_due(other, sub_id, END + timedelta(hours=1)))

    toss.hook = during
    body = cli("refund-apply", "--order", order, "--revoke", "--apply", "--confirm", phrase)[1]
    assert body["access"] == "revoke" and seen == [(503, "busy"), "skipped"]
    assert ws._process_due(db, sub_id, END + timedelta(hours=1)) == "skipped"


# ---------------------------------------------------------------- 실패한 뒤

@pytest.mark.parametrize("command", ["refund-hold", "refund-apply"])
@pytest.mark.parametrize("code", [None, "40P01"])
def test_an_error_during_the_commit_is_unknown(cli, db, toss, monkeypatch, command, code):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(10000)
    flags = ("--revoke",) if command == "refund-apply" else ()
    phrase = _preview(cli, command, order, *flags)["confirm"]

    class Broken(Exception):
        pgcode = code

    def commit(_conn):
        raise OperationalError("COMMIT", {}, Broken())

    monkeypatch.setattr(Connection, "commit", commit)
    got, body = cli(command, "--order", order, *flags, "--apply", "--confirm", phrase)
    assert (got, body["reason"], "committed" in body) == (2, "internal_error type=OperationalError", False)
    assert toss.delete.calls == []


def test_a_failed_second_write_undoes_the_first(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(10000)
    phrase = _preview(cli, "refund-apply", order, "--revoke")["confirm"]
    _sql(db, "ALTER TABLE entitlements ADD CONSTRAINT s3d2_keep CHECK (expires_at > now() + interval '1 day')")
    try:
        _refused(cli, db, "internal_error type=IntegrityError", "refund-apply", "--order", order, "--revoke",
                 "--apply", "--confirm", phrase)
    finally:
        db.rollback()
        _sql(db, "ALTER TABLE entitlements DROP CONSTRAINT s3d2_keep")
    assert toss.delete.calls == []


def test_a_key_that_stays_is_reported_and_dropped_later(cli, db, toss):  # noqa: F811
    sub_id, order = _member(db)
    toss.refund(10000)

    def fail(_key):
        raise TossApiError(500, json.dumps({"code": "X", "message": KEY}))

    toss.delete.hook = fail
    body = _apply(cli, "refund-apply", order, "--revoke")
    assert (body["ok"], body["committed"], body["key_left"]) == (True, True, True)
    assert (_table(db)[0]["status"], _table(db)[0]["toss_billing_key"]) == ("expired", f"{KEY}-1")
    assert ws._process_due(db, sub_id, END + timedelta(hours=1)) == "skipped"
    toss.delete.hook = None
    phrase = cli("drop-key", "--sub", sub_id)[1]["confirm"]
    assert cli("drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)[1]["reason"] == "dropped"
    assert _table(db)[0]["toss_billing_key"] is None


def test_a_key_another_live_row_uses_is_left_alone(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db, key=f"{KEY}-shared")
    _add(db, 2, key=f"{KEY}-shared")
    toss.refund(10000)
    assert _apply(cli, "refund-apply", order, "--revoke")["key_left"] is True
    assert toss.delete.calls == []


@pytest.mark.parametrize("broken", ["drop", "no_key"])
def test_after_the_commit_key_trouble_never_hides_the_result(cli, db, toss, monkeypatch, broken):  # noqa: F811
    sub_id, order = _member(db)
    if broken == "no_key":
        _set(db, sub_id, "toss_billing_key = NULL")
    else:
        monkeypatch.setattr(ws, "_drop_billing_key", lambda *a: (_ for _ in ()).throw(RuntimeError(KEY)))
    toss.refund(10000)
    body = _apply(cli, "refund-apply", order, "--revoke")
    assert (body["ok"], body["committed"], body["key_left"]) == (True, True, broken == "drop")
    assert toss.delete.calls == []


# ---------------------------------------------------------------- 인자·출력

@pytest.mark.parametrize("argv", [
    ("refund-hold",), ("refund-apply",), ("refund-hold", "--order", "short"), ("refund-hold", "--order", "x" * 65),
    ("refund-hold", "--order", "ch2-1-1 -2026"), ("refund-hold", "--order", "ch2-1-1-2026\n"),
    ("refund-hold", "--order", "주문번호여섯자"), ("refund-hold", "--order", "ORDER", "--sub", "1"),
    ("refund-apply", "--order", "ORDER", "--sub", "1"), ("refund-hold", "--order", "ORDER", "--revoke"),
    ("refund-hold", "--order", "ORDER", "--keep-access"), ("block", "--sub", "1", "--order", "ORDER"),
    ("block-all", "--order", "ORDER"), ("leftover-keys", "--order", "ORDER"),
    ("drop-key", "--sub", "1", "--order", "ORDER"), ("block", "--sub", "1", "--revoke"), ("block-all", "--keep-access"),
    ("refund-hold", "--order", "ORDER", "--confirm", "TEST x"),
])
def test_bad_arguments(cli, db, monkeypatch, argv):  # noqa: F811
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    _sub_id, order = _member(db)
    _refused(cli, db, "bad_arguments", *(order if arg == "ORDER" else arg for arg in argv))


def test_common_refusals(cli, db, monkeypatch):  # noqa: F811
    _sub_id, order = _member(db)
    argv = ("refund-hold", "--order", order)
    _refused(cli, db, "confirm_required", *argv, "--apply")
    _refused(cli, db, "test_phrase_required", *argv, "--apply", "--confirm", "REFUND-HOLD")
    _refused(cli, db, "destination_argument", *argv, "--database-url", "x")
    monkeypatch.setattr(settings, "toss_secret_key", "")
    _refused(cli, db, "toss_unconfigured", "refund-apply", "--order", order)
    assert _preview(cli, "refund-hold", order)["will_change"] == 1


def test_the_lookup_address_is_not_logged(cli, db, monkeypatch):  # noqa: F811
    """실제 httpx 길. 조회 주소에 든 주문번호가 로그에 남지 않는다(cli가 검사한다)."""
    _sub_id, order = _member(db)
    asked = []

    def answer(request):
        asked.append(str(request.url))
        return httpx.Response(200, json={
            "orderId": order, "status": "CANCELED", "totalAmount": 10000, "balanceAmount": 0,
            "paymentKey": PAYMENT_KEY, "cancels": [_item()],
        })

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    monkeypatch.setattr(billing_report, "get_payment_by_order", toss_client.get_payment_by_order)
    assert _preview(cli, "refund-apply", order)["access"] == "choice_required"
    assert len(asked) == 1 and order in asked[0]


def test_the_report_names_the_new_reasons():
    for reason in ("refund_pending", "refund_applied"):
        assert billing_report._reason(reason) == reason


# ---------------------------------------------------------------- payment_ledger

def _cancel(db, order, to_status, total, **kwargs):  # noqa: F811
    values = {"canceled_at": NOW, "at": NOW, "basis": "lookup", "actor": "script", **kwargs}
    done = pl.record_cancel(db, order, to_status=to_status, cancel_total_krw=total, **values)
    db.commit()
    return done


@pytest.mark.parametrize(("status", "recorded", "to_status", "total", "done"), [
    ("approved", 0, "canceled", 10000, True), ("approved", 0, "partial_canceled", 1, True),
    ("partial_canceled", 2000, "partial_canceled", 2001, True), ("partial_canceled", 2000, "canceled", 10000, True),
    ("approved", 0, "partial_canceled", 0, False), ("partial_canceled", 2000, "partial_canceled", 2000, False),
    ("partial_canceled", 2000, "partial_canceled", 1999, False), ("approved", 0, "canceled", 10001, False),
    ("approved", 0, "canceled", 9999, False), ("approved", 0, "partial_canceled", 10000, False),
    ("approved", 0, "partial_canceled", 10001, False), ("canceled", 0, "canceled", 10000, False),
    *((status, 0, "canceled", 10000, False) for status in ("attempted", "unknown", "void", "declined")),
])
def test_record_cancel_conditions(db, status, recorded, to_status, total, done):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status)
    _sql(db, "UPDATE payment_ledger SET cancel_total_krw = :r", r=recorded)
    before = _ledger_row(db, order)
    assert _cancel(db, order, to_status, total) is done
    row = _ledger_row(db, order)
    if done:
        assert (row["status"], row["cancel_total_krw"]) == (to_status, total)
        assert row["history"][-1]["cancel_krw"] == total - recorded
    else:
        assert row == before


def test_record_cancel_never_shortens_the_retention(db):  # noqa: F811
    _sub_id, order = _member(db)
    before = _ledger_row(db, order)["retain_until"]
    _cancel(db, order, "partial_canceled", 1000, canceled_at=NOW - timedelta(days=400))
    assert _ledger_row(db, order)["retain_until"] == before
    _cancel(db, order, "partial_canceled", 2000)
    assert _ledger_row(db, order)["retain_until"] == NOW.replace(year=NOW.year + 5)


@pytest.mark.parametrize("stamp", ["", None, "not-a-time"])
def test_an_unreadable_cancel_time_uses_now(cli, db, toss, stamp):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(1000, 1000)
    toss.payment["cancels"][0]["canceledAt"] = (NOW - timedelta(days=5)).isoformat()
    toss.payment["cancels"][1]["canceledAt"] = stamp
    _apply(cli, "refund-apply", order)
    assert _ledger_row(db, order)["retain_until"] >= NOW.replace(year=NOW.year + 5)


def test_recovering_a_grant_keeps_the_refund_mark(db):  # noqa: F811
    _sub_id, order = _member(db, period_end=None)
    assert pl.flag_refund_pending(db, order, at=NOW, actor="script") is True
    assert pl.flag_refund_pending(db, order, at=NOW, actor="script") is False
    pl.record_approved(
        db, order, at=NOW, basis="lookup", payment_key=None, approved_at=NOW, period_start=NOW, period_end=END)
    db.commit()
    row = _ledger_row(db, order)
    assert (row["period_end"], row["review_needed"]) == (END, True)


# ---------------------------------------------------------------- 쓰기 범위

def test_the_way_to_only_clear_the_mark_is_gone():
    root = Path(orders.__file__).resolve().parents[2]
    names = ("billing_refund", "billing_refund_orders", "billing_report", "payment_ledger")
    for path in (*(root / "app" / "platform" / f"{name}.py" for name in names),
                 root / "scripts" / "platform_billing_refund.py"):
        source = path.read_text(encoding="utf-8")
        for word in ("clear_refund_review", "refund_confirmed", "review_cleared"):
            assert word not in source


def test_the_refund_source_stays_in_its_tables():
    source = Path(orders.__file__).read_text(encoding="utf-8")
    for word in ("INSERT", "DELETE"):
        assert word not in source
    touched = set(re.findall(r"\b(FROM|UPDATE|JOIN|INTO)\s+([a-z_]+)", source))
    assert {table for _verb, table in touched} == {"payment_ledger", "subscriptions", "entitlements", "users"}
    # 원장 쓰기는 payment_ledger 모듈 함수로만, 회원 표는 행 잠금만 한다
    assert {table for verb, table in touched if verb == "UPDATE"} == {"subscriptions", "entitlements"}
