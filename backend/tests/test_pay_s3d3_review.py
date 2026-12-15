"""PAY-S3D3: 결제 취소 웹훅은 확인 표시만 · 이미 적힌 취소의 재수신 · 확인 표시 끄기(review-off) · 청구 경고.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 건너뛴다). 틀은 PAY-S3D2 시험의 것이다.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import test_pay_s3d2_refund as s3d2
from app.config import settings
from app.platform import billing_refund as admin
from app.platform import billing_report, toss_webhook
from app.platform import payment_ledger as pl
from app.platform import web_subscription as ws
from app.platform.toss_client import TossApiError
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_pay_s3d1_admin import KEY, _lock_is_free, _set, _table
from test_pay_s3d2_refund import (
    END, NOW, RAW, _apply, _everything, _item, _ledger_row, _member, _only_ledger_changed, _order, _preview,
    _reasons, _refused, _seed, _sql, _webhook,
)
from test_pay_s3d2_refund import cli, toss  # noqa: F401 - fixtures
from test_payment_ledger import _approved

WHY = ("--why", "no-refund")
HOUR = timedelta(hours=1)


@pytest.fixture(autouse=True)
def _frame(monkeypatch):
    """S3D2의 cli가 새 명령의 문구와 출력 칸도 보게 한다."""
    monkeypatch.setattr(s3d2, "PHRASE", re.compile(
        r"TEST (REFUND-HOLD|REFUND-APPLY|REVIEW-OFF) sub=[0-9]+ n=[01] fp=[0-9a-f]{12}"))
    monkeypatch.setattr(s3d2, "KEYS", s3d2.KEYS | {"why"})


@pytest.fixture
def charges(toss, monkeypatch):  # noqa: F811
    """승인 호출을 세고 승인으로 답한다."""
    calls = []

    def charge(key, **params):
        calls.append(params["order_id"])
        return _approved(key, **params)

    monkeypatch.setattr(ws, "charge_billing", charge)
    return calls


def _done(toss, **change):  # noqa: F811
    toss.payment = {"status": "DONE", "totalAmount": 10000, "balanceAmount": 10000, "cancels": None, **change}


def _flag(db, order):  # noqa: F811
    _sql(db, "UPDATE payment_ledger SET review_needed = TRUE WHERE order_id = :o", o=order)


def _recorded(db, order, status, total):  # noqa: F811
    _sql(db, "UPDATE payment_ledger SET status = :s, cancel_total_krw = :t WHERE order_id = :o",
         s=status, t=total, o=order)


def _locked(db, user_id=101):  # noqa: F811
    locked = pl.has_open_review(db, user_id)
    db.rollback()
    return locked


def _now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- 웹훅: 표시만

@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("amounts", [(3000,), (10000,)])
def test_a_cancel_webhook_marks_the_ledger_and_leaves_the_subscription(cli, db, toss, amounts, cancel):  # noqa: F811
    _sub_id, order = _member(db, cancel=cancel)
    toss.refund(*amounts)
    before = _everything(db)
    for _time in (1, 2):
        assert _webhook(db, order) == (200, "cancel_signal")
    after = _everything(db)
    _only_ledger_changed(before, after)  # 구독 행은 updated_at까지 그대로다
    row, old = after["payment_ledger"][0], before["payment_ledger"][0]
    assert row == {**old, "review_needed": True, "history": row["history"], "updated_at": row["updated_at"]}
    assert row["history"][:-1] == old["history"] and row["history"][-1]["reason"] == "cancel_signal"


def test_while_marked_nothing_is_charged_until_it_expires(cli, db, toss):  # noqa: F811
    sub_id, order = _member(db)
    toss.refund(3000)
    assert _webhook(db, order) == (200, "cancel_signal")
    # 승인 호출이 나가면 대역이 시험을 실패시킨다
    assert ws._process_due(db, sub_id, END + HOUR) == "blocked"
    _set(db, sub_id, "cancel_at_period_end = TRUE")
    with pytest.raises(ValueError, match="review_pending"):
        ws.set_cancel_at_period_end(db, 101, False)
    _set(db, sub_id, "cancel_at_period_end = FALSE")
    assert ws._process_due(db, sub_id, END + 49 * HOUR) == "expired"
    assert len(_table(db, "payment_ledger")) == 1


@pytest.mark.parametrize(("amounts", "flags"), [
    ((3000,), ()), ((10000,), ("--keep-access",)), ((10000,), ("--revoke",)),
])
def test_the_same_webhook_after_the_refund_changes_nothing(cli, db, toss, caplog, amounts, flags):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(*amounts)
    _apply(cli, "refund-apply", order, *flags)
    before = _everything(db)
    caplog.clear()
    for _time in (1, 2):
        assert _webhook(db, order) == (200, "already_recorded")
    assert _everything(db) == before and not _locked(db)
    assert "BILLING_REVIEW" not in caplog.text


def test_the_same_webhook_leaves_an_operator_mark_on(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    _apply(cli, "refund-hold", order)
    toss.refund(3000)
    assert _webhook(db, order) == (200, "cancel_signal")
    assert _apply(cli, "refund-apply", order)["review_needed"] is False
    assert _apply(cli, "refund-hold", order)["review_needed"] is True
    before = _everything(db)
    assert _webhook(db, order) == (200, "already_recorded")
    assert _everything(db) == before and before["payment_ledger"][0]["review_needed"] is True


def test_every_new_refund_marks_again(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    for amounts, flags in (((3000,), ()), ((3000, 2000), ()), ((3000, 2000, 5000), ("--keep-access",))):
        toss.refund(*amounts)
        assert _webhook(db, order) == (200, "cancel_signal")
        assert _locked(db)
        assert _apply(cli, "refund-apply", order, *flags)["review_needed"] is False
        assert _webhook(db, order) == (200, "already_recorded")
        assert not _locked(db)


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize(("status", "recorded", "amounts", "change"), [
    ("approved", 0, (3000,), {}),
    ("partial_canceled", 3000, (5000,), {}),  # 토스 합이 큼
    ("partial_canceled", 5000, (3000,), {}),  # 작음
    ("canceled", 10000, (3000,), {}),
    ("canceled", 3000, (3000,), {}),  # 합은 같고 상태가 다르다
    ("partial_canceled", 10000, (10000,), {}),
    ("partial_canceled", 3000, (3000,), {"balanceAmount": 6999}),  # 아래는 취소 합을 못 구한다
    ("partial_canceled", 3000, (3000,), {"cancels": [_item(cancelAmount=3000, cancelStatus="IN_PROGRESS")]}),
    ("partial_canceled", 0, (3000,), {"cancels": []}),
    ("partial_canceled", 0, (3000,), {"cancels": None}),
    ("partial_canceled", 3000, (3000,), {"cancels": [_item(cancelAmount="3000")]}),
    ("partial_canceled", 3000, (3000,), {"cancels": [_item(cancelAmount=3000.0)]}),
    ("void", 0, (10000,), {}),
    ("attempted", 0, (10000,), {}),
])
def test_anything_but_an_exact_match_is_marked(cli, db, toss, status, recorded, amounts, change, marked):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status)
    _recorded(db, order, status, recorded)
    if marked:
        _flag(db, order)
    toss.refund(*amounts)
    toss.payment.update(change)
    before = _everything(db)
    assert _webhook(db, order) == (200, "cancel_signal")
    after = _everything(db)
    _only_ledger_changed(before, after)
    row = after["payment_ledger"][0]
    assert (row["status"], row["cancel_total_krw"], row["review_needed"]) == (status, recorded, True)
    assert _reasons(row)[-1] == "cancel_signal"


def test_a_grant_that_never_landed_stays_marked(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db, current=False, period_end=None)
    _flag(db, order)
    entry = json.dumps([{"reason": "grant_failed_schedule", "to": "approved"}])
    _sql(db, "UPDATE payment_ledger SET history = history || CAST(:h AS jsonb)", h=entry)
    old = _ledger_row(db, order)
    toss.refund(10000)
    assert _webhook(db, order) == (200, "cancel_signal")
    row = _ledger_row(db, order)
    assert row["review_needed"] is True and row["history"][:-1] == old["history"]
    assert _reasons(row)[-2:] == ["grant_failed_schedule", "cancel_signal"]


@pytest.mark.parametrize(("payment", "answer"), [
    (httpx.ReadTimeout(RAW), (503, "lookup_unavailable")),
    (TossApiError(500, '{"code":"X"}'), (503, "lookup_unavailable")),
    (TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}'), (200, "no_payment")),
    ({"orderId": "ch2-9-9-20261201", "status": "CANCELED"}, (503, "lookup_unavailable")),
    ({"status": "SOMETHING", "totalAmount": 10000}, (503, "lookup_unconfirmed")),
    ({"status": "CANCELED", "totalAmount": 9000}, (503, "lookup_unconfirmed")),
    ({"status": "DONE", "totalAmount": 10000}, (200, "no_change")),
])
def test_unconfirmed_webhooks_answer_as_before(cli, db, toss, payment, answer):  # noqa: F811
    _sub_id, order = _member(db)
    toss.payment = payment
    before = _everything(db)
    assert _webhook(db, order) == answer
    assert _everything(db) == before


@pytest.mark.parametrize("applied", [False, True])
def test_the_webhook_is_busy_while_the_subscription_lock_is_held(cli, db, platform, toss, applied):  # noqa: F811
    sub_id, order = _member(db)
    toss.refund(3000)
    if applied:
        _apply(cli, "refund-apply", order)
    before = _everything(db)
    lock = ws._acquire_billing_lock(platform["engine"], sub_id)
    try:
        assert _webhook(db, order) == (503, "busy")
    finally:
        ws._release_billing_lock(lock, sub_id)
    assert _everything(db) == before
    assert _webhook(db, order)[0] == 200 and _lock_is_free(platform, sub_id)


def test_a_refund_applied_while_the_webhook_waits_is_seen(cli, db, platform, toss):  # noqa: F811
    """웹훅이 회원 행을 기다리는 사이 반영이 커밋된다. 기다린 뒤에 읽으므로 이미 적힌 것으로 본다."""
    _sub_id, order = _member(db)
    toss.refund(3000)
    answer, pid = [], []
    with Session(platform["engine"]) as holder, Session(platform["engine"]) as waiting:
        holder.execute(text("SELECT 1 FROM users WHERE id = 101 FOR UPDATE"))
        real = waiting.execute

        def execute(statement, *args, **kwargs):
            if "FROM users" in str(statement):
                pid.append(real(text("SELECT pg_backend_pid()")).scalar())
            return real(statement, *args, **kwargs)

        waiting.execute = execute
        thread = threading.Thread(target=lambda: answer.append(_webhook(waiting, order)), daemon=True)
        thread.start()
        _until_waiting(platform, lambda: pid and pid[0])
        holder.execute(text("UPDATE payment_ledger SET status = 'partial_canceled', cancel_total_krw = 3000"))
        holder.commit()
        thread.join(10)
    assert answer == [(200, "already_recorded")] and not _locked(db)


def test_a_deleted_billing_key_still_ends_the_subscription(cli, db):  # noqa: F811
    _member(db)
    before = _everything(db)
    signal = {"eventType": "BILLING_DELETED", "data": {"billingKey": f"{KEY}-1"}}
    assert toss_webhook.process_event(db, signal, now=_now()) == (200, "billing_key_deleted")
    after = _everything(db)
    sub, old = after["subscriptions"][0], before["subscriptions"][0]
    assert sub == {**old, "toss_billing_key": None, "cancel_at_period_end": True, "updated_at": sub["updated_at"]}
    assert {**after, "subscriptions": 0} == {**before, "subscriptions": 0}


def test_only_the_key_deletion_writes_subscriptions():
    source = Path(toss_webhook.__file__).read_text(encoding="utf-8")
    assert source.count("UPDATE subscriptions") == 1
    assert "UPDATE subscriptions" in source[source.index("def _billing_deleted("):]


# ---------------------------------------------------------------- review-off: 끌 수 있는 것

def test_review_off_turns_off_only_the_mark(cli, db, toss, charges):  # noqa: F811
    sub_id, order = _member(db, cancel=True)
    _apply(cli, "refund-hold", order)
    _done(toss)
    before = _everything(db)
    body = _preview(cli, "review-off", order, *WHY)
    assert body["will_change"] == 1 and body["confirm"].startswith(f"TEST REVIEW-OFF sub={sub_id} n=1 fp=")
    assert _everything(db) == before
    body = _apply(cli, "review-off", order, *WHY)
    assert body == {
        "ok": True, "command": "review-off", "committed": True, "order": f"ch2-{sub_id}-...-20261201", "sub": sub_id,
        "ledger": {"status": "approved", "cancel_total_krw": 0}, "toss_status": "approved", "review_needed": False,
        "why": "no-refund", "subscription": {"status": "active", "cancel_at_period_end": True}, "changed": 1,
        "billing": {"next_billing_at": admin._iso(END), "has_key": True, "other_locks": False},
    }
    after = _everything(db)
    _only_ledger_changed(before, after)
    row, old = after["payment_ledger"][0], before["payment_ledger"][0]
    assert row == {**old, "review_needed": False, "history": row["history"], "updated_at": row["updated_at"]}
    assert row["history"][:-1] == old["history"]
    assert row["history"][-1] == {
        "at": row["history"][-1]["at"], "from": "approved", "to": "approved", "reason": "review_off",
        "why": "no-refund", "basis": "lookup", "actor": "script"}
    asked = toss.lookups
    again = _apply(cli, "review-off", order, *WHY)
    assert (again["reason"], again["committed"], again["changed"]) == ("not_flagged", False, 0)
    assert again["toss_status"] is None and toss.lookups == asked
    assert _everything(db) == after
    assert ws.set_cancel_at_period_end(db, 101, False) is True
    assert ws._process_due(db, sub_id, END + HOUR) == "approved"
    assert len(charges) == 1


@pytest.mark.parametrize(("amounts", "flags", "status"), [
    ((3000,), (), "partial_canceled"), ((10000,), ("--keep-access",), "canceled"),
])
def test_review_off_after_an_applied_refund(cli, db, toss, amounts, flags, status):  # noqa: F811
    _sub_id, order = _member(db)
    toss.refund(*amounts)
    _apply(cli, "refund-apply", order, *flags)
    if status == "canceled":
        _flag(db, order)  # 전액 취소에는 대기를 걸 수 없다
    else:
        _apply(cli, "refund-hold", order)
    before = _everything(db)
    body = _apply(cli, "review-off", order, "--why", "late-signal")
    assert (body["toss_status"], body["changed"], body["why"]) == (status, 1, "late-signal")
    _only_ledger_changed(before, _everything(db))
    assert _ledger_row(db, order)["history"][-1]["why"] == "late-signal" and not _locked(db)


def test_review_off_works_for_a_full_refund_without_a_period(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db, ledger_status="canceled", period_end=None)
    _recorded(db, order, "canceled", 10000)
    _flag(db, order)
    toss.refund(10000)
    assert _apply(cli, "review-off", order, *WHY)["changed"] == 1


def test_review_off_ignores_the_billing_pause(cli, db, toss, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    _sub_id, order = _member(db)
    _flag(db, order)
    _done(toss)
    assert _apply(cli, "review-off", order, *WHY)["changed"] == 1


def test_review_off_without_a_subscription_row(cli, db, toss):  # noqa: F811
    _seed(db, 77, _order(77), user_id=999)
    _flag(db, _order(77))
    _done(toss)
    body = _apply(cli, "review-off", _order(77), *WHY)
    assert (body["changed"], body["billing"], body["subscription"]["status"]) == (1, None, "missing")


# ---------------------------------------------------------------- review-off: 거절

@pytest.mark.parametrize(("status", "recorded", "amounts", "change", "reason"), [
    ("approved", 0, (3000,), {}, "refund_not_applied"),
    ("approved", 0, (10000,), {}, "refund_not_applied"),
    ("partial_canceled", 3000, (5000,), {}, "refund_not_applied"),
    ("partial_canceled", 3000, (10000,), {}, "refund_not_applied"),
    ("partial_canceled", 5000, (3000,), {}, "lookup_unknown"),
    ("canceled", 10000, (3000,), {}, "lookup_unknown"),
    ("partial_canceled", 3000, None, {}, "lookup_unknown"),  # 토스는 취소 전이라고 답한다
    ("canceled", 10000, None, {}, "lookup_unknown"),
    ("canceled", 3000, (3000,), {}, "lookup_unknown"),  # 합은 같고 상태가 다르다
    ("partial_canceled", 10000, (10000,), {}, "lookup_unknown"),
    ("approved", 0, None, {"totalAmount": 9000, "balanceAmount": 9000}, "lookup_unknown"),
    ("approved", 0, None, {"orderId": "ch2-1-999999-20261201"}, "lookup_unknown"),
    ("approved", 0, None, {"orderId": ""}, "lookup_unknown"),
    ("approved", 0, None, {"balanceAmount": 9000}, "lookup_unknown"),
    ("approved", 0, None, {"balanceAmount": 7000, "cancels": [_item(cancelAmount=3000)]}, "lookup_unknown"),
    ("approved", 0, None, {"status": "ABORTED"}, "lookup_unknown"),
    ("approved", 0, None, {"status": "IN_PROGRESS"}, "lookup_unknown"),
    ("partial_canceled", 3000, (3000,), {"balanceAmount": 6999}, "lookup_unknown"),
    ("partial_canceled", 3000, (3000,), {"cancels": [_item(cancelAmount=3000, cancelStatus="IN_PROGRESS")]},
     "lookup_unknown"),
    ("partial_canceled", 3000, (3000,), {"cancels": None}, "lookup_unknown"),
    ("canceled", 10000, (10000,), {"totalAmount": 9000, "cancels": [_item(cancelAmount=9000)]}, "lookup_unknown"),
    ("partial_canceled", 3000, (3000,), {"totalAmount": 9000, "balanceAmount": 6000}, "lookup_unknown"),  # 총액만 다르다
])
def test_review_off_refuses_when_toss_and_ledger_differ(
    cli, db, toss, status, recorded, amounts, change, reason,  # noqa: F811
):
    _sub_id, order = _member(db, ledger_status=status)
    _recorded(db, order, status, recorded)
    _flag(db, order)
    if amounts is None:
        _done(toss)
    else:
        toss.refund(*amounts)
    toss.payment.update(change)
    _refused(cli, db, reason, "review-off", "--order", order, *WHY)
    _refused(cli, db, reason, "review-off", "--order", order, *WHY, "--apply", "--confirm", "TEST x")


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout(RAW), TossApiError(500, json.dumps({"code": "X", "message": RAW})), ValueError(RAW), None, [],
    TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}'),
])
def test_review_off_needs_an_answer_from_toss(cli, db, toss, failure):  # noqa: F811
    _sub_id, order = _member(db)
    _flag(db, order)
    _done(toss)
    phrase = _preview(cli, "review-off", order, *WHY)["confirm"]
    toss.payment = failure
    argv = ("review-off", "--order", order, *WHY)
    _refused(cli, db, "lookup_unknown", *argv)
    _refused(cli, db, "lookup_unknown", *argv, "--apply", "--confirm", phrase)


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize(("status", "end"), [
    *((status, end) for status in ("attempted", "unknown", "void", "declined") for end in (None, END)),
    ("approved", None), ("partial_canceled", None),
])
def test_review_off_refuses_other_rows_without_asking_toss(cli, db, toss, status, end, marked):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status, period_end=end)
    if marked:
        _flag(db, order)
    _done(toss)
    _refused(cli, db, "not_reviewable", "review-off", "--order", order, *WHY)
    _refused(cli, db, "not_reviewable", "review-off", "--order", order, *WHY, "--apply", "--confirm", "TEST x")
    _refused(cli, db, "not_reviewable", "review-off", "--order", "ch2-9-1-20261201", *WHY)
    assert toss.lookups == 0


# ---------------------------------------------------------------- 회원 단위 잠금·끝난 구독

def test_one_of_two_marks_still_locks_the_member(cli, db, toss, charges):  # noqa: F811
    sub_id, order = _member(db)
    second = _order(sub_id, 2)
    _seed(db, sub_id, second)
    _done(toss)
    for each in (order, second):
        _apply(cli, "refund-hold", each)
    body = _apply(cli, "review-off", order, *WHY)
    assert body["billing"]["other_locks"] is True and _locked(db)
    assert ws._process_due(db, sub_id, END + HOUR) == "blocked"
    with pytest.raises(ValueError, match="review_pending"):
        ws.set_cancel_at_period_end(db, 101, False)
    body = _apply(cli, "review-off", second, *WHY)
    assert body["billing"]["other_locks"] is False and not _locked(db)
    assert charges == []
    assert ws._process_due(db, sub_id, END + HOUR) == "approved"


def test_another_members_mark_is_not_an_other_lock(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    _other, theirs = _member(db, 2)
    _flag(db, order)
    _flag(db, theirs)
    _done(toss)
    assert _apply(cli, "review-off", order, *WHY)["billing"]["other_locks"] is False
    assert _locked(db, 102)


def test_an_expired_subscription_never_comes_back(cli, db, toss, charges):  # noqa: F811
    due = NOW - 49 * HOUR
    sub_id, order = _member(db, due=due, end=due)
    _apply(cli, "refund-hold", order)
    _done(toss)
    assert ws._process_due(db, sub_id, _now()) == "expired"
    before = _everything(db)
    assert _apply(cli, "review-off", order, *WHY)["subscription"]["status"] == "expired"
    _only_ledger_changed(before, _everything(db))
    assert ws.renew_due_subscriptions(db) == 0 and ws._process_due(db, sub_id, _now()) == "skipped"
    assert charges == [] and len(_table(db, "payment_ledger")) == 1
    assert _table(db) == before["subscriptions"]


def test_a_past_order_leaves_the_running_subscription_alone(cli, db, toss):  # noqa: F811
    sub_id, _current = _member(db)
    past = _order(sub_id, 2)
    _seed(db, sub_id, past, period_end=NOW - 24 * HOUR)
    _apply(cli, "refund-hold", past)
    _done(toss)
    before = _everything(db)
    assert _apply(cli, "review-off", past, *WHY)["changed"] == 1
    after = _everything(db)
    _only_ledger_changed(before, after)
    assert after["payment_ledger"][0] == before["payment_ledger"][0]


# ---------------------------------------------------------------- 재확인·잠금·실패

@pytest.mark.parametrize("change", [
    "ledger", "period", "hold", "subscription", "next_billing", "cancel", "ended", "toss_partial", "toss_full", "why",
])
def test_a_change_after_the_preview_is_refused(cli, db, toss, change):  # noqa: F811
    sub_id, order = _member(db)
    _flag(db, order)
    _done(toss)
    why = "no-refund"
    phrase = _preview(cli, "review-off", order, "--why", why)["confirm"]
    if change in ("ledger", "period"):
        column = "updated_at" if change == "ledger" else "period_end"
        _sql(db, f"UPDATE payment_ledger SET {column} = {column} + interval '1 microsecond'")
    elif change == "hold":
        _apply(cli, "refund-hold", order)
    elif change.startswith("toss"):
        toss.refund(3000 if change == "toss_partial" else 10000)
    elif change == "why":
        why = "late-signal"
    else:
        _set(db, sub_id, {
            "subscription": "updated_at = updated_at + interval '1 microsecond'",
            "next_billing": "next_billing_at = next_billing_at + interval '1 microsecond'",
            "cancel": "cancel_at_period_end = TRUE", "ended": "status = 'expired'",
        }[change])
    _refused(cli, db, "state_changed", "review-off", "--order", order, "--why", why, "--apply", "--confirm", phrase)


def _argv(cli, order):  # noqa: F811
    phrase = _preview(cli, "review-off", order, *WHY)["confirm"]
    return ("review-off", "--order", order, *WHY, "--apply", "--confirm", phrase)


def test_a_used_phrase_is_refused(cli, db, toss):  # noqa: F811
    _sub_id, order = _member(db)
    _flag(db, order)
    _done(toss)
    argv = _argv(cli, order)
    assert cli(*argv)[1]["changed"] == 1
    _refused(cli, db, "state_changed", *argv)


def test_review_off_is_busy_while_another_connection_holds_a_lock(cli, db, platform, toss, monkeypatch):  # noqa: F811
    sub_id, order = _member(db)
    _flag(db, order)
    _done(toss)
    argv = _argv(cli, order)
    looked = toss.lookups
    lock = ws._acquire_billing_lock(platform["engine"], sub_id)
    try:
        _refused(cli, db, "busy", *argv)
    finally:
        ws._release_billing_lock(lock, sub_id)
    assert toss.lookups == looked  # 구독 잠금을 잡은 뒤에만 토스에 묻는다
    monkeypatch.setattr(admin, "_LOCK_TIMEOUT", "200ms")
    for row in ("users WHERE id = 101", f"subscriptions WHERE id = {sub_id}"):
        with Session(platform["engine"]) as other:
            other.execute(text(f"SELECT 1 FROM {row} FOR UPDATE"))
            _refused(cli, db, "busy", *argv)
    assert _lock_is_free(platform, sub_id)
    assert cli(*argv)[1]["changed"] == 1


@pytest.mark.parametrize("code", [None, "40P01"])
def test_an_error_during_the_commit_is_unknown(cli, db, toss, monkeypatch, code):  # noqa: F811
    _sub_id, order = _member(db)
    _flag(db, order)
    _done(toss)
    argv = _argv(cli, order)

    class Broken(Exception):
        pgcode = code

    def commit(_conn):
        raise OperationalError("COMMIT", {}, Broken())

    monkeypatch.setattr(Connection, "commit", commit)
    got, body = cli(*argv)
    assert (got, body["reason"], "committed" in body) == (2, "internal_error type=OperationalError", False)


@pytest.mark.parametrize("argv", [
    ("review-off", "--order", "ORDER"), ("review-off", "--order", "ORDER", "--why", "other"),
    ("review-off", "--order", "ORDER", "--why", ""), ("review-off", "--order", "ORDER", "--why"), ("review-off", *WHY),
    ("review-off", "--order", "ORDER", *WHY, "--sub", "1"), ("review-off", "--sub", "1", *WHY),
    ("review-off", "--order", "ORDER", *WHY, "--revoke"), ("review-off", "--order", "ORDER", *WHY, "--keep-access"),
    ("review-off", "--order", "ORDER", *WHY, "--confirm", "TEST x"),
    ("refund-hold", "--order", "ORDER", *WHY), ("refund-apply", "--order", "ORDER", *WHY),
    ("block", "--sub", "1", *WHY), ("block-all", *WHY), ("leftover-keys", *WHY), ("drop-key", "--sub", "1", *WHY),
])
def test_bad_arguments(cli, db, monkeypatch, argv):  # noqa: F811
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    _sub_id, order = _member(db)
    _refused(cli, db, "bad_arguments", *(order if arg == "ORDER" else arg for arg in argv))


def test_review_off_needs_toss_settings(cli, db, toss, monkeypatch):  # noqa: F811
    _sub_id, order = _member(db)
    _refused(cli, db, "confirm_required", "review-off", "--order", order, *WHY, "--apply")
    _refused(cli, db, "test_phrase_required", "review-off", "--order", order, *WHY, "--apply", "--confirm", "x")
    monkeypatch.setattr(settings, "toss_secret_key", "")
    _refused(cli, db, "toss_unconfigured", "review-off", "--order", order, *WHY)
    assert toss.lookups == 0


def test_the_report_names_the_new_reason():
    assert billing_report._reason("review_off") == "review_off"


@pytest.mark.parametrize(("status", "total", "end", "marked", "given", "done"), [
    ("approved", 0, END, True, ("approved", 0), True),
    ("partial_canceled", 3000, END, True, ("partial_canceled", 3000), True),
    ("canceled", 10000, END, True, ("canceled", 10000), True),
    ("canceled", 10000, None, True, ("canceled", 10000), True),
    ("approved", 0, END, False, ("approved", 0), False),
    ("approved", 0, None, True, ("approved", 0), False),
    ("partial_canceled", 3000, None, True, ("partial_canceled", 3000), False),
    ("partial_canceled", 3000, END, True, ("partial_canceled", 2999), False),
    ("partial_canceled", 3000, END, True, ("approved", 3000), False),
    ("canceled", 10000, END, True, ("partial_canceled", 10000), False),
    *((status, 0, END, True, (status, 0), False) for status in ("attempted", "unknown", "void", "declined")),
])
def test_turn_review_off_conditions(db, status, total, end, marked, given, done):  # noqa: F811
    _sub_id, order = _member(db, ledger_status=status, period_end=end)
    _recorded(db, order, status, total)
    if marked:
        _flag(db, order)
    before = _ledger_row(db, order)
    got = pl.turn_review_off(
        db, order, status=given[0], cancel_total_krw=given[1], why="no-refund", at=NOW, actor="script")
    db.commit()
    assert got is done
    row = _ledger_row(db, order)
    if done:
        assert row["review_needed"] is False and _reasons(row)[-1] == "review_off"
    else:
        assert row == before


# ---------------------------------------------------------------- 청구 경고

CASES = {"partial": ("refund-apply",), "keep": ("refund-apply", "--keep-access"), "review-off": ("review-off", *WHY)}


def _ready(cli, db, toss, case, *, late=25 * HOUR, **member):  # noqa: F811
    """표시가 켜져 있고 예정 시각이 late만큼 지난 회원. 명령을 돌리면 표시가 꺼진다."""
    due = NOW - late
    sub_id, order = _member(db, due=due, end=due, **member)
    _apply(cli, "refund-hold", order)
    if case == "review-off":
        _done(toss)
    else:
        toss.refund(3000 if case == "partial" else 10000)
    return sub_id, order


def _both(cli, case, order):  # noqa: F811
    command, *flags = CASES[case]
    return _preview(cli, command, order, *flags), _apply(cli, command, order, *flags)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("late", [25 * HOUR, 47 * HOUR])
def test_the_warning_is_followed_by_a_charge(cli, db, toss, charges, case, late):  # noqa: F811
    sub_id, order = _ready(cli, db, toss, case, late=late)
    assert ws.renew_due_subscriptions(db) == 0 and charges == []  # 켜져 있는 동안은 나가지 않는다
    for body in _both(cli, case, order):
        assert body["charge_warning"] == "due_within_48h"
        assert body["billing"] == {
            "next_billing_at": admin._iso(NOW - late), "has_key": True, "other_locks": False}
    assert ws.renew_due_subscriptions(db) == 1
    assert len(charges) == 1 and charges[0].startswith(f"ch2-{sub_id}-")


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("why_not", ["future", "over_48h", "cancel", "no_key", "other_mark", "other_open", "expired"])
def test_no_warning_and_no_charge(cli, db, toss, charges, case, why_not):  # noqa: F811
    late = {"future": -HOUR, "over_48h": 48 * HOUR + timedelta(minutes=1)}.get(why_not, 25 * HOUR)
    sub_id, order = _ready(cli, db, toss, case, late=late, cancel=why_not == "cancel")
    if why_not == "no_key":
        _set(db, sub_id, "toss_billing_key = NULL")
    elif why_not == "expired":
        _set(db, sub_id, "status = 'expired'")
        if case == "keep":
            case = "partial"  # 끝난 구독에는 고를 것이 없다. 플래그 없이 전액 환불을 반영한다
    elif why_not.startswith("other"):
        second = _order(sub_id, 2)
        _seed(db, sub_id, second, status="unknown" if why_not == "other_open" else "approved")
        if why_not == "other_mark":
            _flag(db, second)
    for body in _both(cli, case, order):
        # 다른 잠금이 있어도 경고한다(PAY-S3D4 FIX1). 나머지는 경고하지 않는다
        assert ("charge_warning" in body) is why_not.startswith("other")
        assert body["billing"]["has_key"] is (why_not != "no_key")
        assert body["billing"]["other_locks"] is why_not.startswith("other")
    assert ws.renew_due_subscriptions(db) == 0
    assert charges == []


def test_no_warning_when_access_is_revoked(cli, db, toss, charges):  # noqa: F811
    _sub_id, order = _ready(cli, db, toss, "keep")
    assert "charge_warning" in _preview(cli, "refund-apply", order)  # 아직 고르지 않았다
    assert "charge_warning" not in _preview(cli, "refund-apply", order, "--revoke")
    body = _apply(cli, "refund-apply", order, "--revoke")
    assert "charge_warning" not in body and body["billing"]["has_key"] is False
    assert ws.renew_due_subscriptions(db) == 0 and charges == []


def test_no_warning_when_the_mark_does_not_change(cli, db, toss):  # noqa: F811
    due = NOW - 25 * HOUR
    _sub_id, order = _member(db, due=due, end=due)
    for body in _both(cli, "review-off", order):
        assert body["reason"] == "not_flagged" and "charge_warning" not in body
    toss.refund(3000)
    for body in _both(cli, "partial", order):  # 처음부터 꺼져 있었다
        assert "charge_warning" not in body
    _flag(db, order)
    for body in _both(cli, "partial", order):  # 이미 반영돼 켜진 채 남는다
        assert body["reason"] == "already_applied" and "charge_warning" not in body
    _sql(db, "UPDATE payment_ledger SET period_end = NULL")
    toss.refund(3000, 2000)
    for body in _both(cli, "partial", order):  # 이용기간을 못 넣은 건의 부분 취소는 표시를 끄지 않는다
        assert body["review_needed"] is True and "charge_warning" not in body


# ---------------------------------------------------------------- 동시 실행 (실제 두 연결)

def _until_waiting(platform, pid_of):  # noqa: F811
    """그 backend pid가 잠금을 기다릴 때까지. DB 전체에서 찾지 않는다(다른 연결이 걸릴 수 있다)."""
    deadline = time.monotonic() + 2.5  # 운영자 명령의 잠금 상한(3초)보다 짧게
    with platform["engine"].connect().execution_options(isolation_level="AUTOCOMMIT") as watch:
        while not (pid_of() and watch.execute(
            text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid_of()}
        ).scalar()):
            assert time.monotonic() < deadline, "the second connection did not wait"
            time.sleep(0.02)


def _overlap(monkeypatch, platform, at, first, second):  # noqa: F811
    """first가 회원 행을 쥐고 payment_ledger.<at>를 부른 뒤 second를 다른 연결에서 시작한다.

    second가 회원 행에서 실제로 기다리는 것을 확인한 다음 first를 마저 돌린다.
    """
    real, worker = getattr(pl, at), {}
    thread = threading.Thread(target=lambda: worker.update(result=second()), daemon=True)

    def remember(_conn, cursor, statement, *_rest):
        if threading.current_thread() is thread and "FROM users" in statement and "FOR UPDATE" in statement:
            worker["pid"] = cursor.connection.get_backend_pid()

    def hooked(*args, **kwargs):
        result = real(*args, **kwargs)
        if threading.current_thread() is not thread and thread.ident is None:
            thread.start()
            _until_waiting(platform, lambda: worker.get("pid"))
        return result

    event.listen(Engine, "before_cursor_execute", remember)
    monkeypatch.setattr(pl, at, hooked)
    try:
        got = first()
        thread.join(10)
        assert not thread.is_alive()
    finally:
        event.remove(Engine, "before_cursor_execute", remember)
        monkeypatch.setattr(pl, at, real)
    return got, worker["result"]


def _two_orders(db):  # noqa: F811
    """한 회원의 끝난 구독의 주문과, 지금 청구할 때가 된 구독."""
    _old, order = _member(db, status="expired", key=None)
    current = db.execute(text(
        "INSERT INTO subscriptions (user_id, product, source, external_id, status, plan_id, created_at, "
        "current_period_end, next_billing_at, toss_billing_key) "
        "VALUES (101, 'bundle', 'web_toss', 's3d3-now', 'active', 'ch2_monthly', :c, :d, :d, :k) RETURNING id"
    ), {"c": NOW - timedelta(days=31), "d": NOW - HOUR, "k": f"{KEY}-now"}).scalar()
    db.commit()
    return order, current


def _elsewhere(platform, action, *args):  # noqa: F811
    def run():
        with Session(platform["engine"]) as other:
            return action(other, *args)

    return run


def _review_off(cli, order):  # noqa: F811
    phrase = _argv(cli, order)[-1]
    return lambda: admin.run("review-off", order=order, why=WHY[1], apply=True, confirm=phrase)


@pytest.mark.parametrize("first", ["webhook", "review-off"])
def test_webhook_and_review_off_of_one_member(cli, db, platform, toss, charges, monkeypatch, first):  # noqa: F811
    """서로 다른 구독의 주문. 회원 행에서 줄을 서고, 새 표시가 남아 그 회원은 계속 잠겨 있다."""
    order, current = _two_orders(db)
    signaled = _order(current, 2)
    _seed(db, current, signaled)
    _flag(db, order)
    _done(toss)
    off = _review_off(cli, order)
    toss.hook = lambda asked: toss.refund(3000) if asked == signaled else _done(toss)
    hook = _elsewhere(platform, _webhook, signaled)
    if first == "webhook":
        answer, body = _overlap(monkeypatch, platform, "flag_cancel_signal", hook, off)
        assert body["billing"]["other_locks"] is True
    else:
        body, answer = _overlap(monkeypatch, platform, "turn_review_off", off, hook)
    assert answer == (200, "cancel_signal") and (body["ok"], body["changed"]) == (True, 1)
    assert (_ledger_row(db, order)["review_needed"], _ledger_row(db, signaled)["review_needed"]) == (False, True)
    assert ws._process_due(db, current, _now()) == "blocked" and charges == []


def test_webhook_and_review_off_of_one_order_do_not_overlap(cli, db, platform, toss, monkeypatch):  # noqa: F811
    _sub_id, order = _member(db)
    _flag(db, order)
    _done(toss)
    off = _review_off(cli, order)
    seen = []

    def during_lookup(_order_id):
        toss.hook = None
        toss.refund(3000)
        seen.append(_elsewhere(platform, _webhook, order)())
        _done(toss)

    toss.hook = during_lookup
    assert off()["changed"] == 1
    assert seen == [(503, "busy")]  # 토스가 다시 보낸다
    _flag(db, order)
    off = _review_off(cli, order)
    toss.refund(3000)
    real = pl.flag_cancel_signal

    def during_webhook(*args, **kwargs):
        seen.append(off()["reason"])
        return real(*args, **kwargs)

    monkeypatch.setattr(pl, "flag_cancel_signal", during_webhook)
    assert _webhook(db, order) == (200, "cancel_signal")
    assert seen[-1] == "busy" and _ledger_row(db, order)["review_needed"] is True


@pytest.mark.parametrize("first", ["webhook", "renewal"])
def test_webhook_and_renewal(cli, db, platform, toss, charges, monkeypatch, first):  # noqa: F811
    order, current = _two_orders(db)
    toss.refund(3000)
    hook = _elsewhere(platform, _webhook, order)
    renew = _elsewhere(platform, ws._process_due, current, _now())
    if first == "webhook":
        answer, renewed = _overlap(monkeypatch, platform, "flag_cancel_signal", hook, renew)
        assert (renewed, charges) == ("blocked", [])
    else:
        # 시도 기록이 먼저 커밋됐다. 그 한 건은 나가고 다음부터 막힌다(기존에 받아들인 순서).
        renewed, answer = _overlap(monkeypatch, platform, "has_open_review", renew, hook)
        assert renewed == "approved" and len(charges) == 1
    assert answer == (200, "cancel_signal")
    sent = len(charges)
    due = _table(db)[1]["next_billing_at"]
    assert ws._process_due(db, current, due + HOUR) == "blocked" and len(charges) == sent


@pytest.mark.parametrize("first", ["review-off", "renewal"])
def test_review_off_and_renewal(cli, db, platform, toss, charges, monkeypatch, first):  # noqa: F811
    order, current = _two_orders(db)
    _flag(db, order)
    _done(toss)
    off = _review_off(cli, order)
    renew = _elsewhere(platform, ws._process_due, current, _now())
    if first == "review-off":
        body, renewed = _overlap(monkeypatch, platform, "turn_review_off", off, renew)
        assert renewed == "approved" and len(charges) == 1  # 꺼진 것을 본 뒤에 나갔다
    else:
        renewed, body = _overlap(monkeypatch, platform, "has_open_review", renew, off)
        assert (renewed, charges) == ("blocked", [])  # 켜진 것을 봤으니 나가지 않는다
    assert body["changed"] == 1 and not _locked(db)
