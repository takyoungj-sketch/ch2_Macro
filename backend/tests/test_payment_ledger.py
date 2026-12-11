"""PAY-P3 거래 원장. 토스는 대역, DB는 test_fn006_billing의 로컬 임시 DB를 쓴다."""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.platform import web_subscription as ws
from app.platform.billing_period import KST, anchor, next_period_end
from app.platform.toss_client import TossApiError
from test_access_v2 import END, START
from test_fn006_billing import (  # noqa: F401 - db, platform은 fixture
    NOW,
    _apply_ledger_migration,
    _done,
    _not_found,
    _patch,
    _row,
    _sub,
    _user,
    db,
    platform,
)

FIRST_END = next_period_end(anchor({"created_at": START}, END), END)
APPROVED_AT = "2026-12-31T00:00:05+09:00"
SECRETS = ("billing-key-test", "customer-key-test-value", "member@example.invalid", "secret-response-text")


def _approved(billing_key, **kwargs):
    return {
        "status": "DONE", "totalAmount": 10000, "orderId": kwargs["order_id"],
        "paymentKey": "pay-key-fake", "approvedAt": APPROVED_AT,
        "customerEmail": "member@example.invalid", "receipt": "secret-response-text",
    }


def _ledger(db):
    rows = db.execute(text("SELECT * FROM payment_ledger ORDER BY id")).mappings().all()
    db.rollback()
    return [dict(row) for row in rows]


def _due_sub(db, **kwargs):
    user_id = _user(db)
    sub_id = _sub(db, user_id, **kwargs)
    db.commit()
    return user_id, sub_id


def _entitlements(db) -> int:
    return db.execute(text("SELECT count(*) FROM entitlements")).scalar()


def _steps(row):
    return [(item["from"], item["to"], item["basis"], item["reason"]) for item in row["history"]]


def test_approval_writes_one_complete_row(db, monkeypatch):
    _patch(monkeypatch, _not_found, _approved)
    user_id, sub_id = _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    (row,) = _ledger(db)
    assert row["order_id"] == ws.order_id_for(sub_id, END, START)
    assert (row["user_id"], row["subscription_id"], row["plan_id"]) == (user_id, sub_id, "ch2_monthly")
    assert (row["amount_krw"], row["currency"], row["kind"]) == (10000, "KRW", "first")
    assert row["status"] == "approved" and row["toss_payment_key"] == "pay-key-fake"
    assert row["attempted_at"] == NOW and row["approved_at"] == datetime.fromisoformat(APPROVED_AT)
    assert (row["period_start"], row["period_end"]) == (END, FIRST_END)
    assert row["retain_until"] == datetime(2031, 12, 31, 0, 0, 5, tzinfo=KST)
    assert (row["consent_at"], row["terms_version"], row["failed_code"]) == (None, None, None)
    assert (row["cancel_total_krw"], row["review_needed"]) == (0, False)
    assert _steps(row) == [
        (None, "attempted", "lookup", "lookup_absent"),
        ("attempted", "approved", "charge_response", "approved"),
    ]
    assert {item["actor"] for item in row["history"]} == {"system"}


def test_consent_columns_are_copied_from_the_subscription(db, monkeypatch):
    _patch(monkeypatch, _not_found, _approved)
    _, sub_id = _due_sub(db)
    db.execute(
        text("UPDATE subscriptions SET autopay_consent_at = :at, autopay_terms_version = 'v-test' WHERE id = :sid"),
        {"at": START, "sid": sub_id},
    )
    db.commit()
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    (row,) = _ledger(db)
    assert (row["consent_at"], row["terms_version"]) == (START, "v-test")


def test_attempt_is_committed_before_the_charge_call(db, platform, monkeypatch):
    seen = []

    def charge(billing_key, **kwargs):
        other = sessionmaker(bind=platform["engine"])()
        try:
            seen.extend((row["order_id"], row["status"]) for row in _ledger(other))
        finally:
            other.close()
        return _approved(billing_key, **kwargs)

    _patch(monkeypatch, _not_found, charge)
    _, sub_id = _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    assert seen == [(ws.order_id_for(sub_id, END, START), "attempted")]


def test_crash_during_charge_is_finished_by_the_next_lookup(db, monkeypatch):
    calls = []

    def lookup(order_id):
        return _done(order_id) if calls else _not_found(order_id)

    def charge(billing_key, **kwargs):
        calls.append(kwargs["order_id"])
        raise RuntimeError("process stopped")

    _patch(monkeypatch, lookup, charge)
    _, sub_id = _due_sub(db)
    with pytest.raises(RuntimeError):
        ws.renew_due_subscriptions(db, now=NOW)
    db.rollback()
    (left,) = _ledger(db)
    assert left["status"] == "attempted" and left["retain_until"] is None
    assert _row(db, sub_id)["status"] == "pending"
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    (row,) = _ledger(db)
    assert row["status"] == "approved" and row["approved_at"] == NOW
    assert len(calls) == 1
    assert _steps(row)[-1] == ("attempted", "approved", "lookup", "approved")


def test_lost_response_is_unknown_and_grants_nothing(db, monkeypatch):
    def charge(billing_key, **kwargs):
        raise httpx.ReadTimeout("secret-response-text")

    _patch(monkeypatch, _not_found, charge)
    _, sub_id = _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    (first,) = _ledger(db)
    assert first["status"] == "unknown" and first["last_checked_at"] == NOW
    assert first["retain_until"] is None and first["approved_at"] is None
    assert _steps(first)[-1] == ("attempted", "unknown", "charge_response", "transport_error")
    sub = _row(db, sub_id)
    assert sub["status"] == "pending" and sub["external_id"] == "prep-fn006"
    assert _entitlements(db) == 0

    later = NOW + timedelta(hours=1)
    assert ws.renew_due_subscriptions(db, now=later) == 0
    (again,) = _ledger(db)
    assert again["last_checked_at"] == later and again["history"] == first["history"]


def test_unclear_charge_error_keeps_only_the_error_code(db, monkeypatch):
    def charge(billing_key, **kwargs):
        raise TossApiError(500, '{"code":"FAILED_INTERNAL_SYSTEM_PROCESSING","message":"secret-response-text"}')

    _patch(monkeypatch, _not_found, charge)
    _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    (row,) = _ledger(db)
    assert row["status"] == "unknown" and row["failed_code"] is None
    assert _steps(row)[-1][3] == "FAILED_INTERNAL_SYSTEM_PROCESSING"
    assert "secret-response-text" not in str(row)


def test_clear_decline_records_the_code(db, monkeypatch):
    def charge(billing_key, **kwargs):
        raise TossApiError(403, '{"code":"REJECT_CARD_PAYMENT","message":"secret-response-text"}')

    _patch(monkeypatch, _not_found, charge)
    _, sub_id = _due_sub(db, status="active", end=END)
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    (row,) = _ledger(db)
    assert (row["status"], row["failed_code"], row["kind"]) == ("declined", "REJECT_CARD_PAYMENT", "renewal")
    assert row["retain_until"] == datetime(2031, 12, 31, 0, 0, tzinfo=KST)
    assert row["period_start"] is None and row["period_end"] is None
    assert _row(db, sub_id)["status"] == "past_due"


def test_declined_lookup_records_without_a_charge(db, monkeypatch):
    _patch(
        monkeypatch,
        lambda order_id: {"status": "ABORTED", "totalAmount": 10000, "orderId": order_id},
        lambda billing_key, **k: pytest.fail("charged"),
    )
    _, sub_id = _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    (row,) = _ledger(db)
    assert (row["status"], row["failed_code"]) == ("declined", "ABORTED")
    assert _row(db, sub_id)["status"] == "past_due"


def test_duplicate_runs_keep_one_row_and_one_charge(db, platform, monkeypatch):
    calls = []
    inner = []

    def charge(billing_key, **kwargs):
        calls.append(kwargs["order_id"])
        other = sessionmaker(bind=platform["engine"])()
        try:
            inner.append(ws.renew_due_subscriptions(other, now=NOW))
        finally:
            other.close()
        return _approved(billing_key, **kwargs)

    _patch(monkeypatch, _not_found, charge)
    _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert inner == [0] and len(calls) == 1
    assert [row["status"] for row in _ledger(db)] == ["approved"]


@pytest.mark.parametrize("lookup_fails", [False, True])
def test_cancel_reserved_subscription_gets_no_row(db, monkeypatch, lookup_fails):
    def lookup(order_id):
        if lookup_fails:
            raise httpx.ConnectTimeout("timeout")
        return _not_found(order_id)

    _patch(monkeypatch, lookup, lambda billing_key, **k: pytest.fail("charged"))
    _, sub_id = _due_sub(db, cancel=True)
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert _ledger(db) == []
    assert _row(db, sub_id)["status"] == ("pending" if lookup_fails else "expired")


def test_cancel_reserved_but_already_paid_is_still_recorded(db, monkeypatch):
    _patch(monkeypatch, _done, lambda billing_key, **k: pytest.fail("charged"))
    _due_sub(db, cancel=True)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    assert [row["status"] for row in _ledger(db)] == ["approved"]


def test_history_only_grows_and_holds_no_secrets(db, monkeypatch, caplog):
    phase = {"name": "charge_lost"}

    def lookup(order_id):
        if phase["name"] == "lookup_down":
            raise httpx.ConnectTimeout("timeout")
        return _not_found(order_id)

    def charge(billing_key, **kwargs):
        if phase["name"] == "charge_lost":
            raise httpx.ReadTimeout("timeout")
        return _approved(billing_key, **kwargs)

    _patch(monkeypatch, lookup, charge)
    _due_sub(db)
    snapshots = []
    with caplog.at_level("DEBUG"):
        for name, hours in (("charge_lost", 0), ("lookup_down", 25), ("approve", 26)):
            phase["name"] = name
            ws.renew_due_subscriptions(db, now=NOW + timedelta(hours=hours))
            snapshots.append(_ledger(db)[0]["history"])
    for earlier, later in zip(snapshots, snapshots[1:]):
        assert later[: len(earlier)] == earlier
    assert [item["to"] for item in snapshots[-1]] == ["attempted", "unknown", "approved"]
    stored = str(_ledger(db))
    for secret in SECRETS:
        assert secret not in stored
        assert secret not in caplog.text


def test_two_renewals_keep_both_orders(db, monkeypatch):
    _patch(monkeypatch, _not_found, _approved)
    _, sub_id = _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    first_order = _row(db, sub_id)["external_id"]
    db.rollback()
    assert ws.renew_due_subscriptions(db, now=FIRST_END) == 1
    second_order = _row(db, sub_id)["external_id"]
    first, second = _ledger(db)
    assert first_order != second_order
    assert [first["order_id"], second["order_id"]] == [first_order, second_order]
    assert [first["kind"], second["kind"]] == ["first", "renewal"]
    assert second["period_start"] == first["period_end"] == FIRST_END
    assert second["period_end"] > second["period_start"]


def test_ledger_survives_deleting_the_member(db, monkeypatch):
    _patch(monkeypatch, _not_found, _approved)
    _due_sub(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    for table in ("entitlements", "subscriptions", "users"):
        db.execute(text(f"DELETE FROM {table}"))
    db.commit()
    assert [row["status"] for row in _ledger(db)] == ["approved"]


def test_only_one_active_web_subscription_per_member(db):
    user_id = _user(db)
    _sub(db, user_id, status="active", ext="active-one")
    _sub(db, user_id, status="pending", ext="pending-two")
    _sub(db, user_id, status="expired", ext="expired-three")
    db.commit()
    with pytest.raises(IntegrityError):
        _sub(db, user_id, status="active", ext="active-two")
    db.rollback()


def test_migration_can_run_again(db, platform):
    _apply_ledger_migration(platform["engine"])
    _apply_ledger_migration(platform["engine"])


def _lookup_down(order_id):
    raise httpx.ConnectTimeout("timeout")


def _cannot_charge(billing_key, **kwargs):
    pytest.fail("unexpected charge")


def _charge_lost(billing_key, **kwargs):
    raise httpx.ReadTimeout("timeout")


def test_stop_during_lookup_leaves_no_row_and_no_charge(db, monkeypatch):
    def stopped(order_id):
        raise RuntimeError("lookup stopped")

    _patch(monkeypatch, stopped, _cannot_charge)
    _, sub_id = _due_sub(db)
    with pytest.raises(RuntimeError, match="lookup stopped"):
        ws._process_due(db, sub_id, NOW)
    assert _ledger(db) == []


def test_unknown_lookup_creates_no_row(db, monkeypatch):
    _patch(monkeypatch, _lookup_down, _cannot_charge)
    _, sub_id = _due_sub(db)
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    assert _ledger(db) == []


def test_unknown_lookup_updates_an_existing_row(db, monkeypatch):
    def stopped(billing_key, **kwargs):
        raise RuntimeError("process stopped")

    _patch(monkeypatch, _not_found, stopped)
    _, sub_id = _due_sub(db)
    with pytest.raises(RuntimeError):
        ws._process_due(db, sub_id, NOW)
    db.rollback()
    _patch(monkeypatch, _lookup_down, _cannot_charge)
    for hours in (1, 2):
        assert ws._process_due(db, sub_id, NOW + timedelta(hours=hours)) == "unknown"
        (row,) = _ledger(db)
        assert row["status"] == "unknown" and row["last_checked_at"] == NOW + timedelta(hours=hours)
    assert [item["to"] for item in row["history"]] == ["attempted", "unknown"]


def _delete_key_fails(billing_key):
    raise TossApiError(500, '{"code":"SYNTHETIC_DELETE_FAILURE"}')


def _lost_then_cancel(db, monkeypatch):
    _patch(monkeypatch, _not_found, _charge_lost)
    user_id, sub_id = _due_sub(db)
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    snapshot = dict(ws._reread(db, sub_id))
    db.rollback()
    assert ws.set_cancel_at_period_end(db, user_id, True)
    _patch(monkeypatch, _not_found, _cannot_charge)
    # PAY-S3B 준비: 가짜 토스의 빌링키 삭제가 실패해 키가 DB에 남는다(되살리기 시험이 그 키를 쓴다).
    monkeypatch.setattr(ws, "delete_billing_key", _delete_key_fails)
    return sub_id, snapshot


def test_confirmed_absence_with_cancel_closes_the_attempt_as_void(db, monkeypatch):
    sub_id, _ = _lost_then_cancel(db, monkeypatch)
    assert ws._process_due(db, sub_id, NOW) == "expired"
    assert _row(db, sub_id)["status"] == "expired"
    (row,) = _ledger(db)
    assert (row["status"], row["review_needed"]) == ("void", False)
    assert row["retain_until"] == datetime(2031, 12, 31, 0, 0, tzinfo=KST)
    assert _steps(row)[-1] == ("unknown", "void", "lookup", "absent_confirmed_cancel")


def test_expiry_that_updates_nothing_leaves_the_ledger(db, monkeypatch):
    sub_id, snapshot = _lost_then_cancel(db, monkeypatch)
    # snapshot의 해지 예약 전 일정과 다른 일정으로, 다른 실행이 먼저 처리한 상황을 만든다.
    stale = {**snapshot, "next_billing_at": END - timedelta(days=1)}
    ws._mark_expired(db, stale, ws.order_id_for(sub_id, END, START), NOW)
    assert _row(db, sub_id)["status"] == "pending"
    assert [row["status"] for row in _ledger(db)] == ["unknown"]


@pytest.mark.parametrize("revived", [False, True])
def test_approval_after_void_is_flagged_not_overwritten(db, monkeypatch, revived):
    sub_id, snapshot = _lost_then_cancel(db, monkeypatch)
    assert ws._process_due(db, sub_id, NOW) == "expired"
    order_id = ws.order_id_for(sub_id, END, START)
    for _ in range(2):
        if revived:
            db.execute(
                text("UPDATE subscriptions SET status = 'pending', next_billing_at = :due WHERE id = :sid"),
                {"due": END, "sid": sub_id},
            )
            db.commit()
            _patch(monkeypatch, _done, _cannot_charge)
            ws._process_due(db, sub_id, NOW)
        else:
            assert ws._grant(db, snapshot, order_id, payment=_done(order_id), basis="lookup", now=NOW) is False
        (row,) = _ledger(db)
        assert (row["status"], row["review_needed"], row["approved_at"]) == ("void", True, None)
    assert [item["reason"] for item in row["history"]].count("approved_after_void") == 1


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("no_policy", "grant_failed_policy_start"),
        ("zero_rows", "grant_failed_not_updated"),
        ("active_index", "grant_failed_conflict"),
    ],
)
def test_approved_but_not_granted_is_kept_and_later_recovered(db, platform, monkeypatch, failure, reason):
    user_id, sub_id = _due_sub(db)
    original_trial_end = ws.trial_end_for
    if failure == "no_policy":
        monkeypatch.setattr(ws, "trial_end_for", lambda _: None)
    elif failure == "active_index":
        _sub(db, user_id, status="active", due=None, ext="other-active")
        db.commit()

    def move_schedule(delta: str):
        with platform["engine"].begin() as conn:
            conn.execute(
                text("UPDATE subscriptions SET next_billing_at = next_billing_at + CAST(:d AS interval) WHERE id = :sid"),
                {"d": delta, "sid": sub_id},
            )

    def charge(billing_key, **kwargs):
        if failure == "zero_rows":
            move_schedule("1 day")
        return _approved(billing_key, **kwargs)

    _patch(monkeypatch, _not_found, charge)
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    (row,) = _ledger(db)
    assert (row["status"], row["review_needed"], row["toss_payment_key"]) == ("approved", True, "pay-key-fake")
    assert row["approved_at"] == datetime.fromisoformat(APPROVED_AT) and row["retain_until"] is not None
    assert (row["period_start"], row["period_end"]) == (None, None)
    assert _steps(row)[-1] == ("attempted", "approved", "charge_response", reason)
    assert _row(db, sub_id)["status"] == "pending" and _entitlements(db) == 0

    if failure == "no_policy":
        monkeypatch.setattr(ws, "trial_end_for", original_trial_end)
    elif failure == "zero_rows":
        move_schedule("-1 day")
    else:
        db.execute(text("UPDATE subscriptions SET status = 'expired' WHERE external_id = 'other-active'"))
        db.commit()
    _patch(monkeypatch, lambda order_id: _approved(None, order_id=order_id), _cannot_charge)
    assert ws.renew_due_subscriptions(db, now=NOW) == 1
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    (recovered,) = _ledger(db)
    assert (recovered["status"], recovered["review_needed"]) == ("approved", False)
    assert (recovered["period_start"], recovered["period_end"]) == (END, FIRST_END)
    assert recovered["history"][: len(row["history"])] == row["history"]
    assert [item["reason"] for item in recovered["history"][len(row["history"]):]] == ["grant_recovered"]
    assert _entitlements(db) == 2 and _row(db, sub_id)["current_period_end"] == FIRST_END


def test_normal_duplicate_grant_does_not_ask_for_review(db, platform, monkeypatch):
    def charge(billing_key, **kwargs):
        other = sessionmaker(bind=platform["engine"])()
        try:
            snapshot = dict(ws._reread(other, sub_id))
            other.rollback()
            assert ws._grant(other, snapshot, kwargs["order_id"]) is True
        finally:
            other.close()
        return _approved(billing_key, **kwargs)

    _patch(monkeypatch, _not_found, charge)
    _, sub_id = _due_sub(db)
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    (row,) = _ledger(db)
    assert (row["status"], row["review_needed"], row["period_end"]) == ("approved", False, FIRST_END)
    assert [item["to"] for item in row["history"]] == ["attempted", "approved"]


def test_migration_rerun_keeps_void_allowed(db, platform):
    _apply_ledger_migration(platform["engine"])
    _apply_ledger_migration(platform["engine"])
    definition = db.execute(
        text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'payment_ledger_status_chk'")
    ).scalar()
    assert "'void'" in definition
