"""PAY-P5B 결제 현황 조회(읽기 전용). 로컬 임시 DB(test_fn006_billing의 platform) + 시험 역할 + 토스 대역."""

from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import settings
from app.platform import billing_report as br
from app.platform import toss_client
from app.platform.billing_period import KST
from app.platform.toss_client import TossApiError
from test_fn006_billing import db, platform  # noqa: F401 - fixtures

BACKEND = Path(__file__).resolve().parents[1]
MODULE = BACKEND / "app" / "platform" / "billing_report.py"
SCRIPT = BACKEND / "scripts" / "platform_billing_report.py"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=KST)

# 민감값 표식. 출력 어디에도 나오면 안 된다.
EMAIL = "mark-email-p5b@example.invalid"
CUSTOMER = "MARKCUSTOMERKEYP5B"
BILLING = "MARKBILLINGKEYP5B"
EXTERNAL = "MARKEXTERNALIDP5B"
PAYKEY = "MARKPAYMENTKEYP5B"
MICROS = "1767323045123456"
FOREIGN = "MARKFOREIGNORDERP5B"
MARKERS = (EMAIL, CUSTOMER, BILLING, EXTERNAL, PAYKEY, MICROS, FOREIGN)

RO_COLUMNS = (
    "id, user_id, product, source, external_id, status, plan_id, current_period_end, next_billing_at, "
    "cancel_at_period_end, created_at, updated_at, autopay_consent_at, autopay_terms_version"
)
WRITE_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|CREATE|ALTER|DROP|TRUNCATE|GRANT|REVOKE|COPY|VACUUM)\b", re.I)


# ---------------------------------------------------------------- 시험 역할


@pytest.fixture(scope="module")
def roles(platform):
    """설계 §5.3과 같은 역할(ro)과 어긋난 역할 셋. 모듈 끝에 권한을 거두고 지운다."""
    url = make_url(platform["dsn"])
    tag = uuid.uuid4().hex[:8]
    names = {kind: f"p5b_{kind}_{tag}" for kind in ("ro", "rw", "users", "key")}
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    database = url.database
    try:
        with admin.connect() as conn:
            for kind, name in names.items():
                conn.execute(text(f'CREATE ROLE "{name}" LOGIN'))
                if kind != "rw":
                    conn.execute(text(f'ALTER ROLE "{name}" SET default_transaction_read_only = on'))
                conn.execute(text(f'GRANT CONNECT ON DATABASE "{database}" TO "{name}"'))
                conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{name}"'))
                conn.execute(text(f'GRANT SELECT ON payment_ledger, entitlements TO "{name}"'))
                if kind == "key":
                    conn.execute(text(f'GRANT SELECT ON subscriptions TO "{name}"'))
                else:
                    conn.execute(text(f'GRANT SELECT ({RO_COLUMNS}) ON subscriptions TO "{name}"'))
                if kind == "users":
                    conn.execute(text(f'GRANT SELECT ON users TO "{name}"'))
        yield {kind: url.set(username=name, password=None).render_as_string(hide_password=False)
               for kind, name in names.items()}
    finally:
        with admin.connect() as conn:
            for name in names.values():
                conn.execute(text(f'DROP OWNED BY "{name}"'))
                conn.execute(text(f'DROP ROLE IF EXISTS "{name}"'))
        admin.dispose()


@pytest.fixture
def toss(monkeypatch):
    """토스 대역. 조회 결과는 orders[order_id]로 정한다. 조회 말고 다른 토스 호출은 기록하고 실패시킨다."""
    state = {"orders": {}, "lookups": [], "forbidden": []}

    def lookup(order_id):
        state["lookups"].append(order_id)
        result = state["orders"].get(order_id)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}')
        return result

    def forbidden(name):
        def call(*_a, **_k):
            state["forbidden"].append(name)
            raise AssertionError(f"forbidden toss call {name}")
        return call

    for name in ("charge_billing", "delete_billing_key", "issue_billing_key", "confirm_payment"):
        monkeypatch.setattr(toss_client, name, forbidden(name))

    class NoNetwork:
        def __init__(self, *_a, **_k):
            state["forbidden"].append("httpx")
            raise AssertionError("network")

    monkeypatch.setattr(toss_client.httpx, "Client", NoNetwork)
    monkeypatch.setattr(br, "get_payment_by_order", lookup)
    monkeypatch.setattr(br, "toss_configured", lambda: True)
    return state


@pytest.fixture
def ro(roles, monkeypatch, platform):
    monkeypatch.setattr(settings, "platform_ro_database_url", roles["ro"])
    # 앱 계정 주소가 있어도 쓰지 않는다.
    monkeypatch.setattr(settings, "platform_database_url", platform["dsn"])
    monkeypatch.delenv("CH2_BILLING_RESUMED_AT", raising=False)
    monkeypatch.setattr(br, "_resumed_at", lambda: "unset")
    return roles


def run(*argv, now=NOW):
    out = io.StringIO()
    code = br.main(list(argv), now=now, sleep=lambda _s: None, out=out)
    return code, out.getvalue()


def run_json(*argv, now=NOW):
    code, output = run(*argv, "--json", now=now)
    return code, json.loads(output)


# ---------------------------------------------------------------- 자료


def _user(db, email=EMAIL) -> int:
    return int(db.execute(
        text(
            """
            INSERT INTO users (email, provider, provider_sub, nickname, toss_customer_key)
            VALUES (:email, 'google', :email, :email, :ck) RETURNING id
            """
        ),
        {"email": email, "ck": CUSTOMER},
    ).scalar())


def _sub(db, uid, *, status="pending", due=None, cancel=False, plan="ch2_monthly", key=BILLING, ext=None) -> int:
    return int(db.execute(
        text(
            """
            INSERT INTO subscriptions (user_id, product, source, external_id, status, plan_id,
                                       next_billing_at, cancel_at_period_end, toss_billing_key)
            VALUES (:uid, 'bundle', 'web_toss', :ext, :status, :plan, :due, :cancel, :key)
            RETURNING id
            """
        ),
        {"uid": uid, "ext": ext or f"{EXTERNAL}-{uuid.uuid4().hex[:6]}", "status": status, "plan": plan,
         "due": due, "cancel": cancel, "key": key},
    ).scalar())


def _order(sub_id, day="20261209") -> str:
    return f"ch2-{sub_id}-{MICROS}-{day}"


def _ledger(db, order_id, uid, sid, status, *, at=NOW - timedelta(hours=1), amount=10000, review=False,
            reasons=("lookup_absent",), cancel_total=0, approved_at=None, checked=None) -> None:
    history = [{"at": "x", "from": None, "to": status, "reason": r, "basis": "lookup", "actor": "system"}
               for r in reasons]
    db.execute(
        text(
            """
            INSERT INTO payment_ledger (order_id, user_id, subscription_id, plan_id, amount_krw, kind,
                attempted_at, status, toss_payment_key, approved_at, review_needed, history,
                cancel_total_krw, last_checked_at)
            VALUES (:oid, :uid, :sid, 'ch2_monthly', :amount, 'first', :at, :status, :pk, :appr,
                    :review, CAST(:history AS jsonb), :cancel, :checked)
            """
        ),
        {"oid": order_id, "uid": uid, "sid": sid, "amount": amount, "at": at, "status": status,
         "pk": PAYKEY, "appr": approved_at, "review": review, "history": json.dumps(history),
         "cancel": cancel_total, "checked": checked},
    )


def _payment(order_id, status="DONE", amount=10000, cancels=None):
    body = {"orderId": order_id, "status": status, "totalAmount": amount, "paymentKey": PAYKEY,
            "customerEmail": EMAIL, "customerKey": CUSTOMER, "billingKey": BILLING}
    if cancels is not None:
        body["cancels"] = [{"cancelAmount": c} for c in cancels]
    return body


def _snapshot(db):
    out = {}
    for table in ("payment_ledger", "subscriptions", "entitlements"):
        cols = "id, updated_at, history" if table == "payment_ledger" else "id, updated_at"
        out[table] = [tuple(r) for r in db.execute(text(f"SELECT {cols} FROM {table} ORDER BY id")).all()]
    db.rollback()
    return out


def _mixed(db):
    """여러 상태가 섞인 자료. (uid, sids, orders)"""
    uid = _user(db)
    s_active = _sub(db, uid, status="active", due=NOW + timedelta(days=3))
    s_overdue = _sub(db, uid, status="pending", due=NOW - timedelta(days=1), cancel=True)
    s_old = _sub(db, uid, status="expired", plan="bundle_monthly")
    s_nokey1 = _sub(db, uid, status="pending", key=None)
    s_nokey2 = _sub(db, uid, status="pending", key=None)
    _sub(db, uid, status="past_due")
    orders = {
        "approved": _order(s_active, "20261201"),
        "unknown": _order(s_overdue, "20261208"),
        "review": _order(s_old, "20261101"),
        "foreign": FOREIGN,
    }
    _ledger(db, orders["approved"], uid, s_active, "approved", approved_at=NOW - timedelta(hours=1))
    _ledger(db, orders["unknown"], uid, s_overdue, "unknown", at=NOW - timedelta(days=2), checked=NOW)
    _ledger(db, orders["review"], uid, s_old, "approved", at=NOW - timedelta(days=40), review=True,
            reasons=("lookup_absent", "cancel_signal", "secret text with spaces"))
    _ledger(db, orders["foreign"], uid, s_old, "declined", at=NOW - timedelta(days=5))
    db.execute(
        text("INSERT INTO entitlements (user_id, product, active, expires_at) VALUES "
             "(:uid, 'bundle', TRUE, :future), (:uid, 'macro', TRUE, :past)"),
        {"uid": uid, "future": NOW + timedelta(days=10), "past": NOW - timedelta(days=1)},
    )
    db.commit()
    return uid, {"active": s_active, "overdue": s_overdue, "nokey": (s_nokey1, s_nokey2)}, orders


# ---------------------------------------------------------------- 접속 규칙


def test_missing_ro_url_refuses_without_using_the_app_account(monkeypatch, platform):
    monkeypatch.setattr(settings, "platform_ro_database_url", "")
    monkeypatch.setattr(settings, "platform_database_url", platform["dsn"])
    monkeypatch.setattr(br, "create_engine", lambda *a, **k: pytest.fail("engine created"))
    for argv in ((), ("--since", "2026-12-01T00:00:00+09:00")):
        code, output = run(*argv)
        assert code == 2 and output.strip() == "REFUSED: ro_database_unconfigured"


def test_destination_argument_is_refused(ro):
    for flag in ("--database-url=postgresql://x", "--database"):
        code, output = run(flag)
        assert code == 2 and output.strip() == "REFUSED: destination_argument"


@pytest.mark.parametrize(("kind", "reason"), [
    ("rw", "not_read_only"), ("users", "role_too_wide"), ("key", "role_too_wide"),
])
def test_wrong_roles_are_refused_before_any_query(db, roles, monkeypatch, toss, kind, reason):
    monkeypatch.setattr(settings, "platform_ro_database_url", roles[kind])
    _mixed(db)
    for argv in ((), ("--reconcile",), ("--since", "2026-12-01T00:00:00+09:00")):
        code, output = run(*argv)
        assert code == 2 and output.strip() == f"REFUSED: {reason}"
    assert toss["lookups"] == []


def test_design_role_runs(db, ro):
    code, output = run()
    assert code == 0 and output.splitlines()[-1] == "ATTENTION: 0"


def test_queries_run_in_a_read_only_transaction(db, ro, monkeypatch):
    seen = []
    original = br.collect_status

    def spy(conn, now):
        seen.append(conn.execute(text("SHOW transaction_read_only")).scalar())
        return original(conn, now)

    monkeypatch.setattr(br, "collect_status", spy)
    assert run()[0] == 0
    assert seen == ["on"]


def test_read_only_transaction_holds_even_for_a_writable_role(platform):
    """역할 기본값과 상관없이 조회 트랜잭션 자체가 READ ONLY이고 끝에 ROLLBACK한다."""
    engine = create_engine(platform["dsn"], isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SHOW transaction_read_only")).scalar() == "off"
            seen = br._read_only(conn, lambda c: c.execute(text("SHOW transaction_read_only")).scalar())
            assert seen == "on"
            assert conn.execute(text("SELECT now() = statement_timestamp()")).scalar() is True
    finally:
        engine.dispose()


# ---------------------------------------------------------------- 쓰기 없음


def test_three_forms_write_nothing(db, ro, toss):
    _, _, orders = _mixed(db)
    toss["orders"][orders["approved"]] = _payment(orders["approved"])
    before = _snapshot(db)
    for argv in ((), ("--reconcile",), ("--since", "2026-12-01T00:00:00+09:00")):
        for extra in ((), ("--json",)):
            assert run(*argv, *extra)[0] == 0
    assert _snapshot(db) == before
    assert toss["forbidden"] == []


def test_sources_have_no_write_sql():
    for path in (MODULE, SCRIPT):
        source = path.read_text(encoding="utf-8")
        assert WRITE_SQL.findall(source) == [], path.name
        assert "users" not in re.findall(r"FROM\s+(\w+)", source, re.I)
        assert "external_id" not in source
        # 빌링키 열 이름은 권한 확인(has_column_privilege) 한 곳에만 나온다.
        assert [line for line in source.splitlines() if "toss_billing_key" in line and "has_column_privilege" not in line] == []


def test_only_the_toss_lookup_is_imported():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "app.platform.toss_client":
            imported |= {alias.name for alias in node.names}
        if isinstance(node, ast.Import):
            assert all(alias.name != "app.platform.toss_client" for alias in node.names)
    assert imported == {"TossApiError", "get_payment_by_order", "toss_configured"}


# ---------------------------------------------------------------- 민감값 없음


def test_outputs_carry_no_sensitive_values(db, ro, toss, monkeypatch):
    monkeypatch.setattr(settings, "toss_secret_key", "MARKSECRETP5B")
    monkeypatch.setattr(settings, "toss_webhook_secret", "MARKHOOKP5B")
    _, _, orders = _mixed(db)
    for name, order_id in orders.items():
        toss["orders"][order_id] = _payment(order_id)
    outputs = []
    for argv in ((), ("--reconcile",), ("--since", "2026-11-01T00:00:00+09:00")):
        for extra in ((), ("--json",)):
            code, output = run(*argv, *extra)
            assert code == 0
            outputs.append(output)
    joined = "\n".join(outputs)
    for marker in MARKERS + ("MARKSECRETP5B", "MARKHOOKP5B", "secret text"):
        assert marker not in joined
    assert "ch2-" in joined and "-…-20261201" in joined and "foreign-order" in joined


def test_mask_order():
    assert br.mask_order("ch2-12-1767323045000000-20261201") == "ch2-12-…-20261201"
    assert br.mask_order("other-12") == "foreign-order"
    assert br.mask_order(None) == "foreign-order"


# ---------------------------------------------------------------- 현황 숫자


def test_status_keys(db, ro, monkeypatch):
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    _, sids, orders = _mixed(db)
    code, report = run_json()
    assert code == 0
    assert report["generated_at"] == NOW.isoformat()
    assert report["billing_paused"] is True and report["billing_resumed_at"] == "unset"
    assert report["subs_by_status"] == {"pending": 3, "active": 1, "past_due": 1, "expired": 1}
    assert report["subs_active_with_key"] == 1
    assert report["subs_cancel_scheduled"] == 1
    assert report["subs_due_7d"] == 1
    assert report["subs_overdue"] == {"count": 1, "sub_ids": [sids["overdue"]]}
    assert report["subs_old_plan"] == 1
    assert report["subs_pending_no_key"] == {"rows": 2, "members_with_2plus": 1}
    assert report["entitlements_active"] == {"bundle": 1}
    assert report["ledger_today"]["approved"] == 1 and sum(report["ledger_today"].values()) == 1
    assert report["ledger_total"] == {"approved": 2, "declined": 1, "unknown": 1, "attempted": 0,
                                      "void": 0, "canceled": 0, "partial_canceled": 0}
    (open_row,) = report["ledger_open"]["rows"]
    assert report["ledger_open"]["count"] == 1
    assert open_row == {"order": br.mask_order(orders["unknown"]), "status": "unknown",
                        "attempted_at": (NOW - timedelta(days=2)).isoformat(), "last_checked_at": NOW.isoformat()}
    assert report["ledger_review"] == {"count": 1, "rows": [{
        "order": br.mask_order(orders["review"]), "status": "approved",
        "reasons": ["lookup_absent", "cancel_signal", "OTHER"]}]}
    assert report["ledger_open_over_24h"] == 1
    assert report["ATTENTION"] == 3
    code, output = run()
    assert output.splitlines()[-1] == "ATTENTION: 3"
    assert all(line.isascii() or "…" in line for line in output.splitlines())


def test_production_shape_gives_zeros(db, ro):
    uids = [_user(db, f"m{i}@example.invalid") for i in range(18)]
    for index in range(21):
        _sub(db, uids[index % 18], status="pending", key=None)
    db.commit()
    code, report = run_json()
    assert code == 0
    assert report["subs_by_status"] == {"pending": 21, "active": 0, "past_due": 0, "expired": 0}
    assert report["subs_pending_no_key"] == {"rows": 21, "members_with_2plus": 3}
    assert set(report["ledger_total"].values()) == {0}
    assert report["ledger_open"] == {"count": 0, "rows": []}
    assert report["ATTENTION"] == 0
    assert run()[1].splitlines()[-1] == "ATTENTION: 0"


def test_today_starts_at_kst_midnight(db, ro):
    uid = _user(db)
    sid = _sub(db, uid)
    midnight = datetime(2026, 12, 9, 0, 0, tzinfo=KST)
    _ledger(db, _order(sid, "20261208"), uid, sid, "declined", at=midnight - timedelta(seconds=1))
    _ledger(db, _order(sid, "20261209"), uid, sid, "declined", at=midnight)
    db.commit()
    report = run_json()[1]
    assert report["ledger_today"]["declined"] == 1
    assert report["ledger_total"]["declined"] == 2


def test_open_rows_over_24h(db, ro):
    uid = _user(db)
    sid = _sub(db, uid)
    _ledger(db, _order(sid, "20261201"), uid, sid, "attempted", at=NOW - timedelta(hours=25))
    _ledger(db, _order(sid, "20261202"), uid, sid, "attempted", at=NOW - timedelta(hours=23))
    db.commit()
    report = run_json()[1]
    assert report["ledger_open"]["count"] == 2 and report["ledger_open_over_24h"] == 1
    assert report["ATTENTION"] == 2


# ---------------------------------------------------------------- 대조


def _reconcile_case(db, toss, ledger_status, toss_result, **ledger_kwargs):
    uid = _user(db)
    sid = _sub(db, uid)
    order_id = _order(sid)
    _ledger(db, order_id, uid, sid, ledger_status, **ledger_kwargs)
    db.commit()
    toss["orders"][order_id] = toss_result(order_id) if callable(toss_result) else toss_result
    code, report = run_json("--reconcile")
    assert code == 0
    (row,) = report["rows"]
    assert toss["lookups"] == [order_id]
    return row, report


@pytest.mark.parametrize(("ledger_status", "toss_result", "kwargs", "toss_kind", "verdict"), [
    ("approved", lambda o: _payment(o), {}, "approved", "match"),
    ("approved", lambda o: _payment(o, "CANCELED", cancels=[10000]), {}, "canceled", "MISMATCH"),
    ("unknown", lambda o: _payment(o), {}, "approved", "MISMATCH"),
    ("attempted", None, {}, "absent", "match"),
    ("approved", lambda o: _payment(o, amount=15000), {}, "other", "MISMATCH"),
    ("canceled", lambda o: _payment(o, "CANCELED", cancels=[10000]), {"cancel_total": 10000}, "canceled", "match"),
    ("partial_canceled", lambda o: _payment(o, "PARTIAL_CANCELED", cancels=[3000]), {"cancel_total": 2000},
     "partial_canceled", "MISMATCH"),
])
def test_reconcile_verdicts(db, ro, toss, ledger_status, toss_result, kwargs, toss_kind, verdict):
    row, report = _reconcile_case(db, toss, ledger_status, toss_result, **kwargs)
    assert (row["ledger"], row["toss"], row["verdict"]) == (ledger_status, toss_kind, verdict)
    assert report["reconcile_mismatch"] == (1 if verdict == "MISMATCH" else 0)
    assert report["reconcile_unchecked"] == 0


def test_amount_mismatch_is_reported(db, ro, toss):
    row, _ = _reconcile_case(db, toss, "approved", lambda o: _payment(o, amount=15000))
    assert row["amount_match"] is False and row["verdict"] == "MISMATCH"


@pytest.mark.parametrize("failure", [
    TossApiError(500, '{"code":"FAILED_INTERNAL_SYSTEM_PROCESSING"}'),
    TossApiError(429, "not json"),
    RuntimeError("transport"),
])
def test_lookup_failure_is_unchecked_not_mismatch(db, ro, toss, failure):
    row, report = _reconcile_case(db, toss, "approved", failure)
    assert (row["toss"], row["verdict"]) == ("lookup_failed", "UNCHECKED")
    assert (report["reconcile_checked"], report["reconcile_mismatch"], report["reconcile_unchecked"]) == (1, 0, 1)


def test_other_order_echo_is_unchecked(db, ro, toss):
    row, _ = _reconcile_case(db, toss, "approved", lambda o: _payment("ch2-1-2-20261201"))
    assert (row["toss"], row["verdict"]) == ("lookup_failed", "UNCHECKED")


def test_reconcile_targets_and_days(db, ro, toss):
    uid = _user(db)
    sid = _sub(db, uid)
    recent, old, old_review, declined = (_order(sid, d) for d in ("20261201", "20261001", "20261002", "20261003"))
    _ledger(db, recent, uid, sid, "approved", at=NOW - timedelta(days=3))
    _ledger(db, old, uid, sid, "approved", at=NOW - timedelta(days=60))
    _ledger(db, old_review, uid, sid, "void", at=NOW - timedelta(days=60), review=True)
    _ledger(db, declined, uid, sid, "declined", at=NOW - timedelta(days=1))
    db.commit()
    for order_id in (recent, old):
        toss["orders"][order_id] = _payment(order_id)
    assert run_json("--reconcile")[1]["reconcile_checked"] == 2
    assert set(toss["lookups"]) == {recent, old_review}
    toss["lookups"].clear()
    assert run_json("--reconcile", "--days", "90")[1]["reconcile_checked"] == 3
    assert set(toss["lookups"]) == {recent, old, old_review}


def test_reconcile_sleeps_between_requests(db, ro, toss):
    _mixed(db)
    slept = []
    out = io.StringIO()
    assert br.main(["--reconcile", "--json"], now=NOW, sleep=slept.append, out=out) == 0
    checked = json.loads(out.getvalue())["reconcile_checked"]
    assert checked >= 2 and slept == [0.2] * (checked - 1)


def test_reconcile_without_toss_keys_is_refused(db, ro, monkeypatch, toss):
    monkeypatch.setattr(br, "toss_configured", lambda: False)
    code, output = run("--reconcile")
    assert code == 2 and output.strip() == "REFUSED: toss_unconfigured"
    assert toss["lookups"] == []


# ---------------------------------------------------------------- --since (대체 동작)


def test_since_fallback_lists_ledger_rows(db, ro, toss):
    uid = _user(db)
    sid = _sub(db, uid)
    before, after = _order(sid, "20261120"), _order(sid, "20261205")
    _ledger(db, before, uid, sid, "approved", at=NOW - timedelta(days=19), approved_at=NOW - timedelta(days=19))
    _ledger(db, after, uid, sid, "approved", at=NOW - timedelta(days=4), approved_at=NOW - timedelta(days=4))
    db.commit()
    code, output = run("--since", "2026-12-01T00:00:00+09:00")
    assert code == 0
    assert "MANUAL: toss_transaction_list_unavailable" in output
    assert "since_ledger_total: 1" in output
    assert br.mask_order(after) in output and br.mask_order(before) not in output
    report = run_json("--since", "2026-12-01T00:00:00+09:00")[1]
    assert report["rows"] == [{"order": br.mask_order(after), "status": "approved", "amount_krw": 10000,
                               "approved_at": (NOW - timedelta(days=4)).isoformat()}]
    assert toss["lookups"] == []


@pytest.mark.parametrize(("value", "reason"), [
    ("2026-12-01T00:00:00", "since_needs_timezone"),
    ("2026-12-31T00:00:00+09:00", "since_in_future"),
    ("yesterday", "since_invalid"),
])
def test_since_rejects_bad_times(ro, value, reason):
    code, output = run("--since", value)
    assert code == 2 and output.strip() == f"REFUSED: {reason}"


def test_days_only_with_reconcile(ro):
    assert run("--days", "3") == (2, "REFUSED: bad_days\n")


# ---------------------------------------------------------------- 실행 파일


def test_script_runs_with_ro_env_only(db, roles):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DATABASE_URL", "TOSS_", "CH2_BILLING"))}
    env["DATABASE_URL_PLATFORM_RO"] = roles["ro"]
    proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=BACKEND, env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.splitlines()[-1].startswith("ATTENTION: ")
    env.pop("DATABASE_URL_PLATFORM_RO")
    env["DATABASE_URL_PLATFORM"] = roles["rw"]
    proc = subprocess.run([sys.executable, str(SCRIPT), "--json"], cwd=BACKEND, env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 2 and json.loads(proc.stdout) == {"REFUSED": "ro_database_unconfigured"}


def test_settings_field_defaults_empty():
    from app.config import Settings

    assert Settings.model_fields["platform_ro_database_url"].default == ""
    assert Settings.model_fields["platform_ro_database_url"].validation_alias == "DATABASE_URL_PLATFORM_RO"
