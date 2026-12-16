"""PAY-S3D5: 갱신이 승인 뒤 전액 취소된 결제를 원장에 사실대로 적는다 · 실패 코드 제한 · 로그 주문번호 가리기.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 건너뛴다). 틀은 PAY-S3D2~S3D4 시험의 것이다.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app.platform import billing_refund_orders, billing_report
from app.platform import payment_ledger as pl
from app.platform import web_subscription as ws
from app.platform.toss_client import TossApiError, order_label
from test_access_v2 import END as SIGNUP_AT
from test_access_v2 import START
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_pay_s3b_renewal_gate import Toss
from test_pay_s3c_signup import _activate, _pending, _subs
from test_pay_s3c_signup import _member as _signup_member
from test_pay_s3d1_admin import CUSTOMER, EMAIL, KEY, _add, _lock_is_free, _set, _table
from test_pay_s3d2_refund import (
    END, NOW, PAYMENT_KEY, RAW, _apply, _everything, _item, _ledger_row, _member, _order, _reasons, _seed, _sql,
    _webhook,
)
from test_pay_s3d2_refund import cli, toss  # noqa: F401 - fixtures
from test_pay_s3d3_review import HOUR, _flag, _locked, _now
from test_pay_s3d3_review import charges  # noqa: F401 - fixture
from test_pay_s3d4_settle import APPROVED_AT, SETTLE, _answer, _frame, _stuck  # noqa: F401 - _frame은 fixture
from test_platform_billing_report import ro, roles, run_json  # noqa: F401 - fixtures

KEY_1 = f"{KEY}-1"
UNCONFIRMED = ("cancel_signal", "canceled_unconfirmed")  # 확인 안 된 취소가 처음 보였을 때 붙는 이력


@pytest.fixture(autouse=True)
def _no_secrets(request, caplog):
    """시험마다 끝에서 로그에 비밀값·전체 주문번호가, 원장 이력·실패 코드에 바깥 값이 없는지 본다."""
    caplog.set_level("DEBUG")
    session = request.getfixturevalue("db")
    yield
    session.rollback()
    rows = session.execute(text("SELECT order_id, history::text, failed_code FROM payment_ledger")).all()
    session.rollback()
    logs = "\n".join(record.getMessage() for record in caplog.get_records("call"))
    for order_id, _history, _code in rows:
        assert order_id not in logs
    written = logs + "".join(f"{history}{code}" for _order_id, history, code in rows)
    for secret in (KEY, CUSTOMER, EMAIL, PAYMENT_KEY, RAW, "issued-key"):
        assert secret not in written


@pytest.fixture
def late(db, toss, monkeypatch):  # noqa: F811
    """카드 키가 있고 청구할 때가 지난 구독과, 승인 응답을 잃은 이번 회차 주문. 갱신도 같은 토스 대역을 본다."""
    monkeypatch.setattr(ws, "get_payment_by_order", toss.lookup)

    def make(**kwargs):
        return _stuck(db, key=KEY_1, **kwargs)

    return make


def _canceled(toss, *amounts):  # noqa: F811
    toss.refund(*(amounts or (10000,)))
    toss.payment["approvedAt"] = APPROVED_AT.isoformat()


def _five_years(db, at):  # noqa: F811
    value = db.execute(text("SELECT CAST(:t AS timestamptz) + INTERVAL '5 years'"), {"t": at}).scalar()
    db.rollback()
    return value


def _ended(db, sub_id, before):  # noqa: F811
    """구독은 past_due와 빈 키만 바뀌었고, 이용권과 회원은 그대로다."""
    after = _everything(db)
    old, = (row for row in before["subscriptions"] if row["id"] == sub_id)
    new, = (row for row in after["subscriptions"] if row["id"] == sub_id)
    assert new == {**old, "status": "past_due", "toss_billing_key": None, "updated_at": new["updated_at"]}
    for name in ("entitlements", "users"):
        assert after[name] == before[name]


def _closed(db, order, reasons, basis="lookup"):  # noqa: F811
    row = _ledger_row(db, order)
    assert (row["status"], row["cancel_total_krw"], row["review_needed"]) == ("canceled", 10000, False)
    assert (row["approved_at"], row["toss_payment_key"]) == (APPROVED_AT, PAYMENT_KEY)
    assert (row["period_start"], row["period_end"], row["failed_code"]) == (None, None, None)
    assert row["retain_until"] == _five_years(db, NOW)  # 취소 시각(NOW)이 승인 시각보다 늦다
    assert _reasons(row) == [*reasons, "grant_failed_canceled", "refund_applied"]
    approved, canceled = row["history"][-2:]
    assert approved["to"] == canceled["from"] == "approved"
    assert (canceled["to"], canceled["cancel_krw"]) == ("canceled", 10000)
    assert {(item["basis"], item["actor"]) for item in (approved, canceled)} == {(basis, "system")}


# ---------------------------------------------------------------- 1·2·3. 웹훅과 갱신의 순서, 조회와 승인 응답

@pytest.mark.parametrize("ledger", ["attempted", "unknown"])
def test_webhook_first_then_renewal(db, toss, charges, late, ledger):  # noqa: F811
    sub_id, order = late(ledger=ledger)
    _canceled(toss)
    assert _webhook(db, order) == (200, "cancel_signal")
    marked = _ledger_row(db, order)
    assert marked["review_needed"] is True and _locked(db)
    before = _everything(db)
    assert ws.renew_due_subscriptions(db) == 0
    _closed(db, order, _reasons(marked))
    _ended(db, sub_id, before)
    assert toss.delete.calls == [KEY_1] and charges == [] and not _locked(db)
    done = _everything(db)
    assert _webhook(db, order) == (200, "already_recorded")
    assert ws.renew_due_subscriptions(db) == 0
    assert _everything(db) == done and toss.delete.calls == [KEY_1] and charges == []


@pytest.mark.parametrize("ledger", ["attempted", "unknown"])
def test_renewal_first_then_webhook(db, toss, charges, late, ledger):  # noqa: F811
    sub_id, order = late(ledger=ledger)
    _canceled(toss)
    reasons, before = _reasons(_ledger_row(db, order)), _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, reasons)
    _ended(db, sub_id, before)
    done = _everything(db)
    for _ in range(2):
        assert _webhook(db, order) == (200, "already_recorded")
    assert _everything(db) == done and not _locked(db) and charges == [] and toss.delete.calls == [KEY_1]


def test_a_canceled_order_without_a_ledger_row(db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _sql(db, "DELETE FROM payment_ledger")
    _canceled(toss)
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, ["lookup_declined"])
    _ended(db, sub_id, before)
    assert charges == []


def _charge_answers(monkeypatch, toss, calls):  # noqa: F811
    """조회에는 거래가 없고, 승인 호출의 응답이 toss.payment다."""
    def absent(_order):
        raise TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}')

    def charge(_key, **params):
        calls.append(params["order_id"])
        return {"orderId": params["order_id"], **toss.payment}

    monkeypatch.setattr(ws, "get_payment_by_order", absent)
    monkeypatch.setattr(ws, "charge_billing", charge)


def test_the_charge_response_is_already_canceled(db, toss, monkeypatch):  # noqa: F811
    due, calls = NOW - HOUR, []
    sub_id = _add(db, due=due, end=due)
    order = ws.order_id_for(sub_id, due, START)
    _canceled(toss)
    _charge_answers(monkeypatch, toss, calls)
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, ["lookup_absent"], basis="charge_response")
    _ended(db, sub_id, before)
    assert calls == [order] and toss.delete.calls == [KEY_1]
    assert _webhook(db, order) == (200, "already_recorded") and not _locked(db)


# ---------------------------------------------------------------- 4. 앞뒤 안 맞는 취소 응답

DOUBTFUL = [
    {"balanceAmount": "missing"}, {"balanceAmount": None}, {"balanceAmount": 10000}, {"balanceAmount": 1},
    {"balanceAmount": False}, {"cancels": None}, {"cancels": []}, {"cancels": {}},
    {"cancels": [_item(cancelAmount=9000)]}, {"cancels": [_item(), _item(cancelAmount=1)]},
    {"cancels": [_item(cancelStatus="IN_PROGRESS")]}, {"cancels": [_item(cancelStatus=None)]},
    {"cancels": [_item(cancelAmount="10000")]}, {"cancels": ["x"]},
    {"totalAmount": "10000"}, {"totalAmount": 10000.0}, {"totalAmount": True}, {"totalAmount": None},
    {"totalAmount": "missing"}, {"totalAmount": 9000},
    {"totalAmount": 9000, "cancels": [_item(cancelAmount=9000)]},  # 스스로는 맞지만 우리 금액이 아니다
    {"totalAmount": 20000, "cancels": [_item(), _item()]},
]


def _doubt(toss, change):  # noqa: F811
    _canceled(toss)
    for name, value in change.items():
        if value == "missing":
            del toss.payment[name]
        else:
            toss.payment[name] = value


@pytest.mark.parametrize("change", DOUBTFUL)
def test_a_doubtful_cancel_closes_nothing(db, toss, charges, late, change):  # noqa: F811
    sub_id, order = late(ledger="attempted")
    reasons = _reasons(_ledger_row(db, order))
    _doubt(toss, change)
    before = _everything(db)
    for now in (_now(), NOW + 49 * HOUR, NOW + timedelta(days=10)):
        assert ws._process_due(db, sub_id, now) == "unknown"
        assert ws.renew_due_subscriptions(db, now=now) == 0
    after = _everything(db)
    for name in ("subscriptions", "entitlements", "users"):
        assert after[name] == before[name]
    row = _ledger_row(db, order)
    assert (row["status"], row["approved_at"], row["review_needed"]) == ("unknown", None, True)
    assert _reasons(row) == [*reasons, *UNCONFIRMED]
    assert charges == [] and toss.delete.calls == []
    _canceled(toss)  # 답이 맞아지면 다음 실행이 닫는다
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, [*reasons, *UNCONFIRMED])


@pytest.mark.parametrize("change", [DOUBTFUL[0], DOUBTFUL[-2], {"orderId": "ch2-9-9-20260101"}])
def test_a_doubtful_charge_response_closes_nothing(db, toss, monkeypatch, change):  # noqa: F811
    due, calls = NOW - HOUR, []
    sub_id = _add(db, due=due, end=due)
    order = ws.order_id_for(sub_id, due, START)
    _doubt(toss, change)
    _charge_answers(monkeypatch, toss, calls)
    before = _table(db)
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    row = _ledger_row(db, order)
    assert (row["status"], _reasons(row)) == ("unknown", ["lookup_absent", *UNCONFIRMED])
    assert row["history"][-1]["basis"] == "charge_response"
    assert _table(db) == before and toss.delete.calls == [] and calls == [order]


# 같은 취소 거래 키가 되풀이된 응답. 금액 합만 보면 전액 취소다. 키에 RAW를 넣어 로그·이력에 새지 않는지도 본다.
ONE, TWO, NO_KEY = f"{RAW}-1", f"{RAW}-2", object()
REPEATED = [
    ((5000, 5000), (ONE, ONE)), ((3000, 3000, 4000), (ONE, ONE, TWO)), ((3000, 4000, 3000), (ONE, TWO, ONE)),
    ((3000, 3000, 4000), (ONE, NO_KEY, ONE)),
]
NOT_REPEATED = [(ONE, TWO), (ONE, NO_KEY), (NO_KEY, NO_KEY), (None, None), ("", ""), (7, 7), ({}, {})]


def _canceled_with_keys(toss, amounts, keys):  # noqa: F811
    _canceled(toss, *amounts)
    for item, key in zip(toss.payment["cancels"], keys, strict=True):
        if key is not NO_KEY:
            item["transactionKey"] = key


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize(("amounts", "keys"), REPEATED)
def test_a_repeated_cancel_closes_nothing(db, toss, charges, late, amounts, keys, marked):  # noqa: F811
    sub_id, order = late(ledger="unknown" if marked else "attempted")
    _canceled_with_keys(toss, amounts, keys)
    if marked:
        assert _webhook(db, order) == (200, "cancel_signal")
    before, old = _everything(db), _ledger_row(db, order)
    for now in (_now(), NOW + 49 * HOUR):
        assert ws._process_due(db, sub_id, now) == "unknown"
        assert ws.renew_due_subscriptions(db, now=now) == 0
    after = _everything(db)
    for name in ("subscriptions", "entitlements", "users"):
        assert after[name] == before[name]
    row = _ledger_row(db, order)
    assert (row["status"], row["cancel_total_krw"], row["approved_at"]) == ("unknown", 0, None)
    assert row["review_needed"] is True and _locked(db)
    # 이미 미확정이고 표시가 켜져 있던 행에는 이력을 더 쌓지 않는다
    reasons = [*_reasons(old), *([] if marked else UNCONFIRMED)]
    assert _reasons(row) == reasons
    assert charges == [] and toss.delete.calls == []
    _canceled_with_keys(toss, (5000, 5000), (ONE, TWO))  # 중복이 풀리면 다음 실행이 닫는다
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, reasons)
    _ended(db, sub_id, before)
    assert charges == [] and toss.delete.calls == [KEY_1] and not _locked(db)


@pytest.mark.parametrize(("amounts", "keys"), REPEATED)
def test_a_repeated_cancel_in_the_charge_response_closes_nothing(db, toss, monkeypatch, amounts, keys):  # noqa: F811
    due, calls = NOW - HOUR, []
    sub_id = _add(db, due=due, end=due)
    order = ws.order_id_for(sub_id, due, START)
    _canceled_with_keys(toss, amounts, keys)
    _charge_answers(monkeypatch, toss, calls)
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    row = _ledger_row(db, order)
    assert (row["status"], row["cancel_total_krw"], row["review_needed"]) == ("unknown", 0, True)
    assert _reasons(row) == ["lookup_absent", *UNCONFIRMED]
    assert row["history"][-1]["basis"] == "charge_response"
    assert {**_everything(db), "payment_ledger": 0} == {**before, "payment_ledger": 0}
    monkeypatch.setattr(ws, "get_payment_by_order", toss.lookup)  # 다음 실행부터는 조회가 답한다
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    assert calls == [order] and toss.delete.calls == []
    _canceled_with_keys(toss, (5000, 5000), (ONE, TWO))
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, ["lookup_absent", *UNCONFIRMED])
    _ended(db, sub_id, before)
    assert calls == [order] and toss.delete.calls == [KEY_1]


@pytest.mark.parametrize("where", ["lookup", "charge_response"])
@pytest.mark.parametrize("keys", NOT_REPEATED)
def test_cancels_without_a_repeated_key_still_close(db, toss, monkeypatch, late, keys, where):  # noqa: F811
    _canceled_with_keys(toss, (5000, 5000), keys)
    if where == "lookup":
        sub_id, order = late()
        reasons = _reasons(_ledger_row(db, order))
    else:
        due = NOW - HOUR
        sub_id = _add(db, due=due, end=due)
        order, reasons = ws.order_id_for(sub_id, due, START), ["lookup_absent"]
        _charge_answers(monkeypatch, toss, [])
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, reasons, basis=where)
    _ended(db, sub_id, before)
    assert toss.delete.calls == [KEY_1]


def test_a_doubtful_cancel_stays_in_the_report(db, toss, late, ro, caplog):  # noqa: F811
    sub_id, order = late(ledger="attempted", due=NOW - 30 * HOUR, at=NOW - 30 * HOUR)
    _doubt(toss, {"balanceAmount": 10000})
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    stale, = (r.getMessage() for r in caplog.records if "over 24h" in r.getMessage())
    assert stale == f"billing result unknown for over 24h sub_id={sub_id} order_id={order_label(order)}"
    report = run_json(now=_now())[1]
    assert report["ledger_open"]["count"] == 1 and report["ledger_open_over_24h"] == 1
    shown, = report["ledger_review"]["rows"]
    assert (shown["status"], shown["reasons"]) == ("unknown", ["lookup_absent", *UNCONFIRMED])


def test_the_report_names_the_new_reasons():
    assert billing_report._reason("canceled_unconfirmed") == "canceled_unconfirmed"
    assert billing_report._reason("grant_failed_canceled") == "grant_failed"


# ---------------------------------------------------------------- 4-2. 취소를 본 뒤 조회가 "거래 없음"으로 바뀐다

def _unconfirmed(toss, shape):  # noqa: F811
    if shape == "repeated":
        _canceled_with_keys(toss, (5000, 5000), (ONE, ONE))
    else:
        _doubt(toss, {shape: "missing"})


SHAPES = ["repeated", "balanceAmount", "cancels"]


def _blocked_without_a_trace(db, toss, sub_id, calls, expected):  # noqa: F811
    """조회가 거래 없음이어도 승인 호출이 없고 네 표가 한 글자도 안 바뀐다."""
    _answer(toss, "absent")
    before, deleted = _everything(db), list(toss.delete.calls)
    for _ in range(2):
        assert ws._process_due(db, sub_id, _now()) == "blocked"
        assert ws.renew_due_subscriptions(db) == 0
    assert _everything(db) == before and calls == expected and toss.delete.calls == deleted


@pytest.mark.parametrize("ledger", ["attempted", "unknown"])
@pytest.mark.parametrize("shape", SHAPES)
def test_an_unconfirmed_cancel_is_never_charged_again(db, toss, charges, late, caplog, shape, ledger):  # noqa: F811
    sub_id, order = late(ledger=ledger)
    _unconfirmed(toss, shape)
    before = _everything(db)
    for _ in range(2):
        assert ws._process_due(db, sub_id, _now()) == "unknown"
    row = _ledger_row(db, order)
    assert (row["status"], row["review_needed"]) == ("unknown", True) and _reasons(row).count("cancel_signal") == 1
    _blocked_without_a_trace(db, toss, sub_id, charges, [])
    assert f"BILLING_REVIEW blocked sub_id={sub_id} order={order_label(order)}" in caplog.text
    _canceled(toss)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, _reasons(row))
    _ended(db, sub_id, before)
    assert charges == [] and toss.delete.calls == [KEY_1] and not _locked(db)


@pytest.mark.parametrize("shape", SHAPES)
def test_an_unconfirmed_charge_response_is_never_charged_again(db, toss, monkeypatch, shape):  # noqa: F811
    due, calls = NOW - HOUR, []
    sub_id = _add(db, due=due, end=due)
    order = ws.order_id_for(sub_id, due, START)
    _unconfirmed(toss, shape)
    _charge_answers(monkeypatch, toss, calls)
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    row = _ledger_row(db, order)
    assert row["review_needed"] is True and {i["basis"] for i in row["history"][-2:]} == {"charge_response"}
    _blocked_without_a_trace(db, toss, sub_id, calls, [order])


def test_a_refunded_order_whose_mark_was_turned_off_is_marked_again(cli, db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _answer(toss, "PARTIAL_CANCELED")
    _apply(cli, SETTLE, order)
    _canceled(toss, 3000, 7000)
    _apply(cli, "refund-apply", order)
    _unconfirmed(toss, "balanceAmount")
    assert _webhook(db, order) == (200, "cancel_signal")
    _canceled(toss, 3000, 7000)
    assert _apply(cli, "review-off", order, "--why", "late-signal")["changed"] == 1
    off = _ledger_row(db, order)
    assert (off["status"], off["review_needed"]) == ("canceled", False)
    _unconfirmed(toss, "repeated")
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    row = _ledger_row(db, order)
    assert row == {**off, "review_needed": True, "updated_at": row["updated_at"]}  # 이력은 이미 있어 더 붙지 않는다
    _blocked_without_a_trace(db, toss, sub_id, charges, [])
    assert _ledger_row(db, order) == row


PAID = [("approved", 0), ("partial_canceled", 3000), ("canceled", 10000)]


def _recorded(db, order, status, total):  # noqa: F811
    _sql(db, "UPDATE payment_ledger SET status = :s, cancel_total_krw = :t WHERE order_id = :o", s=status, t=total, o=order)


@pytest.mark.parametrize(("status", "total"), PAID)
def test_a_paid_order_is_not_charged_even_without_a_mark(db, platform, toss, charges, late, caplog, status, total):  # noqa: F811
    sub_id, order = late()
    _recorded(db, order, status, total)
    assert not _locked(db)
    _blocked_without_a_trace(db, toss, sub_id, charges, [])
    assert f"BILLING_REVIEW paid_order sub_id={sub_id} order={order_label(order)} ledger={status}" in caplog.text
    assert _lock_is_free(platform, sub_id)


@pytest.mark.parametrize(("status", "total"), PAID)
@pytest.mark.parametrize("how", ["overdue", "cancel_scheduled"])
def test_a_paid_order_still_expires_without_a_charge(db, toss, charges, late, status, total, how):  # noqa: F811
    """청구 없이 끝내는 길은 전과 같다."""
    sub_id, order = late()
    _recorded(db, order, status, total)
    if how == "cancel_scheduled":
        _set(db, sub_id, "cancel_at_period_end = TRUE")
    _answer(toss, "absent")
    before = _ledger_row(db, order)
    assert ws._process_due(db, sub_id, NOW + 49 * HOUR if how == "overdue" else _now()) == "expired"
    sub, = _table(db)
    assert (sub["status"], sub["toss_billing_key"]) == ("expired", None) and charges == []
    assert _ledger_row(db, order) == before


def test_an_unconfirmed_cancel_expires_after_48_hours(db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _unconfirmed(toss, "repeated")
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    _answer(toss, "absent")
    assert ws._process_due(db, sub_id, NOW + 49 * HOUR) == "expired"
    sub, = _table(db)
    assert (sub["status"], sub["toss_billing_key"]) == ("expired", None)
    assert charges == [] and toss.delete.calls == [KEY_1]
    row = _ledger_row(db, order)
    assert (row["status"], row["review_needed"], _reasons(row)[-1]) == ("void", True, "overdue_48h") and _locked(db)


def test_a_failure_after_an_unconfirmed_cancel_keeps_the_mark(db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _unconfirmed(toss, "repeated")
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    _answer(toss, "ABORTED")
    assert ws._process_due(db, sub_id, _now()) == "declined"
    row = _ledger_row(db, order)
    assert (row["status"], row["review_needed"]) == ("declined", True) and _locked(db)
    assert _table(db)[0]["status"] == "past_due" and charges == [] and toss.delete.calls == [KEY_1]


@pytest.mark.parametrize("ledger", ["attempted", "unknown", "declined", None])
def test_an_order_without_a_payment_is_charged_as_before(db, toss, charges, late, ledger):  # noqa: F811
    sub_id, order = late(ledger=ledger or "unknown")
    if ledger is None:
        _sql(db, "DELETE FROM payment_ledger")
    _answer(toss, "absent")
    assert ws._process_due(db, sub_id, _now()) == "approved"
    assert charges == [order] and _table(db)[0]["status"] == "active"


@pytest.mark.parametrize("broken", ["flag_cancel_signal", "record_unknown"])
def test_a_failed_mark_is_not_swallowed(db, platform, toss, charges, late, monkeypatch, broken):  # noqa: F811
    """표시와 미확정 기록은 함께 남거나 함께 안 남는다. 다음 실행이 다시 한다."""
    sub_id, order = late(ledger="attempted")
    _unconfirmed(toss, "repeated")
    before = _everything(db)
    with monkeypatch.context() as patch:
        patch.setattr(pl, broken, _boom)
        with pytest.raises(RuntimeError):
            ws._process_due(db, sub_id, _now())
        db.rollback()
        with pytest.raises(RuntimeError):
            ws.renew_due_subscriptions(db)
    assert _everything(db) == before and _lock_is_free(platform, sub_id) and charges == []
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    assert _reasons(_ledger_row(db, order)) == [*_reasons(before["payment_ledger"][0]), *UNCONFIRMED]
    _blocked_without_a_trace(db, toss, sub_id, charges, [])


# ---------------------------------------------------------------- 5. 하나라도 어긋나면 전부 되돌린다

def _boom(*_args, **_kwargs):
    raise RuntimeError(RAW)


@pytest.mark.parametrize("broken", [
    "cancel_raises", "cancel_changes_nothing", "approval_raises", "approval_changes_nothing", "mark_stays", "commit",
])
def test_a_failure_in_the_middle_undoes_everything(db, platform, toss, charges, late, monkeypatch, broken):  # noqa: F811
    sub_id, order = late(ledger="attempted")
    reasons = _reasons(_ledger_row(db, order))
    _canceled(toss)
    before = _everything(db)
    real_cancel, real_commit = pl.record_cancel, db.commit

    def keep_the_mark(session, asked, **values):
        real_cancel(session, asked, **values)
        session.execute(text("UPDATE payment_ledger SET review_needed = TRUE"))
        return True

    def commit():
        if db.execute(text("SELECT status FROM subscriptions")).scalar() == "past_due":
            raise RuntimeError(RAW)
        real_commit()

    with monkeypatch.context() as patch:
        if broken == "commit":
            patch.setattr(db, "commit", commit)
        else:
            name, fake = {
                "cancel_raises": ("record_cancel", _boom),
                "cancel_changes_nothing": ("record_cancel", lambda *a, **k: False),
                "approval_raises": ("record_grant_failed", _boom),
                "approval_changes_nothing": ("record_grant_failed", lambda *a, **k: None),
                "mark_stays": ("record_cancel", keep_the_mark),
            }[broken]
            patch.setattr(pl, name, fake)
        assert ws._process_due(db, sub_id, _now()) == "unknown"
    assert toss.delete.calls == [] and charges == [] and _lock_is_free(platform, sub_id)
    after = _everything(db)
    for name in ("subscriptions", "entitlements", "users"):
        assert after[name] == before[name]
    row = _ledger_row(db, order)
    assert (row["status"], row["approved_at"], row["cancel_total_krw"]) == ("unknown", None, 0)
    assert _reasons(row) == [*reasons, *UNCONFIRMED]
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, [*reasons, *UNCONFIRMED])


def test_a_subscription_that_changed_meanwhile_keeps_its_key(db, toss, late):  # noqa: F811
    """전과 같은 규칙: 원장은 적고, 구독을 이 실행이 끝내지 않았으면 키를 지우지 않는다."""
    sub_id, order = late()
    _canceled(toss)
    toss.hook = lambda _order: _set(db, sub_id, "next_billing_at = next_billing_at + interval '1 second'")
    assert ws._process_due(db, sub_id, _now()) == "declined"
    toss.hook = None
    sub, = _table(db)
    assert (sub["status"], sub["toss_billing_key"]) == ("active", KEY_1) and toss.delete.calls == []
    assert _ledger_row(db, order)["status"] == "canceled"


# ---------------------------------------------------------------- 6. 이미 손댄 행

def test_a_settled_order_is_closed_by_the_renewal(cli, db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _answer(toss, "PARTIAL_CANCELED")
    assert _apply(cli, SETTLE, order)["ledger"]["to"] == "approved"
    settled = _ledger_row(db, order)
    assert settled["review_needed"] is True and _reasons(settled)[-1] == "grant_failed_settled"
    _canceled(toss, 3000, 7000)
    toss.payment["approvedAt"] = NOW.isoformat()  # 다른 시각을 주어도 처음 적은 승인 시각이 남는다
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    row = _ledger_row(db, order)
    assert row["history"][:-1] == settled["history"] and _reasons(row)[-1] == "refund_applied"
    assert row["history"][-1]["cancel_krw"] == 10000
    assert row == {
        **settled, "status": "canceled", "cancel_total_krw": 10000, "review_needed": False,
        "history": row["history"], "retain_until": _five_years(db, NOW), "updated_at": row["updated_at"],
    }
    _ended(db, sub_id, before)
    done = _everything(db)
    body = _apply(cli, "refund-apply", order)
    assert (body["reason"], body["changed"], body["committed"]) == ("already_applied", 0, False)
    assert _everything(db) == done and charges == [] and not _locked(db)


def test_an_order_the_refund_command_closed_still_ends_the_subscription(cli, db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _answer(toss, "PARTIAL_CANCELED")
    _apply(cli, SETTLE, order)
    _canceled(toss, 3000, 7000)
    assert _apply(cli, "refund-apply", order)["ledger"]["to"] == "canceled"
    before = _everything(db)
    for _ in range(2):
        ws.renew_due_subscriptions(db)
        assert _table(db, "payment_ledger") == before["payment_ledger"]
        _ended(db, sub_id, before)
    assert toss.delete.calls == [KEY_1] and charges == []


def test_a_partly_canceled_order_gets_the_rest(cli, db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _answer(toss, "PARTIAL_CANCELED")
    _apply(cli, SETTLE, order)
    assert _apply(cli, "refund-apply", order)["ledger"]["to"] == "partial_canceled"
    old = _ledger_row(db, order)
    _canceled(toss, 3000, 7000)
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    row = _ledger_row(db, order)
    assert row["history"][:-1] == old["history"] and row["approved_at"] == old["approved_at"]
    assert {**row["history"][-1], "at": 0} == {
        "at": 0, "from": "partial_canceled", "to": "canceled", "reason": "refund_applied", "basis": "lookup",
        "actor": "system", "cancel_krw": 7000,
    }
    assert (row["status"], row["cancel_total_krw"], row["review_needed"]) == ("canceled", 10000, False)
    _ended(db, sub_id, before)
    assert not _locked(db) and charges == []


def test_a_declined_order_is_corrected(db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    pl.record_declined(db, order, at=NOW, basis="lookup", code="ABORTED")
    db.commit()
    reasons = _reasons(_ledger_row(db, order))
    _canceled(toss)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, reasons)
    assert charges == []


def test_a_void_order_is_still_stopped_first(db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    pl.record_void(db, order, at=NOW, reason="settled_absent", basis="lookup")
    db.commit()
    _canceled(toss)
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "blocked"
    assert _everything(db) == before and charges == [] and toss.delete.calls == []


# ---------------------------------------------------------------- 7. 나눠서 전액 취소

@pytest.mark.parametrize("unreadable", [None, "not-a-time", "missing", 20261215, True, {"at": 1}])
def test_several_cancels_use_the_latest_time(db, toss, late, unreadable):  # noqa: F811
    sub_id, order = late()
    _canceled(toss, 3000, 2000, 5000)
    latest = NOW + timedelta(days=3)
    times = [NOW + timedelta(days=1), latest, NOW + timedelta(days=2)]  # 마지막 항목이 가장 늦지 않다
    for item, at in zip(toss.payment["cancels"], times, strict=True):
        item["canceledAt"] = at.isoformat()
    if unreadable == "missing":
        del toss.payment["cancels"][0]["canceledAt"]
    elif unreadable:
        toss.payment["cancels"][0]["canceledAt"] = unreadable
    now = NOW + timedelta(days=4)
    assert ws._process_due(db, sub_id, now) == "declined"
    row = _ledger_row(db, order)
    assert (row["cancel_total_krw"], row["history"][-1]["cancel_krw"]) == (10000, 10000)
    assert _reasons(row).count("refund_applied") == 1
    assert row["retain_until"] == _five_years(db, now if unreadable else latest)


@pytest.mark.parametrize("value", [20261215, 20261215.0, True, False, None, {}, ["2026-12-15"], "", "not-a-time"])
def test_a_cancel_time_that_is_not_text_is_unreadable_in_both_paths(value):
    cancels = [_item(), _item(canceledAt=value)]
    assert billing_refund_orders._last_canceled_at(cancels) is None  # 환불 명령은 이때 지금 시각을 쓴다
    assert ws._last_canceled_at({"cancels": cancels}, END) == END


@pytest.mark.parametrize("value", [
    "2026-12-15T10:20:30+09:00", "2026-12-15T01:20:30Z", "2026-12-15T10:20:30.123+09:00", "2026-12-15T01:20:30",
])
def test_a_cancel_time_in_text_is_read_the_same_in_both_paths(value):
    cancels = [_item(canceledAt=value)]
    read = ws._last_canceled_at({"cancels": cancels}, END)
    assert read == billing_refund_orders._last_canceled_at(cancels) and read.replace(microsecond=0) == datetime(
        2026, 12, 15, 1, 20, 30, tzinfo=timezone.utc)


# ---------------------------------------------------------------- 8·9. 다른 주문, 이용권이 들어간 결제

def test_the_mark_of_another_order_stays(db, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    other = _order(sub_id)
    _seed(db, sub_id, other)
    _flag(db, other)
    marked = _ledger_row(db, other)
    _canceled(toss)
    assert _webhook(db, order) == (200, "cancel_signal")
    assert ws._process_due(db, sub_id, _now()) == "declined"
    assert _ledger_row(db, order)["review_needed"] is False
    assert _ledger_row(db, other) == marked and _locked(db) and charges == []


@pytest.mark.parametrize("status", ["approved", "partial_canceled", "canceled"])
@pytest.mark.parametrize("doubtful", [False, True])
def test_a_payment_already_in_use_is_left_alone(db, toss, charges, late, caplog, status, doubtful):  # noqa: F811
    sub_id, order = late()
    _sql(db, "DELETE FROM payment_ledger")
    _seed(db, sub_id, order, status=status)
    _sql(db, "INSERT INTO entitlements (user_id, product, source_sub, expires_at) VALUES (101, 'macro', :s, :e)",
         s=sub_id, e=END)
    _doubt(toss, {"balanceAmount": 1} if doubtful else {})
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "blocked"
    assert _everything(db) == before and charges == [] and toss.delete.calls == []
    assert f"BILLING_REVIEW canceled_after_grant sub_id={sub_id} order={order_label(order)}" in caplog.text


def test_a_past_refund_with_kept_access_is_not_looked_at(cli, db, toss, charges, monkeypatch):  # noqa: F811
    sub_id, order = _member(db)
    toss.refund(10000)
    assert _apply(cli, "refund-apply", order, "--keep-access")["access"] == "keep"
    refunded, asked = _ledger_row(db, order), []

    def lookup(wanted):
        asked.append(wanted)
        raise TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}')

    monkeypatch.setattr(ws, "get_payment_by_order", lookup)
    assert ws.renew_due_subscriptions(db, now=END + HOUR) == 1
    current = ws.order_id_for(sub_id, END, START)
    assert asked == charges == [current] and current != order
    assert _ledger_row(db, order) == refunded and _table(db)[0]["status"] == "active"
    assert _ledger_row(db, current)["status"] == "approved"


# ---------------------------------------------------------------- 10·11. 전과 같은 것

@pytest.mark.parametrize("status", ["ABORTED", "EXPIRED"])
@pytest.mark.parametrize(("code", "known"), [
    ("REJECT_CARD_PAYMENT", True), ("INVALID_STOPPED_CARD", True), ("SOMETHING_NEW", False), (PAYMENT_KEY, False),
    (RAW * 20, False), ({"secret": RAW}, False), ([RAW], False), (7, False), ("", False), (None, False),
])
def test_a_real_failure_records_only_known_codes(db, toss, charges, late, status, code, known):  # noqa: F811
    sub_id, order = late()
    _answer(toss, status)
    toss.payment["failure"] = {"code": code, "message": RAW}
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    row = _ledger_row(db, order)
    wanted = code if known else status
    assert (row["status"], row["failed_code"], row["history"][-1]["reason"]) == ("declined", wanted, wanted)
    assert (row["approved_at"], row["toss_payment_key"], row["cancel_total_krw"]) == (None, None, 0)
    _ended(db, sub_id, before)
    assert toss.delete.calls == [KEY_1] and charges == []


@pytest.mark.parametrize(("payment", "code"), [
    (None, "declined"), ({}, "declined"), ({"status": RAW}, "declined"), ({"status": ["ABORTED"]}, "declined"),
    ({"status": "ABORTED", "failure": RAW}, "ABORTED"), ({"failure": {"code": "KYC_BLOCKED"}}, "KYC_BLOCKED"),
])
def test_the_failure_code_never_comes_from_outside(payment, code):
    assert ws._failure_code(payment) == code


def test_a_failed_charge_response(db, toss, monkeypatch):  # noqa: F811
    due, calls = NOW - HOUR, []
    sub_id = _add(db, due=due, end=due)
    _answer(toss, "ABORTED")
    toss.payment["failure"]["code"] = PAYMENT_KEY
    _charge_answers(monkeypatch, toss, calls)
    assert ws._process_due(db, sub_id, _now()) == "declined"
    row = _ledger_row(db, calls[0])
    assert (row["status"], row["failed_code"]) == ("declined", "ABORTED") and toss.delete.calls == [KEY_1]


@pytest.mark.parametrize(("status", "code", "outcome"), [
    (400, "REJECT_CARD_PAYMENT", "declined"), (403, "INVALID_STOPPED_CARD", "declined"),
    (500, "REJECT_CARD_PAYMENT", "unknown"), (400, "SOMETHING_NEW", "unknown"),
])
def test_a_rejected_charge_is_judged_as_before(db, toss, monkeypatch, status, code, outcome):  # noqa: F811
    due = NOW - HOUR
    sub_id = _add(db, due=due, end=due)

    def charge(*_args, **_kwargs):
        raise TossApiError(status, f'{{"code":"{code}"}}')

    monkeypatch.setattr(ws, "charge_billing", charge)
    assert ws._process_due(db, sub_id, _now()) == outcome
    row = _ledger_row(db, ws.order_id_for(sub_id, due, START))
    assert (row["status"], row["history"][-1]["reason"]) == (outcome, code)
    assert row["failed_code"] == (code if outcome == "declined" else None)
    assert len(toss.delete.calls) == (outcome == "declined")


def test_a_partial_cancel_is_still_unknown(db, toss, charges, late):  # noqa: F811
    sub_id, _order_id = late()
    _answer(toss, "PARTIAL_CANCELED")
    before = _everything(db)
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    after = _everything(db)
    row, old = after.pop("payment_ledger")[0], before.pop("payment_ledger")[0]
    assert after == before and charges == [] and toss.delete.calls == []
    assert row == {**old, "last_checked_at": row["last_checked_at"], "updated_at": row["updated_at"]}


# ---------------------------------------------------------------- 12. 첫 결제

@pytest.mark.parametrize("where", ["lookup", "charge"])
def test_a_signup_whose_payment_is_canceled(db, monkeypatch, where):  # noqa: F811
    def answer(order_id):
        return {
            "orderId": order_id, "status": "CANCELED", "totalAmount": 10000, "balanceAmount": 0,
            "paymentKey": PAYMENT_KEY, "approvedAt": SIGNUP_AT.isoformat(), "cancels": [_item()],
        }

    user_id = _signup_member(db)
    if where == "lookup":
        fake = Toss(monkeypatch, lookup=answer)
    else:
        fake = Toss(monkeypatch, charge=lambda _key, **params: answer(params["order_id"]))
    _, external_id = _pending(db, user_id)
    assert _activate(db, user_id, external_id)["outcome"] == "declined"
    (sub,) = _subs(db)
    assert (sub["status"], sub["toss_billing_key"]) == ("past_due", None)
    assert fake.calls == ["issue", "lookup", *(["charge"] if where == "charge" else []), "delete"]
    row, = _table(db, "payment_ledger")
    assert (row["status"], row["kind"], row["cancel_total_krw"]) == ("canceled", "first", 10000)
    assert row["approved_at"] == SIGNUP_AT and row["review_needed"] is False and _table(db, "entitlements") == []
    _pending(db, user_id)  # 잠금이 없어 다시 신청할 수 있다


# ---------------------------------------------------------------- 13. 24시간 넘은 불명 로그

def test_the_stale_log_hides_the_order_number(db, toss, late, caplog):  # noqa: F811
    sub_id, order = late(due=NOW - 25 * HOUR)
    toss.payment = TossApiError(500, "{}")
    assert ws._process_due(db, sub_id, _now()) == "unknown"
    assert f"billing result unknown for over 24h sub_id={sub_id} order_id={order_label(order)}" in caplog.text
    assert order not in caplog.text


# ---------------------------------------------------------------- 14. 잠금과 순서

def test_the_key_is_deleted_after_the_commit_and_under_the_lock(db, platform, toss, late):  # noqa: F811
    sub_id, _order_id = late()
    _canceled(toss)
    seen = []

    def during(_key):
        with Session(platform["engine"]) as other:
            seen.append((
                other.execute(text("SELECT status FROM subscriptions")).scalar(),
                other.execute(text("SELECT status FROM payment_ledger")).scalar(), _lock_is_free(platform, sub_id),
            ))

    toss.delete.hook = during
    assert ws._process_due(db, sub_id, _now()) == "declined"
    assert seen == [("past_due", "canceled", False)] and _lock_is_free(platform, sub_id)


def test_a_failed_key_deletion_is_finished_by_hand(cli, db, toss, late, monkeypatch):  # noqa: F811
    sub_id, order = late()
    _canceled(toss)
    with monkeypatch.context() as patch:
        patch.setattr(ws, "delete_billing_key", _boom)
        assert ws._process_due(db, sub_id, _now()) == "declined"
    sub, = _table(db)
    assert (sub["status"], sub["toss_billing_key"]) == ("past_due", KEY_1)
    assert _ledger_row(db, order)["status"] == "canceled"
    phrase = cli("drop-key", "--sub", sub_id)[1]["confirm"]
    assert cli("drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)[1]["committed"] is True
    assert _table(db)[0]["toss_billing_key"] is None


def test_the_tables_are_locked_in_the_same_order_as_a_failure(db, platform, toss, late):  # noqa: F811
    """실패로 닫을 때처럼 구독 잠금 → 구독 행 → 원장 행. 회원 행은 잡지 않는다."""
    written = {}
    for name in ("ABORTED", "CANCELED"):
        _sql(db, "TRUNCATE payment_ledger, entitlements, subscriptions, users RESTART IDENTITY CASCADE")
        sub_id, _order_id = late()
        _answer(toss, name)
        statements = written[name] = []

        def listen(_conn, _cursor, statement, _params, _context, _many, into=statements):
            words = statement.split()
            if words[0] == "UPDATE" and (not into or into[-1] != words[1]):
                into.append(words[1])
            elif "advisory" in statement or "FOR UPDATE" in statement:
                into.append("advisory" if "advisory" in statement else "row lock")

        event.listen(platform["engine"], "before_cursor_execute", listen)
        try:
            assert ws._process_due(db, sub_id, _now()) == "declined"
        finally:
            event.remove(platform["engine"], "before_cursor_execute", listen)
    assert written["CANCELED"] == written["ABORTED"]
    assert written["CANCELED"] == ["advisory", "subscriptions", "payment_ledger", "subscriptions", "advisory"]


def test_a_webhook_during_the_renewal_waits_for_a_resend(db, platform, toss, charges, late):  # noqa: F811
    sub_id, order = late()
    _canceled(toss)
    seen = []

    def during(_order):
        toss.hook = None
        with Session(platform["engine"]) as other:
            seen.append(_webhook(other, order))

    reasons = _reasons(_ledger_row(db, order))
    toss.hook = during
    assert ws._process_due(db, sub_id, _now()) == "declined"
    assert seen == [(503, "busy")]
    _closed(db, order, reasons)
    assert _webhook(db, order) == (200, "already_recorded") and not _locked(db) and charges == []


def test_a_renewal_during_the_webhook_is_skipped(db, platform, toss, charges, late, monkeypatch):  # noqa: F811
    sub_id, order = late()
    _canceled(toss)
    seen, real = [], pl.flag_cancel_signal

    def flag(*args, **kwargs):
        with Session(platform["engine"]) as other:
            seen.append(ws._process_due(other, sub_id, _now()))
        return real(*args, **kwargs)

    monkeypatch.setattr(pl, "flag_cancel_signal", flag)
    assert _webhook(db, order) == (200, "cancel_signal")
    assert seen == ["skipped"]
    reasons = _reasons(_ledger_row(db, order))
    assert ws._process_due(db, sub_id, _now()) == "declined"
    _closed(db, order, reasons)
    assert not _locked(db) and charges == []


@pytest.mark.parametrize("turn", range(4))
def test_webhook_and_renewal_at_the_same_time(db, platform, toss, charges, late, turn):  # noqa: F811
    """두 연결이 동시에 출발한다. 밀린 쪽이 다시 오면 어느 순서든 끝 상태가 같다."""
    sub_id, order = late()
    _canceled(toss)
    before, gate, failures = _everything(db), threading.Barrier(2), []

    def run(action, finished):
        try:
            with Session(platform["engine"]) as other:
                gate.wait(10)
                for _ in range(200):
                    if finished(action(other)):
                        return
            raise AssertionError("never finished")
        except BaseException as exc:  # noqa: BLE001 - 아래에서 본다
            failures.append(exc)

    workers = [
        threading.Thread(target=run, args=(lambda s: _webhook(s, order), lambda got: got[0] == 200)),
        threading.Thread(target=run, args=(lambda s: ws._process_due(s, sub_id, _now()), lambda got: got == "declined")),
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert failures == [] and not any(worker.is_alive() for worker in workers)
    row = _ledger_row(db, order)
    assert (row["status"], row["cancel_total_krw"], row["review_needed"]) == ("canceled", 10000, False)
    assert [_reasons(row).count(name) for name in ("grant_failed_canceled", "refund_applied")] == [1, 1]
    _ended(db, sub_id, before)
    assert _webhook(db, order) == (200, "already_recorded")
    assert not _locked(db) and charges == [] and toss.delete.calls == [KEY_1]
