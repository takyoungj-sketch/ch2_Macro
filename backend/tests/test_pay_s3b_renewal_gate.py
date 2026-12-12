"""PAY-S3B 갱신 판정: 결제 문·재개 기준 시각·48시간·승인 직전 해지 재확인·빌링키 삭제.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 DB 시험은 건너뛴다).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.platform import billing_report
from app.platform import billing_router as billing
from app.platform import payment_ledger as pl
from app.platform import web_subscription as ws
from app.platform.billing_period import KST, anchor, next_period_end
from app.platform.toss_client import TossApiError
from test_access_v2 import END, START, USER
from test_fn006_billing import NOW, _done, _not_found, _renewal_module, _row, _sub, _user  # noqa: F401
from test_fn006_billing import db, platform  # noqa: F401 - fixtures
from test_payment_ledger import _approved, _ledger, _steps
from test_payment_webhook_lock import _seed_ledger, _snapshot

WS_LOG = "app.platform.web_subscription"
KEY = "billing-key-test"


# ---------------------------------------------------------------- 공통 대역

class Toss:
    """가짜 토스. 호출 순서를 기록한다."""

    def __init__(self, monkeypatch, *, lookup=_not_found, charge=_approved, delete=None):
        self.calls: list[str] = []
        self.deleted: list[str] = []
        self._lookup = lookup
        self._charge = charge
        self._delete = delete
        monkeypatch.setattr(ws, "get_payment_by_order", self.lookup)
        monkeypatch.setattr(ws, "charge_billing", self.charge)
        monkeypatch.setattr(ws, "delete_billing_key", self.delete)
        monkeypatch.setattr(ws, "issue_billing_key", self.issue)

    def lookup(self, order_id):
        self.calls.append("lookup")
        return self._lookup(order_id)

    def charge(self, billing_key, **kwargs):
        self.calls.append("charge")
        return self._charge(billing_key, **kwargs)

    def delete(self, billing_key):
        self.calls.append("delete")
        self.deleted.append(billing_key)
        if self._delete is not None:
            self._delete(billing_key)

    def issue(self, auth_key, customer_key):
        self.calls.append("issue")
        return {"billingKey": "issued-key-s3b"}


def _key(db, sub_id):
    value = db.execute(text("SELECT toss_billing_key FROM subscriptions WHERE id = :s"), {"s": sub_id}).scalar()
    db.rollback()
    return value


def _resume(monkeypatch, value):
    monkeypatch.setattr(settings, "ch2_billing_paused", False)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", value)


def _member_sub(db, **kwargs):
    user_id = _user(db)
    sub_id = _sub(db, user_id, **kwargs)
    db.commit()
    return user_id, sub_id


def _decline_charge(billing_key, **kwargs):
    raise TossApiError(403, '{"code":"REJECT_CARD_PAYMENT"}')


def _no_charge(billing_key, **kwargs):
    raise AssertionError("charged")


# ---------------------------------------------------------------- 1. 결제 문

FORTY_ONE = "2026-12-20T10:00:00.000000000000000+09:00"


@pytest.mark.parametrize(
    ("paused", "value", "gate"),
    [
        (True, "2026-12-01T00:00:00+09:00", "paused"),
        (False, "", "resumed_at_unset"),
        (False, "   ", "resumed_at_unset"),
        (False, "2026-12-20", "resumed_at_invalid"),
        (False, "2026-12-20T10:00:00", "resumed_at_invalid"),
        (False, "abc", "resumed_at_invalid"),
        (False, FORTY_ONE, "resumed_at_invalid"),
        (False, "2027-01-01T00:00:00+09:00", "resumed_at_future"),
        (False, "2026-12-20T10:00:00+09:00", "open"),
        (False, "2026-12-20T01:00:00Z", "open"),
        (False, " 2026-12-20T10:00:00+09:00 ", "open"),
    ],
)
def test_gate_values(monkeypatch, paused, value, gate):
    assert len(FORTY_ONE) == 41
    monkeypatch.setattr(settings, "ch2_billing_paused", paused)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", value)
    assert ws.billing_gate(NOW) == gate


def test_resumed_at_parses_offsets(monkeypatch):
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", "2026-12-20T01:00:00Z")
    assert ws.billing_resumed_at() == datetime(2026, 12, 20, 10, tzinfo=KST)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", "")
    assert ws.billing_resumed_at() is None
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", "2026-12-20")
    with pytest.raises(ValueError):
        ws.billing_resumed_at()


def test_gate_equal_to_now_is_open(monkeypatch):
    _resume(monkeypatch, NOW.isoformat())
    assert ws.billing_gate(NOW) == "open"
    assert ws.billing_gate(NOW - timedelta(microseconds=1)) == "resumed_at_future"


CLOSED = [
    (True, "2026-12-01T00:00:00+09:00", "paused"),
    (False, "", "resumed_at_unset"),
    (False, "2026-12-20T10:00:00", "resumed_at_invalid"),
    (False, "2027-06-01T00:00:00+09:00", "resumed_at_future"),
]


@pytest.mark.parametrize(("paused", "value", "gate"), CLOSED)
def test_closed_gate_renewal_touches_nothing(db, monkeypatch, caplog, paused, value, gate):
    _member_sub(db)
    # 키 없는 만료 대상(항목 5)도 문이 닫히면 건드리지 않는다.
    _sub(db, _user_second(db), status="active", key=None, end=NOW - timedelta(days=1),
         due=NOW - timedelta(days=1), cancel=True, ext="prep-keyless")
    db.commit()
    toss = Toss(monkeypatch, charge=_no_charge)
    monkeypatch.setattr(settings, "ch2_billing_paused", paused)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", value)
    before = _snapshot(db)
    with caplog.at_level(logging.ERROR, logger=WS_LOG):
        assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert toss.calls == []
    assert _snapshot(db) == before
    assert f"BILLING_BLOCKED gate={gate}" in caplog.text


def _user_n(db, n: int) -> int:
    return int(db.execute(
        text(
            """
            INSERT INTO users (email, provider, provider_sub, nickname, created_at, toss_customer_key)
            VALUES (:email, 'google', :psub, :nick, :created, :ckey)
            RETURNING id
            """
        ),
        {"email": f"s3b-{n}@example.invalid", "psub": f"sub-s3b-{n}", "nick": f"s3b{n}",
         "created": START - timedelta(days=100), "ckey": f"customer-key-s3b-{n}"},
    ).scalar())


def _user_second(db) -> int:
    return _user_n(db, 2)


@pytest.mark.parametrize(("paused", "value", "gate"), CLOSED[1:])
def test_script_blocked_exits_one(monkeypatch, capsys, paused, value, gate):
    renewal = _renewal_module()
    monkeypatch.setattr(settings, "ch2_billing_paused", paused)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", value)
    monkeypatch.setattr(renewal, "get_platform_session_factory", lambda: pytest.fail("DB factory called"))
    monkeypatch.setattr(renewal, "renew_due_subscriptions", lambda *_a, **_k: pytest.fail("renewal called"))
    assert renewal.main() == 1
    assert capsys.readouterr().out.strip() == f"BLOCKED: {gate}"


def test_script_paused_still_prints_paused(monkeypatch, capsys):
    renewal = _renewal_module()
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", "")
    monkeypatch.setattr(renewal, "get_platform_session_factory", lambda: pytest.fail("DB factory called"))
    assert renewal.main() == 0
    assert capsys.readouterr().out.strip() == "PAUSED"


@pytest.mark.parametrize(("paused", "value", "gate"), CLOSED)
def test_closed_gate_blocks_prepare_activate_and_flags_status(monkeypatch, paused, value, gate):
    issued = []
    monkeypatch.setattr(settings, "ch2_billing_paused", paused)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", value)
    monkeypatch.setattr(billing, "toss_configured", lambda: True)
    monkeypatch.setattr(ws, "issue_billing_key", lambda *a, **k: issued.append(1) or {"billingKey": "x"})
    monkeypatch.setattr(billing, "activate_with_billing_key", lambda *a, **k: issued.append(2))
    monkeypatch.setattr(billing, "ensure_toss_customer_key", lambda *_a, **_k: pytest.fail("customer touched"))
    with pytest.raises(HTTPException) as prepared:
        billing.toss_billing_prepare(billing.TossBillingPrepareRequest(plan_id="ch2_monthly"), USER, object())
    with pytest.raises(HTTPException) as activated:
        billing.toss_billing_activate(
            billing.TossBillingActivateRequest(
                auth_key="auth-key-test", customer_key="customer-key-test", pending_id="pending-test"
            ), USER, object(),
        )
    assert (prepared.value.status_code, prepared.value.detail) == (503, "billing_paused")
    assert (activated.value.status_code, activated.value.detail) == (503, "billing_paused")
    assert issued == []

    class StableAccess:
        def status(self):
            return {"state": "anonymous"}

    monkeypatch.setattr(billing, "resolve_access", lambda *_a, **_k: StableAccess())
    assert billing.billing_status(None, None) == {"state": "anonymous", "billing_paused": True}


def test_open_gate_status_has_no_pause_flag(monkeypatch):
    class StableAccess:
        def status(self):
            return {"state": "anonymous"}

    _resume(monkeypatch, "2026-12-01T00:00:00+09:00")
    monkeypatch.setattr(billing, "resolve_access", lambda *_a, **_k: StableAccess())
    assert billing.billing_status(None, None) == {"state": "anonymous"}


@pytest.mark.parametrize(
    "value",
    ["", "  ", "2026-12-20", "2026-12-20T10:00:00", "abc", FORTY_ONE, "2026-13-01T00:00:00+09:00",
     "2026-12-20T10:00:00+09:00", "2026-12-20T01:00:00Z", " 2026-12-20T10:00:00+09:00 ", "２０２６-12-20T10:00:00+09:00"],
)
def test_report_and_gate_read_the_value_the_same_way(monkeypatch, value):
    monkeypatch.setenv("CH2_BILLING_RESUMED_AT", value)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", value)
    report = billing_report._resumed_at()
    try:
        parsed = ws.billing_resumed_at()
        mine = "unset" if parsed is None else "ok"
    except ValueError:
        mine = "invalid"
    assert (report if report in {"unset", "invalid"} else "ok") == mine
    if mine == "ok":
        assert datetime.fromisoformat(report) == parsed


# ---------------------------------------------------------------- 2. 새 출금 허용 조건

RESUMED = datetime(2026, 12, 30, 0, 0, tzinfo=KST)


def test_due_before_resume_expires_without_charge(db, monkeypatch):
    _resume(monkeypatch, RESUMED.isoformat())
    _, sub_id = _member_sub(db, status="active", due=RESUMED - timedelta(hours=1), end=RESUMED - timedelta(hours=1))
    toss = Toss(monkeypatch, charge=_no_charge)
    assert ws._process_due(db, sub_id, RESUMED + timedelta(hours=1)) == "expired"
    assert toss.calls == ["lookup", "delete"] and toss.deleted == [KEY]
    assert _row(db, sub_id)["status"] == "expired" and _key(db, sub_id) is None
    assert _ledger(db) == []  # 원장 행이 없던 주문에 새 행을 만들지 않는다


def test_unknown_order_before_resume_is_voided(db, monkeypatch):
    _resume(monkeypatch, RESUMED.isoformat())
    due = RESUMED - timedelta(days=2)
    user_id, sub_id = _member_sub(db, status="active", due=due, end=due)
    order_id = ws.order_id_for(sub_id, due, START)
    _seed_ledger(db, user_id, sub_id, order_id, status="unknown")
    toss = Toss(monkeypatch, charge=_no_charge)
    assert ws._process_due(db, sub_id, RESUMED + timedelta(hours=1)) == "expired"
    assert "charge" not in toss.calls
    (row,) = _ledger(db)
    assert row["status"] == "void" and _steps(row)[-1][3] == "before_resume"


@pytest.mark.parametrize("seeded", [True, False])
def test_overdue_past_48h_expires_without_charge(db, monkeypatch, seeded):
    due = NOW - timedelta(hours=48, seconds=1)
    user_id, sub_id = _member_sub(db, status="active", due=due, end=due)
    order_id = ws.order_id_for(sub_id, due, START)
    if seeded:
        _seed_ledger(db, user_id, sub_id, order_id, status="unknown")
    toss = Toss(monkeypatch, charge=_no_charge)
    assert ws._process_due(db, sub_id, NOW) == "expired"
    assert "charge" not in toss.calls and toss.deleted == [KEY]
    assert _row(db, sub_id)["status"] == "expired" and _key(db, sub_id) is None
    if seeded:
        (row,) = _ledger(db)
        assert row["status"] == "void" and _steps(row)[-1][3] == "overdue_48h"
    else:
        assert _ledger(db) == []


@pytest.mark.parametrize("late", [timedelta(hours=48), timedelta(hours=47)])
def test_late_within_48h_charges_from_the_original_due(db, monkeypatch, late):
    due = NOW - late
    _, sub_id = _member_sub(db, due=due)
    toss = Toss(monkeypatch)
    assert ws._process_due(db, sub_id, NOW) == "approved"
    assert toss.calls == ["lookup", "charge"]
    expected = next_period_end(anchor({"created_at": START}, END), due)
    assert _row(db, sub_id)["current_period_end"] == expected


def test_due_equal_to_resume_is_charged(db, monkeypatch):
    _resume(monkeypatch, RESUMED.isoformat())
    _, sub_id = _member_sub(db, status="active", due=RESUMED, end=RESUMED)
    toss = Toss(monkeypatch)
    assert ws._process_due(db, sub_id, RESUMED + timedelta(hours=1)) == "approved"
    assert toss.calls == ["lookup", "charge"]


def test_lookup_approved_is_applied_even_before_resume(db, monkeypatch):
    _resume(monkeypatch, RESUMED.isoformat())
    due = RESUMED - timedelta(days=3)
    _, sub_id = _member_sub(db, status="active", due=due, end=due)
    toss = Toss(monkeypatch, lookup=_done, charge=_no_charge)
    assert ws._process_due(db, sub_id, RESUMED + timedelta(hours=1)) == "approved"
    assert toss.calls == ["lookup"]
    assert _row(db, sub_id)["status"] == "active"


def test_lookup_unknown_changes_nothing_even_if_late(db, monkeypatch):
    _resume(monkeypatch, RESUMED.isoformat())
    due = RESUMED - timedelta(days=3)
    user_id, sub_id = _member_sub(db, status="active", due=due, end=due)
    order_id = ws.order_id_for(sub_id, due, START)
    _seed_ledger(db, user_id, sub_id, order_id, status="unknown")

    def lookup(oid):
        raise httpx.ConnectTimeout("timeout")

    toss = Toss(monkeypatch, lookup=lookup, charge=_no_charge)
    assert ws._process_due(db, sub_id, RESUMED + timedelta(hours=1)) == "unknown"
    assert toss.calls == ["lookup"]
    assert _row(db, sub_id)["status"] == "active" and _key(db, sub_id) == KEY
    (row,) = _ledger(db)
    assert row["status"] == "unknown"


def test_review_lock_still_blocks(db, monkeypatch):
    user_id, sub_id = _member_sub(db)
    _seed_ledger(db, user_id, sub_id, f"ch2-{sub_id}-1-20261101", status="attempted")
    toss = Toss(monkeypatch, charge=_no_charge)
    assert ws._process_due(db, sub_id, NOW) == "blocked"
    assert toss.calls == ["lookup"]


def test_gate_closing_mid_run_blocks_absent_path(db, monkeypatch, caplog):
    _, sub_id = _member_sub(db)

    def lookup(order_id):
        monkeypatch.setattr(settings, "ch2_billing_paused", True)
        return _not_found(order_id)

    toss = Toss(monkeypatch, lookup=lookup, charge=_no_charge)
    with caplog.at_level(logging.ERROR, logger=WS_LOG):
        assert ws._process_due(db, sub_id, NOW) == "blocked"
    assert toss.calls == ["lookup"] and _ledger(db) == []
    assert f"BILLING_BLOCKED gate=paused sub_id={sub_id}" in caplog.text


# ---------------------------------------------------------------- 3. 승인 직전 해지 재확인

def _other_session(platform):
    return sessionmaker(bind=platform["engine"])()


def test_cancel_during_lookup_expires_without_charge(db, platform, monkeypatch):
    _, sub_id = _member_sub(db, status="active", end=NOW)

    def lookup(order_id):
        with _other_session(platform) as other:
            other.execute(text("UPDATE subscriptions SET cancel_at_period_end = TRUE WHERE id = :s"), {"s": sub_id})
            other.commit()
        return _not_found(order_id)

    toss = Toss(monkeypatch, lookup=lookup, charge=_no_charge)
    assert ws._process_due(db, sub_id, NOW) == "expired"
    assert "charge" not in toss.calls and toss.deleted == [KEY]
    assert _row(db, sub_id)["status"] == "expired"
    assert _ledger(db) == []


def test_key_cleared_during_lookup_skips(db, platform, monkeypatch):
    _, sub_id = _member_sub(db, status="active", end=NOW)

    def lookup(order_id):
        with _other_session(platform) as other:
            other.execute(text("UPDATE subscriptions SET toss_billing_key = NULL WHERE id = :s"), {"s": sub_id})
            other.commit()
        return _not_found(order_id)

    toss = Toss(monkeypatch, lookup=lookup, charge=_no_charge)
    assert ws._process_due(db, sub_id, NOW) == "skipped"
    assert toss.calls == ["lookup"] and _ledger(db) == []
    assert _row(db, sub_id)["status"] == "active"


def test_schedule_changed_during_lookup_skips(db, platform, monkeypatch):
    _, sub_id = _member_sub(db, status="active", end=NOW)

    def lookup(order_id):
        with _other_session(platform) as other:
            other.execute(text("UPDATE subscriptions SET next_billing_at = :d WHERE id = :s"),
                          {"d": NOW + timedelta(days=30), "s": sub_id})
            other.commit()
        return _not_found(order_id)

    toss = Toss(monkeypatch, lookup=lookup, charge=_no_charge)
    assert ws._process_due(db, sub_id, NOW) == "skipped"
    assert toss.calls == ["lookup"] and _ledger(db) == []


# ---------------------------------------------------------------- 4. 빌링키 삭제

def _status_seen_by_other(platform, sub_id):
    with _other_session(platform) as other:
        return other.execute(text("SELECT status FROM subscriptions WHERE id = :s"), {"s": sub_id}).scalar()


def test_first_charge_decline_deletes_key_after_commit(db, platform, monkeypatch):
    _, sub_id = _member_sub(db)
    seen = []
    toss = Toss(monkeypatch, charge=_decline_charge, delete=lambda key: seen.append(_status_seen_by_other(platform, sub_id)))
    assert ws._process_due(db, sub_id, NOW) == "declined"
    assert toss.calls == ["lookup", "charge", "delete"]
    assert seen == ["past_due"]  # 상태 커밋 뒤에 삭제 호출
    assert _row(db, sub_id)["status"] == "past_due" and _key(db, sub_id) is None


def _declined_lookup(order_id):
    return {"status": "ABORTED", "totalAmount": 10000, "orderId": order_id, "failure": {"code": "REJECT_CARD_PAYMENT"}}


@pytest.mark.parametrize("path", ["lookup", "charge_exception", "charge_body"])
def test_renewal_decline_deletes_key(db, monkeypatch, path):
    _, sub_id = _member_sub(db, status="active", end=NOW)
    if path == "lookup":
        toss = Toss(monkeypatch, lookup=_declined_lookup, charge=_no_charge)
    elif path == "charge_exception":
        toss = Toss(monkeypatch, charge=_decline_charge)
    else:
        toss = Toss(monkeypatch, charge=lambda key, **k: _declined_lookup(k["order_id"]))
    assert ws._process_due(db, sub_id, NOW) == "declined"
    assert toss.deleted == [KEY] and toss.calls[-1] == "delete"
    assert _row(db, sub_id)["status"] == "past_due" and _key(db, sub_id) is None


def test_period_end_with_cancel_deletes_key(db, monkeypatch):
    _, sub_id = _member_sub(db, status="active", end=NOW, cancel=True)
    toss = Toss(monkeypatch, charge=_no_charge)
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert toss.calls == ["lookup", "delete"]
    assert _row(db, sub_id)["status"] == "expired" and _key(db, sub_id) is None


def _delete_500(key):
    raise TossApiError(500, '{"code":"FAILED_INTERNAL_SYSTEM_PROCESSING"}')


def _delete_transport(key):
    raise httpx.ConnectTimeout("timeout")


def _delete_other(key):
    raise RuntimeError("synthetic")


@pytest.mark.parametrize("failure", [_delete_500, _delete_transport, _delete_other])
@pytest.mark.parametrize("path", ["expired", "declined"])
def test_delete_failure_keeps_key_and_logs_once(db, monkeypatch, caplog, failure, path):
    if path == "expired":
        _, sub_id = _member_sub(db, status="active", end=NOW, cancel=True)
        toss = Toss(monkeypatch, charge=_no_charge, delete=failure)
        status = "expired"
    else:
        _, sub_id = _member_sub(db, status="active", end=NOW)
        toss = Toss(monkeypatch, charge=_decline_charge, delete=failure)
        status = "past_due"
    with caplog.at_level(logging.WARNING, logger=WS_LOG):
        assert ws._process_due(db, sub_id, NOW) == path
    assert toss.deleted == [KEY]
    assert _row(db, sub_id)["status"] == status and _key(db, sub_id) == KEY
    lines = [r.getMessage() for r in caplog.records if "billing_key_delete_failed" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].startswith(f"BILLING_REVIEW billing_key_delete_failed sub_id={sub_id} status=")
    if failure is _delete_500:
        assert lines[0].endswith("status=500 code=FAILED_INTERNAL_SYSTEM_PROCESSING")
    else:
        assert lines[0].endswith("status=None code=OTHER")


def test_key_clear_update_failure_is_swallowed(db, monkeypatch, caplog):
    _, sub_id = _member_sub(db, status="active", end=NOW, cancel=True)
    toss = Toss(monkeypatch, charge=_no_charge)
    real_execute = db.execute

    def execute(statement, *args, **kwargs):
        if "SET toss_billing_key = NULL" in str(statement):
            raise OperationalError("synthetic", {}, Exception("synthetic"))
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", execute)
    with caplog.at_level(logging.WARNING, logger=WS_LOG):
        assert ws._process_due(db, sub_id, NOW) == "expired"
    monkeypatch.setattr(db, "execute", real_execute)
    assert toss.deleted == [KEY] and _key(db, sub_id) == KEY
    assert f"BILLING_REVIEW billing_key_clear_failed sub_id={sub_id} type=OperationalError" in caplog.text


def test_no_delete_on_approved_unknown_blocked_skipped(db, monkeypatch):
    # approved
    _, sub_id = _member_sub(db)
    toss = Toss(monkeypatch)
    assert ws._process_due(db, sub_id, NOW) == "approved"
    assert "delete" not in toss.calls
    db.execute(text("TRUNCATE TABLE payment_ledger, entitlements, subscriptions, users RESTART IDENTITY CASCADE"))
    db.commit()
    # unknown (승인 응답 유실)
    _, sub_id = _member_sub(db)
    toss = Toss(monkeypatch, charge=lambda key, **k: (_ for _ in ()).throw(httpx.ReadTimeout("lost")))
    assert ws._process_due(db, sub_id, NOW) == "unknown"
    assert "delete" not in toss.calls
    db.execute(text("TRUNCATE TABLE payment_ledger, entitlements, subscriptions, users RESTART IDENTITY CASCADE"))
    db.commit()
    # blocked
    user_id, sub_id = _member_sub(db)
    _seed_ledger(db, user_id, sub_id, f"ch2-{sub_id}-1-20261101", status="attempted")
    toss = Toss(monkeypatch, charge=_no_charge)
    assert ws._process_due(db, sub_id, NOW) == "blocked"
    assert "delete" not in toss.calls
    # skipped (아직 예정 시각 전)
    db.execute(text("UPDATE subscriptions SET next_billing_at = :d WHERE id = :s"), {"d": NOW + timedelta(days=1), "s": sub_id})
    db.commit()
    assert ws._process_due(db, sub_id, NOW) == "skipped"
    assert "delete" not in toss.calls


MARKER = "MARKER-S3B-BILLING-KEY-0000"


@pytest.mark.parametrize("path", ["declined", "expired", "overdue"])
def test_billing_key_never_in_logs_or_history(db, monkeypatch, caplog, path):
    if path == "declined":
        user_id, sub_id = _member_sub(db, key=MARKER)
        charge = _decline_charge
    elif path == "expired":
        user_id, sub_id = _member_sub(db, key=MARKER, status="active", end=NOW, cancel=True)
        charge = _no_charge
    else:
        due = NOW - timedelta(days=3)
        user_id, sub_id = _member_sub(db, key=MARKER, status="active", end=due, due=due)
        _seed_ledger(db, user_id, sub_id, ws.order_id_for(sub_id, due, START), status="unknown")
        charge = _no_charge
    toss = Toss(monkeypatch, charge=charge, delete=_delete_500)
    with caplog.at_level(logging.DEBUG):
        ws._process_due(db, sub_id, NOW)
    assert toss.deleted == [MARKER]
    assert MARKER not in caplog.text
    for row in _ledger(db):
        assert MARKER not in str(row)


# ---------------------------------------------------------------- 5. 키 없는 active 구독 정리

def test_keyless_active_expires_after_period_end(db, monkeypatch, caplog):
    gone = _sub(db, _user_n(db, 11), status="active", key=None, end=NOW - timedelta(seconds=1),
                due=NOW - timedelta(seconds=1), cancel=True, ext="s3b-gone")
    empty = _sub(db, _user_n(db, 12), status="active", key="", end=NOW, due=NOW, cancel=True, ext="s3b-empty")
    inside = _sub(db, _user_n(db, 13), status="active", key=None, end=NOW + timedelta(days=1),
                  due=NOW + timedelta(days=1), cancel=True, ext="s3b-inside")
    no_end = _sub(db, _user_n(db, 14), status="active", key=None, end=None, due=None, cancel=True, ext="s3b-noend")
    pending = _sub(db, _user_n(db, 15), status="pending", key=None, end=NOW - timedelta(days=1), due=None,
                   ext="s3b-pending")
    past_due = _sub(db, _user_n(db, 16), status="past_due", key=None, end=NOW - timedelta(days=1), due=None,
                    ext="s3b-pastdue")
    keyed = _sub(db, _user_n(db, 17), status="active", key=KEY, end=NOW - timedelta(days=1),
                 due=NOW + timedelta(days=1), ext="s3b-keyed")
    db.commit()
    toss = Toss(monkeypatch, charge=_no_charge)
    with caplog.at_level(logging.INFO, logger=WS_LOG):
        assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert toss.calls == []
    status = {sid: _row(db, sid)["status"] for sid in (gone, empty, inside, no_end, pending, past_due, keyed)}
    assert status == {gone: "expired", empty: "expired", inside: "active", no_end: "active",
                      pending: "pending", past_due: "past_due", keyed: "active"}
    assert "renew expired keyless active subscriptions count=2" in caplog.text
    assert _ledger(db) == []


def test_member_can_subscribe_again_after_keyless_expiry(db, monkeypatch):
    user_id = _user(db)
    _sub(db, user_id, status="active", key=None, end=NOW - timedelta(days=1), due=NOW - timedelta(days=1),
         cancel=True, ext="s3b-old")
    db.commit()
    later = NOW + timedelta(days=1)
    Toss(monkeypatch)
    ws.renew_due_subscriptions(db, now=later)
    assert ws.has_blocking_subscription(db, user_id) is False
    _, external_id = ws.create_billing_pending(
        db, user_id=user_id, plan_id="ch2_monthly", product="bundle",
        terms_version=ws.AUTOPAY_TERMS_VERSION, now=later,
    )
    result = ws.activate_with_billing_key(
        db, user_id=user_id, pending_external_id=external_id, auth_key="auth-key-test",
        customer_key="customer-key-test-value", amount=10000, order_name="CH2 월 구독",
        user_email=None, now=later,
    )
    assert result["outcome"] == "approved"


def test_keyless_active_blocks_registration_before_cleanup(db, monkeypatch):
    """정리 전에는 지금처럼 막힌다(정리 UPDATE가 실제로 길을 연다는 대조)."""
    user_id = _user(db)
    _sub(db, user_id, status="active", key=None, end=NOW - timedelta(days=1), due=NOW - timedelta(days=1),
         cancel=True, ext="s3b-old")
    db.commit()
    Toss(monkeypatch)
    _, external_id = ws.create_billing_pending(
        db, user_id=user_id, plan_id="ch2_monthly", product="bundle",
        terms_version=ws.AUTOPAY_TERMS_VERSION, now=NOW + timedelta(days=1),
    )
    with pytest.raises(ValueError, match="already_subscribed"):
        ws.activate_with_billing_key(
            db, user_id=user_id, pending_external_id=external_id, auth_key="auth-key-test",
            customer_key="customer-key-test-value", amount=10000, order_name="CH2 월 구독",
            user_email=None, now=NOW + timedelta(days=1),
        )


# ---------------------------------------------------------------- 6. 발급 뒤 DB 오류

def _pending(db):
    user_id = _user(db)
    db.commit()
    _, external_id = ws.create_billing_pending(
        db, user_id=user_id, plan_id="ch2_monthly", product="bundle",
        terms_version=ws.AUTOPAY_TERMS_VERSION, now=NOW,
    )
    return user_id, external_id


def _activate(db, user_id, external_id):
    return ws.activate_with_billing_key(
        db, user_id=user_id, pending_external_id=external_id, auth_key="auth-key-test",
        customer_key="customer-key-test-value", amount=10000, order_name="CH2 월 구독",
        user_email=None, now=NOW,
    )


@pytest.mark.parametrize("where", ["SET toss_billing_key = :bk", "SELECT 1 FROM users WHERE id = :uid FOR UPDATE"])
def test_db_error_after_issue_deletes_the_key_and_reraises(db, monkeypatch, where):
    user_id, external_id = _pending(db)
    toss = Toss(monkeypatch)
    real_execute = db.execute
    boom = OperationalError("synthetic", {}, Exception("synthetic"))

    def execute(statement, *args, **kwargs):
        if where in str(statement):
            raise boom
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", execute)
    with pytest.raises(OperationalError) as raised:
        _activate(db, user_id, external_id)
    monkeypatch.setattr(db, "execute", real_execute)
    assert raised.value is boom
    assert toss.calls == ["issue", "delete"] and toss.deleted == ["issued-key-s3b"]
    assert db.execute(text("SELECT count(*) FROM subscriptions WHERE toss_billing_key IS NOT NULL")).scalar() == 0


def test_commit_error_after_issue_deletes_the_key(db, monkeypatch):
    user_id, external_id = _pending(db)
    toss = Toss(monkeypatch)
    real_commit = db.commit
    state = {"armed": False}
    real_execute = db.execute

    def execute(statement, *args, **kwargs):
        if "SET toss_billing_key = :bk" in str(statement):
            state["armed"] = True
        return real_execute(statement, *args, **kwargs)

    def commit():
        if state["armed"]:
            state["armed"] = False
            raise OperationalError("synthetic", {}, Exception("synthetic"))
        return real_commit()

    monkeypatch.setattr(db, "execute", execute)
    monkeypatch.setattr(db, "commit", commit)
    with pytest.raises(OperationalError):
        _activate(db, user_id, external_id)
    monkeypatch.setattr(db, "commit", real_commit)
    monkeypatch.setattr(db, "execute", real_execute)
    db.rollback()
    assert toss.deleted == ["issued-key-s3b"]


def test_rejection_paths_delete_exactly_once(db, monkeypatch):
    # already_subscribed
    user_id, external_id = _pending(db)
    _sub(db, user_id, status="active", end=NOW + timedelta(days=10), due=NOW + timedelta(days=10), ext="s3b-open")
    db.commit()
    toss = Toss(monkeypatch)
    with pytest.raises(ValueError, match="already_subscribed"):
        _activate(db, user_id, external_id)
    assert toss.deleted == ["issued-key-s3b"]
    db.execute(text("TRUNCATE TABLE payment_ledger, entitlements, subscriptions, users RESTART IDENTITY CASCADE"))
    db.commit()
    # payment_in_progress (발급 뒤 잠금 안에서 처음 보인다)
    user_id, external_id = _pending(db)
    toss = Toss(monkeypatch)
    seen = {"n": 0}

    def review(session, uid, **kwargs):
        seen["n"] += 1
        return seen["n"] > 1

    monkeypatch.setattr(pl, "has_open_review", review)
    with pytest.raises(ValueError, match="payment_in_progress"):
        _activate(db, user_id, external_id)
    assert toss.deleted == ["issued-key-s3b"]


def test_success_does_not_delete(db, monkeypatch):
    user_id, external_id = _pending(db)
    toss = Toss(monkeypatch)
    assert _activate(db, user_id, external_id)["outcome"] == "approved"
    assert toss.calls == ["issue", "lookup", "charge"]


def test_utc_aware_now_used_by_default(monkeypatch):
    _resume(monkeypatch, (datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
    assert ws.billing_gate() == "open"


# ---------------------------------------------------------------- FIX1. 재개 기준 시각 형식 엄격화

FIX1_INVALID = [
    "2026-12-19T00:00:00+09:60",
    "2026-12-19T00:00:00-00:99",
    "2026-12-19T00:00:00+15:00",
    "2026-12-19T24:00:00Z",
    "2026-12-19T23:60:00Z",
    "2026-12-19T23:59:60Z",
    "2026-12-19T00:00+09:00",          # 초 없음
    "2026-12-19 00:00:00+09:00",       # 공백 구분자
    "2026-12-19T00:00:00+0900",        # 콜론 없는 오프셋
    "2026-12-19T00:00:00z",            # 소문자 z
    "2026-12-19t00:00:00Z",            # 소문자 t
    "２０２６-12-19T00:00:00+09:00",    # 전각 숫자
    "2026-12-19T00:00:00.1234567Z",    # 소수 7자리
    "2026-13-01T00:00:00+09:00",       # 13월
    "2026-02-30T00:00:00+09:00",       # 2월 30일
    "2026-12-19T00:00:00+09:00X",      # 끝에 글자
    "2026-12-19T00:00:00Z extra",
    "2026-12-19T00:00:00\n+09:00",     # 안쪽 줄바꿈
    "2026-12-19",                      # 날짜만
    "2026-12-19T00:00:00",             # 시간대 없음
]

FIX1_VALID = [
    "2026-12-19T00:00:00Z",
    "2026-12-19T00:00:00+09:00",
    "2026-12-19T00:00:00-05:00",
    "2026-12-19T00:00:00+14:00",
    "2026-12-19T00:00:00+00:00",
    "2026-12-19T00:00:00.5+09:00",
    "2026-12-19T00:00:00.123456Z",
    "  2026-12-19T00:00:00+09:00  ",
    "2026-12-19T00:00:00+09:00\n",
]


@pytest.mark.parametrize("value", FIX1_INVALID)
def test_fix1_out_of_range_or_odd_forms_close_the_gate(monkeypatch, value):
    _resume(monkeypatch, value)
    assert ws.billing_gate(NOW) == "resumed_at_invalid"
    with pytest.raises(ValueError, match="resumed_at_invalid"):
        ws.parse_billing_resumed_at(value)


@pytest.mark.parametrize("value", FIX1_VALID)
def test_fix1_valid_forms_open_the_gate(monkeypatch, value):
    _resume(monkeypatch, value)
    assert ws.billing_gate(NOW) == "open"
    assert ws.parse_billing_resumed_at(value).tzinfo is not None


@pytest.mark.parametrize("value", FIX1_INVALID + FIX1_VALID + ["", "   ", None])
def test_fix1_report_and_gate_agree(monkeypatch, tmp_path, value):
    if value is None:
        import app.config as config_module

        monkeypatch.delenv("CH2_BILLING_RESUMED_AT", raising=False)
        monkeypatch.setattr(config_module, "_ENV_FILE", tmp_path / "missing.env")
    else:
        monkeypatch.setenv("CH2_BILLING_RESUMED_AT", value)
    _resume(monkeypatch, value or "")
    report = billing_report._resumed_at()
    gate = ws.billing_gate(NOW)
    expected = {"unset": "resumed_at_unset", "invalid": "resumed_at_invalid"}.get(report, "open")
    assert gate == expected
    if expected == "open":
        assert report == value.strip()


def test_fix1_parse_reads_only_its_argument(monkeypatch):
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", "2026-12-19T00:00:00+09:60")
    monkeypatch.setenv("CH2_BILLING_RESUMED_AT", "2026-12-19T00:00:00+09:60")
    assert ws.parse_billing_resumed_at("2026-12-19T00:00:00Z") == datetime(2026, 12, 19, tzinfo=timezone.utc)
    assert ws.parse_billing_resumed_at(None) is None


def test_fix1_invalid_offset_never_reaches_charge(db, monkeypatch):
    """검수 재현의 되풀이 방지: +09:60이면 예정 시각이 지금인 pending도 승인 호출이 없다."""
    _resume(monkeypatch, "2026-12-19T00:00:00+09:60")
    _, sub_id = _member_sub(db, due=NOW)
    toss = Toss(monkeypatch)
    before = _snapshot(db)
    assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert ws._process_due(db, sub_id, NOW) == "blocked"
    assert "charge" not in toss.calls
    assert _snapshot(db) == before
    monkeypatch.setattr(billing, "toss_configured", lambda: True)
    monkeypatch.setattr(billing, "ensure_toss_customer_key", lambda *_a, **_k: pytest.fail("customer touched"))
    with pytest.raises(HTTPException) as prepared:
        billing.toss_billing_prepare(billing.TossBillingPrepareRequest(plan_id="ch2_monthly"), USER, object())
    with pytest.raises(HTTPException) as activated:
        billing.toss_billing_activate(
            billing.TossBillingActivateRequest(
                auth_key="auth-key-test", customer_key="customer-key-test", pending_id="pending-test"
            ), USER, object(),
        )
    assert (prepared.value.status_code, prepared.value.detail) == (503, "billing_paused")
    assert (activated.value.status_code, activated.value.detail) == (503, "billing_paused")
    assert "issue" not in toss.calls


def test_fix1_key_clear_needs_ended_status(db, platform, monkeypatch):
    """삭제 호출 도중 다른 연결이 구독을 active로 되돌리면, 삭제가 성공해도 DB의 키는 비우지 않는다."""
    _, sub_id = _member_sub(db, status="active", end=NOW, cancel=True)

    def revive(key):
        with _other_session(platform) as other:
            other.execute(text("UPDATE subscriptions SET status = 'active' WHERE id = :s"), {"s": sub_id})
            other.commit()

    toss = Toss(monkeypatch, charge=_no_charge, delete=revive)
    assert ws._process_due(db, sub_id, NOW) == "expired"
    assert toss.deleted == [KEY]
    assert _row(db, sub_id)["status"] == "active" and _key(db, sub_id) == KEY
