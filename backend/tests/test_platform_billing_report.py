"""PAY-P5B 결제 현황 조회(읽기 전용). 로컬 임시 DB(test_fn006_billing의 platform) + 시험 역할 + 토스 대역."""

from __future__ import annotations

import ast
import io
import json
import logging
import os
import shutil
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
RESUMED_AT_READER = br._resumed_at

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
    names = {kind: f"p5b_{kind}_{tag}" for kind in ("ro", "rw", "users", "key", "ucol")}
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
                if kind == "ucol":
                    conn.execute(text(f'GRANT SELECT (email) ON users TO "{name}"'))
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
    # FIX2 자료 보강: 토스 Payment 객체처럼 잔액과 취소 완료 상태를 채운다(기대값은 그대로).
    body["balanceAmount"] = amount - sum(cancels or ())
    if cancels is not None:
        body["cancels"] = [{"cancelAmount": c, "cancelStatus": "DONE"} for c in cancels]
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
    # FIX1 I1: … → ...
    assert "ch2-" in joined and "-...-20261201" in joined and "foreign-order" in joined


def test_mask_order():
    # FIX1 I1: … → ...
    assert br.mask_order("ch2-12-1767323045000000-20261201") == "ch2-12-...-20261201"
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


def _reconcile_case(db, toss, ledger_status, toss_result, *, code=0, **ledger_kwargs):
    uid = _user(db)
    sid = _sub(db, uid)
    order_id = _order(sid)
    _ledger(db, order_id, uid, sid, ledger_status, **ledger_kwargs)
    db.commit()
    toss["orders"][order_id] = toss_result(order_id) if callable(toss_result) else toss_result
    exit_code, report = run_json("--reconcile")
    assert exit_code == code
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
    # FIX1 C5: 대상 1건이 전부 확인 실패면 종료 2(INCOMPLETE).
    row, report = _reconcile_case(db, toss, "approved", failure, code=2)
    assert report["INCOMPLETE"] == "all_unchecked"
    assert (row["toss"], row["verdict"]) == ("lookup_failed", "UNCHECKED")
    assert (report["reconcile_checked"], report["reconcile_mismatch"], report["reconcile_unchecked"]) == (1, 0, 1)


def test_other_order_echo_is_unchecked(db, ro, toss):
    # FIX1 C5: 대상 1건이 전부 확인 실패면 종료 2(INCOMPLETE).
    row, _ = _reconcile_case(db, toss, "approved", lambda o: _payment("ch2-1-2-20261201"), code=2)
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


# ================================================================ FIX1 (검수 1회차 보완)


@pytest.fixture(autouse=True)
def _restore_http_log_levels():
    saved = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)


def _state(monkeypatch, response):
    def lookup(_order_id):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(br, "get_payment_by_order", lookup)
    return br.toss_state("ch2-7-123-20261209")


ORDER7 = "ch2-7-123-20261209"
ROW7 = {"order_id": ORDER7, "status": "approved", "amount_krw": 10000, "cancel_total_krw": 0, "review_needed": False}


# ---- B1: 불완전한 응답은 match가 아니다


@pytest.mark.parametrize("echo", [{}, {"orderId": None}, {"orderId": ""}, {"orderId": "ch2-7-999-20261209"},
                                  {"orderId": 7}])
def test_fix1_b1_order_echo_must_be_the_same_nonempty_order(monkeypatch, echo):
    body = {"status": "DONE", "totalAmount": 10000, **echo}
    toss, payment = _state(monkeypatch, body)
    assert (toss, payment) == ("lookup_failed", None)
    assert br.judge(ROW7, toss, payment)["verdict"] == "UNCHECKED"


@pytest.mark.parametrize(("ledger", "changes", "verdict"), [
    # 정상 DONE + 취소 없음
    ("approved", {"cancels": None}, "match"),
    ("approved", {}, "match"),
    ("approved", {"cancels": []}, "match"),
    # DONE + 읽을 수 없는 cancels
    ("approved", {"cancels": {}}, "UNCHECKED"),
    ("approved", {"cancels": [{"cancelAmount": "10000", "cancelStatus": "DONE"}]}, "UNCHECKED"),
    ("approved", {"cancels": ["x"]}, "UNCHECKED"),
    # 취소인데 누계를 읽지 못함
    ("canceled", {"status": "CANCELED", "cancels": []}, "UNCHECKED"),
    ("canceled", {"status": "CANCELED", "cancels": [{"cancelAmount": 0, "cancelStatus": "DONE"}]}, "UNCHECKED"),
    ("canceled", {"status": "CANCELED", "cancels": None}, "UNCHECKED"),
    ("canceled", {"status": "CANCELED", "cancels": {}}, "UNCHECKED"),
    ("partial_canceled", {"status": "PARTIAL_CANCELED", "cancels": []}, "UNCHECKED"),
    # 취소를 원장이 모르면 누계와 상관없이 불일치
    ("approved", {"status": "CANCELED", "cancels": None}, "MISMATCH"),
    ("approved", {"status": "CANCELED", "cancels": [{"cancelAmount": 10000, "cancelStatus": "DONE"}]}, "MISMATCH"),
    # 취소 누계를 읽을 수 있으면 비교
    ("canceled", {"status": "CANCELED", "cancels": [{"cancelAmount": 10000, "cancelStatus": "DONE"}]}, "match"),
])
def test_fix1_b1_cancel_total_must_be_readable(monkeypatch, ledger, changes, verdict):
    # FIX2 자료 보강: 상태에 맞는 잔액(DONE 10000, CANCELED 0, PARTIAL_CANCELED 7000)을 채운다.
    balance = {"DONE": 10000, "CANCELED": 0, "PARTIAL_CANCELED": 7000}[changes.get("status", "DONE")]
    body = {"orderId": ORDER7, "status": "DONE", "totalAmount": 10000, "balanceAmount": balance, **changes}
    cancel_total = 10000 if ledger == "canceled" else 0
    toss, payment = _state(monkeypatch, body)
    assert br.judge({**ROW7, "status": ledger, "cancel_total_krw": cancel_total}, toss, payment)["verdict"] == verdict


def test_fix1_b1_missing_order_id_is_counted_in_attention(db, ro, toss):
    """Codex 독립 시험 재현(주문번호 없는 응답) → 새 기대값: UNCHECKED이고 ATTENTION에 잡힌다."""
    _, _, orders = _mixed(db)
    toss["orders"][orders["approved"]] = {"status": "DONE", "totalAmount": 10000}
    toss["orders"][orders["review"]] = _payment(orders["review"])
    code, report = run_json("--reconcile")
    assert code == 0
    by_toss = {row["order"]: (row["toss"], row["verdict"]) for row in report["rows"]}
    assert by_toss[br.mask_order(orders["approved"])] == ("lookup_failed", "UNCHECKED")
    assert report["ATTENTION"] >= 1 and report["reconcile_unchecked"] == 1


# ---- B2: HTTP 실패는 거래 없음이 아니다


@pytest.mark.parametrize(("error", "state"), [
    (TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}'), "absent"),
    (TossApiError(503, '{"code":"NOT_FOUND_PAYMENT"}'), "lookup_failed"),
    (TossApiError(500, '{"code":"NOT_FOUND_PAYMENT"}'), "lookup_failed"),
    (TossApiError(400, '{"code":"NOT_FOUND_PAYMENT"}'), "lookup_failed"),
    (TossApiError(404, '{"code":"OTHER_CODE"}'), "lookup_failed"),
    (TossApiError(404, "not json"), "lookup_failed"),
])
def test_fix1_b2_absent_only_for_404_not_found(monkeypatch, error, state):
    assert _state(monkeypatch, error) == (state, None)


def test_fix1_b2_unreadable_status_code_is_lookup_failed(monkeypatch):
    error = TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}')
    error.status_code = "404"
    assert _state(monkeypatch, error) == ("lookup_failed", None)


def test_fix1_b2_503_not_found_is_unchecked_and_in_attention(db, ro, toss):
    """Codex 독립 시험 재현(503 + 부재 코드, 주문번호 없는 응답) → 새 기대값."""
    _, _, orders = _mixed(db)
    toss["orders"][orders["unknown"]] = TossApiError(503, '{"code":"NOT_FOUND_PAYMENT","message":"AUDIT_BODY"}')
    toss["orders"][orders["approved"]] = {"status": "DONE", "totalAmount": 10000}
    toss["orders"][orders["review"]] = _payment(orders["review"])
    code, report = run_json("--reconcile")
    assert code == 0
    assert [row["toss"] for row in report["rows"]] == ["approved", "lookup_failed", "lookup_failed"]
    assert [row["verdict"] for row in report["rows"]] == ["match", "UNCHECKED", "UNCHECKED"]
    assert report["reconcile_unchecked"] == 2 and report["reconcile_review_needed"] == 1
    assert report["ATTENTION"] == 3
    assert "AUDIT_BODY" not in json.dumps(report)


# ---- B3: 아는 사유만


@pytest.mark.parametrize(("reason", "shown"), [
    ("cancel_signal", "cancel_signal"), ("approved_after_void", "approved_after_void"),
    ("grant_recovered", "grant_recovered"), ("approved", "approved"), ("lookup_absent", "lookup_absent"),
    ("lookup_approved", "lookup_approved"), ("lookup_declined", "lookup_declined"),
    ("lookup_unknown", "lookup_unknown"), ("transport_error", "transport_error"),
    ("unconfirmed_response", "unconfirmed_response"), ("absent_confirmed_cancel", "absent_confirmed_cancel"),
    ("grant_failed_conflict", "grant_failed"), ("grant_failed_policy_start", "grant_failed"),
    ("grant_failed_x", "grant_failed"),
    ("AUDIT_TOKEN_SHAPED_VALUE", "OTHER"), ("REJECT_CARD_PAYMENT", "OTHER"), ("http_503", "OTHER"),
    ("cancel_signal\n", "OTHER"), ("code\n", "OTHER"), ("한글", "OTHER"), (None, "OTHER"), (7, "OTHER"),
    ("grant_failed_", "OTHER"),
])
def test_fix1_b3_reasons(reason, shown):
    assert br._reason(reason) == shown


def test_fix1_b3_token_shaped_reason_is_not_printed(db, ro):
    """Codex 독립 시험 재현(토큰 모양 사유) → 새 기대값: 출력에 원문이 없고 OTHER."""
    _, _, orders = _mixed(db)
    db.execute(
        text("UPDATE payment_ledger SET history = CAST(:h AS jsonb) WHERE order_id = :oid"),
        {"h": json.dumps([{"reason": "AUDIT_TOKEN_SHAPED_VALUE"}, {"reason": "grant_failed_conflict"},
                          {"reason": "cancel_signal"}]), "oid": orders["review"]},
    )
    db.commit()
    for argv in ((), ("--json",)):
        assert "AUDIT_TOKEN_SHAPED_VALUE" not in run(*argv)[1]
    (row,) = run_json()[1]["ledger_review"]["rows"]
    assert row["reasons"] == ["OTHER", "grant_failed", "cancel_signal"]


# ---- C1


def test_fix1_c1_users_column_grant_is_too_wide(db, roles, monkeypatch, toss):
    monkeypatch.setattr(settings, "platform_ro_database_url", roles["ucol"])
    for argv in ((), ("--reconcile",), ("--since", "2026-12-01T00:00:00+09:00")):
        assert run(*argv) == (2, "REFUSED: role_too_wide\n")


# ---- C2


def test_fix1_c2_bad_argument_prints_no_raw_value(ro, capsys):
    out = io.StringIO()
    code = br.main(["--json", "--interval", "AUDIT_ARGUMENT"], now=NOW, out=out)
    captured = capsys.readouterr()
    assert code == 2 and json.loads(out.getvalue()) == {"REFUSED": "bad_arguments"}
    assert "AUDIT_ARGUMENT" not in captured.out + captured.err
    for argv in (["--nope=AUDIT_ARGUMENT"], ["--days", "AUDIT_ARGUMENT", "--reconcile"], ["--help"]):
        assert run(*argv) == (2, "REFUSED: bad_arguments\n")
    assert "AUDIT_ARGUMENT" not in "".join(capsys.readouterr())


def test_fix1_c2_unexpected_error_is_internal_error(db, ro, monkeypatch, capsys):
    def boom(conn, now):
        raise ValueError("AUDIT_SECRET_MESSAGE")
    monkeypatch.setattr(br, "collect_status", boom)
    for argv, expected in (((), "REFUSED: internal_error type=ValueError\n"),
                           (("--json",), '{"REFUSED": "internal_error type=ValueError"}\n')):
        assert run(*argv) == (2, expected)
    assert "AUDIT_SECRET_MESSAGE" not in "".join(capsys.readouterr())


def _script_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("DATABASE_URL", "TOSS_", "CH2_BILLING", "CH2_TEST", "U5_TEST"))}
    env.update(PYTHONDONTWRITEBYTECODE="1", **extra)
    return env


def test_fix1_c2_malformed_port_is_a_clean_refusal():
    env = _script_env(DATABASE_URL_PLATFORM_RO="postgresql://u:AUDIT_PASSWORD@127.0.0.1:AUDIT_PORT/postgres")
    proc = subprocess.run([sys.executable, str(SCRIPT), "--json"], cwd=BACKEND, env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 2 and proc.stderr == ""
    assert json.loads(proc.stdout)["REFUSED"].startswith(("internal_error type=", "db_error type="))
    assert "AUDIT_PORT" not in proc.stdout and "AUDIT_PASSWORD" not in proc.stdout


def test_fix1_c2_unreadable_env_file_is_a_clean_refusal(tmp_path):
    """Codex 독립 시험 재현(.env 해석 실패 → 종료 1·트레이스백) → 새 기대값: 종료 2, stderr 없음."""
    copy = tmp_path / "backend"
    for folder in ("app", "scripts"):
        shutil.copytree(BACKEND / folder, copy / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (copy / ".env").write_bytes(b"\xff\xfe AUDIT\n")
    for argv, check in ((["--json"], lambda o: json.loads(o)["REFUSED"]), ([], lambda o: o.strip()[9:])):
        proc = subprocess.run([sys.executable, str(copy / "scripts" / SCRIPT.name), *argv], cwd=tmp_path,
                              env=_script_env(), capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert proc.returncode == 2 and proc.stderr == "", proc.stderr
        assert check(proc.stdout).startswith("internal_error type=")


@pytest.mark.parametrize(("value", "shown"), [
    ("2026-12-09T03:10:00+09:00", "2026-12-09T03:10:00+09:00"),
    # FIX2 I2-F: 날짜만 있는 "2026-12-09"는 지시서 §2·시험 항목대로 invalid → test_fix2_i2f_* 로 옮겼다.
    ("2026-99-99", "invalid"), ("2026-12-09T25:00:00+09:00", "invalid"), ("not a stamp", "invalid"),
    ("2026-12-09T03:10:00+09:00\nX", "invalid"), ("", "unset"),
])
def test_fix1_c2_resumed_at_must_parse(monkeypatch, value, shown):
    monkeypatch.setenv("CH2_BILLING_RESUMED_AT", value)
    assert RESUMED_AT_READER() == shown


# ---- C3


def test_fix1_c3_http_info_logs_are_off_during_a_run(db, ro):
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.INFO)
    assert run()[0] == 0
    for name in ("httpx", "httpcore"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)


# ---- C4


def test_fix1_c4_unknown_values_collapse_to_other(db, ro):
    uid = _user(db)
    db.execute(
        text("INSERT INTO entitlements (user_id, product, active, expires_at) VALUES "
             "(:uid, 'MARKPRODUCTX', TRUE, NULL), (:uid, 'macro', TRUE, NULL)"),
        {"uid": uid},
    )
    db.commit()
    report = run_json()[1]
    assert report["entitlements_active"] == {"macro": 1, "other": 1}
    assert "MARKPRODUCTX" not in json.dumps(report)


def test_fix1_c4_counts_and_rows_use_known_values():
    rows = [("pending", 2), ("MARK_STATUS", 3), ("한글", 1), ("canceled", 1)]
    assert br._counts(rows, br.SUB_STATUSES, br.KNOWN_SUB_STATUSES) == {
        "pending": 2, "active": 0, "past_due": 0, "expired": 0, "other": 4, "canceled": 1}
    assert br._counts([("void", 1), ("MARK", 2)], br.LEDGER_STATUSES)["other"] == 2
    assert br.judge({**ROW7, "status": "MARK_STATUS"}, "approved", {"totalAmount": 10000})["ledger"] == "other"


# ---- C5


def test_fix1_c5_all_unchecked_is_incomplete(db, ro, toss):
    _, _, orders = _mixed(db)
    for order_id in orders.values():
        toss["orders"][order_id] = TimeoutError("AUDIT_TIMEOUT")
    code, output = run("--reconcile")
    assert code == 2
    lines = output.splitlines()
    assert lines[-2].startswith("ATTENTION: ") and lines[-1] == "INCOMPLETE: all_unchecked"
    code, report = run_json("--reconcile")
    assert code == 2 and report["INCOMPLETE"] == "all_unchecked"
    assert report["reconcile_checked"] == report["reconcile_unchecked"] == 3


def test_fix1_c5_review_needed_counts_in_attention(db, ro, toss):
    _, _, orders = _mixed(db)
    for order_id in (orders["approved"], orders["review"]):
        toss["orders"][order_id] = _payment(order_id)
    code, report = run_json("--reconcile")
    assert code == 0 and "INCOMPLETE" not in report
    review_row = next(row for row in report["rows"] if row["review_needed"])
    assert review_row["verdict"] == "match"
    assert report["reconcile_review_needed"] == 1
    assert report["ATTENTION"] == report["reconcile_mismatch"] + report["reconcile_unchecked"] + 1


def test_fix1_c5_empty_ledger_is_complete(db, ro, toss):
    code, report = run_json("--reconcile")
    assert code == 0 and report["reconcile_checked"] == 0 and report["ATTENTION"] == 0
    assert "INCOMPLETE" not in report


# ---- C6


def test_fix1_c6_privileges_are_checked_before_any_data_query(db, ro, toss, monkeypatch):
    from sqlalchemy import event

    statements: list[str] = []
    real = br.create_engine

    def recording(*args, **kwargs):
        engine = real(*args, **kwargs)
        event.listen(engine, "before_cursor_execute",
                     lambda conn, cursor, statement, *rest: statements.append(" ".join(statement.split())))
        return engine

    monkeypatch.setattr(br, "create_engine", recording)
    _mixed(db)
    for argv in ((), ("--reconcile",), ("--since", "2026-12-01T00:00:00+09:00")):
        statements.clear()
        run(*argv)
        data = [i for i, sql in enumerate(statements)
                if re.search(r"\bFROM (subscriptions|payment_ledger|entitlements)\b", sql)]
        checks = [i for i, sql in enumerate(statements)
                  if "default_transaction_read_only" in sql or "privilege(" in sql]
        assert len(checks) == 4 and data, statements
        assert max(checks) < statements.index("BEGIN READ ONLY") < min(data)


def test_fix1_c6_resumed_at_comes_from_env_file_in_another_cwd(db, ro, monkeypatch, tmp_path):
    from app import config

    env_file = tmp_path / "backend.env"
    env_file.write_text("CH2_BILLING_RESUMED_AT=2026-12-09T03:10:00+09:00\nOTHER=AUDIT_OTHER\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("CH2_BILLING_RESUMED_AT", raising=False)
    monkeypatch.setattr(config, "_ENV_FILE", env_file)
    monkeypatch.setattr(br, "_resumed_at", RESUMED_AT_READER)
    code, report = run_json()
    assert code == 0 and report["billing_resumed_at"] == "2026-12-09T03:10:00+09:00"
    assert "AUDIT_OTHER" not in json.dumps(report)


# ---- I1


def test_fix1_i1_mask_uses_ascii_digits_and_fullmatch():
    assert br.mask_order("ch2-12-123-20261209") == "ch2-12-...-20261209"
    for value in ("ch2-１２-123-20261209", "ch2-12-123-20261209\n", "xch2-12-123-20261209", "ch2-12-123-2026120"):
        assert br.mask_order(value) == "foreign-order"


def test_fix1_i1_every_output_is_ascii(db, ro, toss):
    uid, _, orders = _mixed(db)
    sid = _sub(db, uid)
    odd = "ch2-１２-123-20261209"
    _ledger(db, odd, uid, sid, "attempted", review=True, reasons=("한글 사유", "code\n"))
    db.execute(text("INSERT INTO entitlements (user_id, product, active) VALUES (:uid, '한글상품', TRUE)"),
               {"uid": uid})
    db.commit()
    for order_id in orders.values():
        toss["orders"][order_id] = _payment(order_id)
    for argv in ((), ("--reconcile",), ("--since", "2026-11-01T00:00:00+09:00")):
        for extra in ((), ("--json",)):
            output = run(*argv, *extra)[1]
            assert output.isascii(), (argv, extra)
            assert "１２" not in output


# ---- I2


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "NaN"])
def test_fix1_i2_interval_must_be_finite(ro, value):
    assert run("--reconcile", f"--interval={value}") == (2, "REFUSED: bad_interval\n")


def test_fix1_i1_json_escapes_non_ascii_even_if_a_value_slips_through():
    out = io.StringIO()
    br._emit({"x": "한글…"}, True, out)
    assert out.getvalue().isascii() and json.loads(out.getvalue()) == {"x": "한글…"}


# ================================================================ FIX2 (재검수 2회차 보완)


# ---- B1-F: 토스 응답이 스스로 앞뒤가 맞을 때만 match


def _probe_payment(order_id, status, balance, cancels, total=10000):
    return {"orderId": order_id, "status": status, "totalAmount": total, "balanceAmount": balance, "cancels": cancels}


def test_fix2_b1f_codex_four_cases_are_unchecked_and_in_attention(db, ro, toss):
    """Codex 독립 시험(test_fix1_audit.py) B1-F 재현 네 경우 → 새 기대값: 모두 UNCHECKED, ATTENTION에 잡힌다."""
    uid = _user(db)
    sid = _sub(db, uid)
    cases = {
        "probe-positive-negative": ("approved", 0, "DONE", 10000,
                                    [{"cancelAmount": 3000, "cancelStatus": "DONE"},
                                     {"cancelAmount": -3000, "cancelStatus": "DONE"}]),
        "probe-cancel-not-done": ("partial_canceled", 3000, "PARTIAL_CANCELED", 7000,
                                  [{"cancelAmount": 3000, "cancelStatus": "IN_PROGRESS"}]),
        "probe-balance": ("approved", 0, "DONE", 7000, []),
        "probe-full-paid": ("partial_canceled", 10000, "PARTIAL_CANCELED", 0,
                            [{"cancelAmount": 10000, "cancelStatus": "DONE"}]),
    }
    for index, (ledger, cancel_total, status, balance, cancels) in enumerate(cases.values()):
        order_id = _order(sid, f"2026120{index + 1}")
        _ledger(db, order_id, uid, sid, ledger, amount=10000, cancel_total=cancel_total)
        toss["orders"][order_id] = _probe_payment(order_id, status, balance, cancels)
    good = _order(sid, "20261208")
    _ledger(db, good, uid, sid, "approved")
    toss["orders"][good] = _payment(good)
    db.commit()
    code, report = run_json("--reconcile", "--interval", "0")
    assert code == 0 and "INCOMPLETE" not in report
    assert report["reconcile_checked"] == 5
    verdicts = sorted(row["verdict"] for row in report["rows"])
    assert verdicts == ["UNCHECKED"] * 4 + ["match"]
    assert report["reconcile_unchecked"] == 4 and report["ATTENTION"] >= 4


_B1F_BAD = [
    # 재검수 네 경우
    ("approved", 0, ("DONE", 10000, [{"cancelAmount": 3000, "cancelStatus": "DONE"},
                                     {"cancelAmount": -3000, "cancelStatus": "DONE"}])),
    ("partial_canceled", 3000, ("PARTIAL_CANCELED", 7000, [{"cancelAmount": 3000, "cancelStatus": "IN_PROGRESS"}])),
    ("approved", 0, ("DONE", 7000, [])),
    ("partial_canceled", 10000, ("PARTIAL_CANCELED", 0, [{"cancelAmount": 10000, "cancelStatus": "DONE"}])),
    # balanceAmount 없음·문자열·음수·총액 초과·불리언
    ("approved", 0, ("DONE", "MISSING", None)),
    ("approved", 0, ("DONE", "10000", None)),
    ("approved", 0, ("DONE", -1, None)),
    ("approved", 0, ("DONE", 10001, None)),
    ("canceled", 10000, ("CANCELED", False, [{"cancelAmount": 10000, "cancelStatus": "DONE"}])),
    # cancelStatus 없음·다른 값, cancelAmount 0·불리언
    ("canceled", 10000, ("CANCELED", 0, [{"cancelAmount": 10000}])),
    ("canceled", 10000, ("CANCELED", 0, [{"cancelAmount": 10000, "cancelStatus": "done"}])),
    ("partial_canceled", 0, ("PARTIAL_CANCELED", 10000, [{"cancelAmount": 0, "cancelStatus": "DONE"}])),
    ("approved", 0, ("DONE", 10000, [{"cancelAmount": True, "cancelStatus": "DONE"}])),
    # 잔액과 취소 합이 어긋남·상태별 규칙 위반
    ("canceled", 10000, ("CANCELED", 1000, [{"cancelAmount": 10000, "cancelStatus": "DONE"}])),
    ("canceled", 9000, ("CANCELED", 1000, [{"cancelAmount": 9000, "cancelStatus": "DONE"}])),
    ("partial_canceled", 3000, ("PARTIAL_CANCELED", 6000, [{"cancelAmount": 3000, "cancelStatus": "DONE"}])),
    ("approved", 0, ("DONE", 7000, [{"cancelAmount": 3000, "cancelStatus": "DONE"}])),
]


@pytest.mark.parametrize(("ledger", "cancel_total", "reply"), _B1F_BAD)
def test_fix2_b1f_inconsistent_reply_is_unchecked(monkeypatch, ledger, cancel_total, reply):
    status, balance, cancels = reply
    body = {"orderId": ORDER7, "status": status, "totalAmount": 10000, "cancels": cancels}
    if balance != "MISSING":
        body["balanceAmount"] = balance
    toss, payment = _state(monkeypatch, body)
    row = {**ROW7, "status": ledger, "cancel_total_krw": cancel_total}
    judged = br.judge(row, toss, payment)
    assert judged["cancel_match"] is None and judged["verdict"] == "UNCHECKED"


@pytest.mark.parametrize("total", [0, -10000, "10000", True, None])
def test_fix2_b1f_total_amount_must_be_a_positive_int(total):
    body = {"orderId": ORDER7, "status": "DONE", "totalAmount": total, "balanceAmount": 10000}
    assert br._toss_cancel_total(body) is None


def test_fix2_b1f_cancels_must_be_null_missing_or_list():
    base = {"orderId": ORDER7, "status": "DONE", "totalAmount": 10000, "balanceAmount": 10000}
    assert br._toss_cancel_total(base) == 0
    assert br._toss_cancel_total({**base, "cancels": None}) == 0
    assert br._toss_cancel_total({**base, "cancels": []}) == 0
    for bad in ({}, "x", 0, ["x"]):
        assert br._toss_cancel_total({**base, "cancels": bad}) is None


def test_fix2_b1f_mismatch_order_is_unchanged(monkeypatch):
    # 금액 다름·뜻밖의 토스 판정은 여전히 UNCHECKED보다 먼저 MISMATCH다.
    toss, payment = _state(monkeypatch, {"orderId": ORDER7, "status": "DONE", "totalAmount": 15000})
    assert br.judge(ROW7, toss, payment)["verdict"] == "MISMATCH"
    toss, payment = _state(monkeypatch, {"orderId": ORDER7, "status": "CANCELED", "totalAmount": 10000})
    assert br.judge(ROW7, toss, payment)["verdict"] == "MISMATCH"


def test_fix2_b1f_other_statuses_keep_fix1_behaviour():
    assert br._toss_cancel_total({"status": "ABORTED", "totalAmount": 10000}) == 0
    assert br._toss_cancel_total({"status": "ABORTED", "cancels": [{"cancelAmount": 5}]}) == 5
    assert br._toss_cancel_total({"status": "ABORTED", "cancels": {}}) is None


@pytest.mark.parametrize(("ledger_status", "reply", "kwargs"), [
    ("approved", lambda o: _probe_payment(o, "DONE", 10000, None), {}),
    ("approved", lambda o: _probe_payment(o, "DONE", 10000, []), {}),
    ("canceled", lambda o: _probe_payment(o, "CANCELED", 0, [{"cancelAmount": 4000, "cancelStatus": "DONE"},
                                                             {"cancelAmount": 6000, "cancelStatus": "DONE"}]),
     {"cancel_total": 10000}),
    ("partial_canceled", lambda o: _probe_payment(o, "PARTIAL_CANCELED", 7000,
                                                  [{"cancelAmount": 3000, "cancelStatus": "DONE"}]),
     {"cancel_total": 3000}),
])
def test_fix2_b1f_consistent_replies_still_match(db, ro, toss, ledger_status, reply, kwargs):
    row, report = _reconcile_case(db, toss, ledger_status, reply, **kwargs)
    assert (row["cancel_match"], row["verdict"]) == (True, "match")
    assert report["ATTENTION"] == 0


# ---- I2-F: 재개 시각은 시간대가 있을 때만


@pytest.mark.parametrize(("value", "shown"), [
    ("2026-12-09", "invalid"),
    ("20261209", "invalid"),
    ("2026-12-09T10:00:00", "invalid"),
    ("2026-12-09 10:00:00", "invalid"),
    ("2026-12-09T10:00:00+09:00", "2026-12-09T10:00:00+09:00"),
    ("2026-12-09T01:00:00Z", "2026-12-09T01:00:00Z"),
])
def test_fix2_i2f_resumed_at_needs_a_timezone(monkeypatch, value, shown):
    monkeypatch.setenv("CH2_BILLING_RESUMED_AT", value)
    assert RESUMED_AT_READER() == shown


# ---- C2-F: 출력 쓰기 실패


class _BrokenOut:
    """처음 ok번 쓰기는 받고, 그 뒤로는 매번 OSError."""

    def __init__(self, ok=0):
        self.ok = ok
        self.written = []
        self.attempts = 0

    def write(self, text):
        self.attempts += 1
        if self.attempts > self.ok:
            raise OSError(32, "AUDIT_BROKEN_PIPE")
        self.written.append(text)
        return len(text)

    def flush(self):
        if self.attempts >= self.ok:
            raise OSError(32, "AUDIT_BROKEN_PIPE")


@pytest.mark.parametrize("argv", [(), ("--json",), ("--nope",), ("--json", "--nope")])
def test_fix2_c2f_always_failing_out_ends_with_2_and_no_exception(db, ro, argv):
    out = _BrokenOut(ok=0)
    assert br.main(list(argv), now=NOW, sleep=lambda _s: None, out=out) == 2
    assert out.written == []


def test_fix2_c2f_partial_write_gets_no_second_document(db, ro, toss):
    _, _, orders = _mixed(db)
    out = _BrokenOut(ok=3)
    assert br.main([], now=NOW, sleep=lambda _s: None, out=out) == 2
    assert len(out.written) == 3 and not any("REFUSED" in part for part in out.written)
    out = _BrokenOut(ok=1)
    assert br.main(["--json"], now=NOW, sleep=lambda _s: None, out=out) == 2
    assert not any("REFUSED" in part for part in out.written)


def _load_script():
    import importlib.util

    spec = importlib.util.spec_from_file_location("p5b_script_fix2", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fix2_c2f_script_run_swallows_output_failures(monkeypatch):
    script = _load_script()
    monkeypatch.setattr(sys, "argv", ["platform_billing_report.py", "--json"])

    def raises_os_error(*_args, **_kwargs):
        raise OSError(32, "AUDIT_BROKEN_PIPE")
    monkeypatch.setattr(br, "main", raises_os_error)
    monkeypatch.setattr(sys, "stdout", _BrokenOut(ok=0))
    assert script.run() == 2

    # main은 끝났지만 마지막 flush가 실패
    monkeypatch.setattr(br, "main", lambda: 0)
    monkeypatch.setattr(sys, "stdout", _BrokenOut(ok=0))
    assert script.run() == 2

    # 정상
    monkeypatch.setattr(br, "main", lambda: 0)
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert script.run() == 0


def test_fix2_c2f_script_import_failure_with_broken_out_is_quiet(monkeypatch):
    script = _load_script()
    monkeypatch.setattr(sys, "argv", ["platform_billing_report.py"])
    monkeypatch.setitem(sys.modules, "app.platform.billing_report", None)  # import 실패를 만든다
    out = _BrokenOut(ok=0)
    monkeypatch.setattr(sys, "stdout", out)
    assert script.run() == 2 and out.written == []


class _HiccupOut(_BrokenOut):
    """ok번 받은 뒤 한 번만 OSError, 그 뒤로는 다시 받는다(재검수 C2-F 재현 대역)."""

    def write(self, text):
        self.attempts += 1
        if self.attempts == self.ok + 1:
            raise OSError(32, "AUDIT_BROKEN_PIPE")
        self.written.append(text)
        return len(text)

    def flush(self):
        pass


@pytest.mark.parametrize("argv", [(), ("--json",)])
def test_fix2_c2f_one_write_failure_gets_no_refusal_appended(db, ro, toss, argv):
    _mixed(db)
    out = _HiccupOut(ok=1)
    assert br.main(list(argv), now=NOW, sleep=lambda _s: None, out=out) == 2
    assert not any("REFUSED" in part for part in out.written)
    assert out.attempts == 2  # 실패 뒤로 아무것도 더 쓰지 않는다


def test_fix2_c2f_refusal_write_failure_does_not_escape(db, ro, monkeypatch):
    def boom(conn, now):
        raise ValueError("AUDIT_SECRET_MESSAGE")
    monkeypatch.setattr(br, "collect_status", boom)
    for argv in ((), ("--json",)):
        out = _BrokenOut(ok=0)
        assert br.main(list(argv), now=NOW, sleep=lambda _s: None, out=out) == 2
        assert out.written == []


# ================================================================ FIX3 (3회차 검수 보완: 출력 경로)


class _ShortOut:
    """처음 쓰기에서 앞 keep자만 받고 받은 글자 수를 돌려준다(예외 없음)."""

    def __init__(self, keep):
        self.keep = keep
        self.written = []
        self.attempts = 0

    def write(self, text):
        self.attempts += 1
        part = text[: self.keep]
        self.written.append(part)
        return len(part)

    def flush(self):
        pass


class _NoneOut:
    """쓴 글자 수 대신 None을 돌려주는 정상 스트림."""

    def __init__(self):
        self.buffer = io.StringIO()

    def write(self, text):
        self.buffer.write(text)
        return None

    def flush(self):
        pass


@pytest.mark.parametrize("keep", [0, 8])
@pytest.mark.parametrize("argv", [(), ("--json",)])
def test_fix3_c2_1_short_write_is_a_failure(db, ro, toss, keep, argv):
    _mixed(db)
    out = _ShortOut(keep)
    assert br.main(list(argv), now=NOW, sleep=lambda _s: None, out=out) == 2
    assert out.attempts == 1  # 그 뒤로 쓰기 시도가 없다
    assert not any("REFUSED" in part for part in out.written)


@pytest.mark.parametrize("argv", [(), ("--json",)])
def test_fix3_c2_1_none_returning_stream_is_a_success(db, ro, toss, argv):
    _mixed(db)
    out = _NoneOut()
    assert br.main(list(argv), now=NOW, sleep=lambda _s: None, out=out) == 0
    assert out.buffer.getvalue() == run(*argv)[1]


def _since_rows(db, count):
    uid = _user(db)
    sid = _sub(db, uid)
    for i in range(count):
        _ledger(db, f"ch2-{sid}-{100000 + i}-20261209", uid, sid, "attempted")
    db.commit()


def _late_reader_run(argv, env, *, delay=1.0):
    """비차단 쓰기 끝을 stdout으로 주고, 하위 프로세스가 파이프를 채운 뒤에 늦게 읽는다(Codex FIX2 재현)."""
    import threading
    import time

    read_end, write_end = os.pipe()
    os.set_blocking(write_end, False)
    chunks = []
    try:
        proc = subprocess.Popen(argv, cwd=BACKEND, env=env, stdout=write_end, stderr=subprocess.PIPE)
        os.close(write_end)
        write_end = None

        def reader(fd):
            time.sleep(delay)
            with os.fdopen(fd, "rb") as stream:
                chunks.append(stream.read())
        thread = threading.Thread(target=reader, args=(read_end,))
        thread.start()
        read_end = None
        _, err = proc.communicate(timeout=60)
        thread.join(timeout=60)
    finally:
        if write_end is not None:
            os.close(write_end)
        if read_end is not None:
            os.close(read_end)
    return proc.returncode, b"".join(chunks), err


@pytest.mark.skipif(not hasattr(os, "set_blocking"), reason="os.set_blocking 없음")
@pytest.mark.parametrize("unbuffered", [False, True])
def test_fix3_c2_1_nonblocking_pipe_with_late_reader(db, roles, unbuffered):
    """Codex test_fix2_nonblocking.py 재현 → 새 기대값: 종료 0이면 완전한 JSON, 불완전하면 종료 0이 아니다."""
    _since_rows(db, 250)
    env = _script_env(DATABASE_URL_PLATFORM_RO=roles["ro"])
    if unbuffered:
        env["PYTHONUNBUFFERED"] = "1"
    code, data, err = _late_reader_run(
        [sys.executable, str(SCRIPT), "--since", "2026-12-01T00:00:00+09:00", "--json"], env)
    try:
        rows = len(json.loads(data)["rows"])
    except (json.JSONDecodeError, KeyError, UnicodeDecodeError):
        rows = None
    if code == 0:
        assert rows == 250
    else:
        assert rows is None or code != 0
    # 이 플랫폼에서 차단 모드로 되돌릴 수 있으면 실제로 완전한 출력과 종료 0이어야 한다.
    assert (code, rows, err) == (0, 250, b"")


def test_fix3_c2_1_still_nonblocking_stdout_writes_nothing(monkeypatch):
    script = _load_script()
    monkeypatch.setattr(sys, "argv", ["platform_billing_report.py", "--json"])
    out = _BrokenOut(ok=10)
    out.fileno = lambda: 99
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(script.os, "get_blocking", lambda fd: False)

    def refuse_change(fd, flag):
        raise OSError("AUDIT_SET_BLOCKING")
    monkeypatch.setattr(script.os, "set_blocking", refuse_change)
    monkeypatch.setattr(script.os, "dup2", lambda *a: None)
    called = []
    monkeypatch.setattr(br, "main", lambda: called.append(1) or 0)
    assert script.run() == 2 and out.written == [] and called == []


def test_fix3_c2_1_blocking_check_falls_through_when_unknown(monkeypatch):
    script = _load_script()
    monkeypatch.setattr(sys, "argv", ["platform_billing_report.py"])
    monkeypatch.setattr(br, "main", lambda: 0)
    monkeypatch.setattr(sys, "stdout", io.StringIO())  # fileno 없음
    assert script.run() == 0

    def unsupported(fd):
        raise OSError(87, "AUDIT_UNSUPPORTED")  # Windows 파일·콘솔·NUL
    out = io.StringIO()
    out.fileno = lambda: 99
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(script.os, "get_blocking", unsupported)
    assert script.run() == 0


def test_fix3_c2_1_nonblocking_stdout_is_switched_to_blocking(monkeypatch):
    script = _load_script()
    state = {"blocking": False}
    monkeypatch.setattr(sys, "argv", ["platform_billing_report.py"])
    out = io.StringIO()
    out.fileno = lambda: 99
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(script.os, "get_blocking", lambda fd: state["blocking"])
    monkeypatch.setattr(script.os, "set_blocking", lambda fd, flag: state.update(blocking=flag))
    monkeypatch.setattr(br, "main", lambda: 0)
    assert script.run() == 0 and state["blocking"] is True


def test_fix3_c2_2_import_failure_with_closed_pipe_exits_2_quietly(tmp_path):
    copy = tmp_path / "backend"
    for folder in ("app", "scripts"):
        shutil.copytree(BACKEND / folder, copy / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (copy / ".env").write_bytes(b"\xff\xfe AUDIT\n")
    for argv in ([], ["--json"]):
        read_end, write_end = os.pipe()
        os.close(read_end)  # 받는 쪽을 먼저 닫는다
        try:
            proc = subprocess.run([sys.executable, str(copy / "scripts" / SCRIPT.name), *argv], cwd=tmp_path,
                                  env=_script_env(), stdout=write_end, stderr=subprocess.PIPE, timeout=60)
        finally:
            os.close(write_end)
        assert proc.returncode == 2 and proc.stderr == b"", proc.stderr


def test_fix3_normal_pipe_large_since_output_is_complete(db, roles):
    _since_rows(db, 250)
    env = _script_env(DATABASE_URL_PLATFORM_RO=roles["ro"])
    since = ("--since", "2026-12-01T00:00:00+09:00")
    proc = subprocess.run([sys.executable, str(SCRIPT), *since, "--json"], cwd=BACKEND, env=env,
                          capture_output=True, timeout=60)
    assert len(proc.stdout) > 8192 and proc.returncode == 0 and proc.stderr == b""
    assert len(json.loads(proc.stdout)["rows"]) == 250
    proc = subprocess.run([sys.executable, str(SCRIPT), *since], cwd=BACKEND, env=env,
                          capture_output=True, timeout=60)
    assert len(proc.stdout) > 8192 and proc.returncode == 0 and proc.stderr == b""
    lines = proc.stdout.decode("ascii").splitlines()
    assert sum(line.lstrip().startswith("order=") for line in lines) == 250
