"""PAY-P6A 결제 개시 뒤의 계정 삭제: stop(청구 끊기)·delete(삭제).

격리 PostgreSQL(CH2_TEST_PG_URL의 로컬 클러스터)에 ch2_platform_u5p6a_* DB를 새로 만들고
회원 DB 마이그레이션(048·048b~e·054·072·077·085)을 적용한다. 토스는 대역이다(없으면 건너뛴다).
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import io
import json
import re
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.platform import billing_report, free_delete, paid_delete as pd, toss_webhook
from app.platform import payment_ledger as pl
from app.platform import web_subscription as ws
from app.platform.auth_router import _get_or_create_oauth_user
from app.platform.billing_period import KST
from app.platform.toss_client import TossApiError
from test_fn006_billing import _local_platform_url
from test_platform_billing_report import RO_COLUMNS

BACKEND = Path(__file__).resolve().parents[1]
DB_DIR = BACKEND.parent / "db"
MIGRATIONS = (
    "048_ch2_platform.sql", "048b_board_support.sql", "048c_board_secret.sql", "048d_board_voice.sql",
    "048e_ops_events.sql", "054_fieldnote_ai_kind_quota.sql", "072_platform_toss_billing.sql",
    "077_platform_ai_allowances.sql", "085_platform_payment_ledger.sql",
)
SCRIPT = BACKEND / "scripts" / "platform_paid_delete.py"
REFUND_SCRIPT = BACKEND / "scripts" / "platform_billing_refund.py"
MODULE = BACKEND / "app" / "platform" / "paid_delete.py"

EMAIL = "secret-email-marker"
KEY = "SECRET-billing-key-marker"
CUSTOMER = "secret-customer-marker"
NICK = "secret-nick-marker"
BODY = "secret-post-body-marker"
PAYMENT_KEY = "SECRET-payment-key-marker"
TOSS_SECRET = "SECRET-toss-marker"
SIGNING = "p6a-test-signing-secret"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
TODAY = NOW.astimezone(KST).date()
OLD = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
TABLES = (
    "comments", "posts", "entitlements", "subscriptions", "ops_events", "ai_provider_calls",
    "ai_allowance_results", "ai_allowance_adjustments", "ai_allowance_requests", "ai_allowances",
    "ai_allowance_accounts", "payment_ledger", "users",
)


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load(SCRIPT, "platform_paid_delete_script")
refund_script = _load(REFUND_SCRIPT, "platform_billing_refund_script_p6a")


# ---------------------------------------------------------------- DB

@pytest.fixture(scope="module")
def platform():
    url = _local_platform_url()
    name = f"ch2_platform_u5p6a_{uuid.uuid4().hex[:12]}"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:  # noqa: BLE001
        admin.dispose()
        pytest.skip(type(exc).__name__)
    target = url.set(database=name)
    engine = create_engine(target)
    ro_name = f"p6a_ro_{uuid.uuid4().hex[:8]}"
    try:
        raw = engine.raw_connection()
        try:
            with raw.cursor() as cursor:
                for file in MIGRATIONS:
                    cursor.execute((DB_DIR / file).read_text(encoding="utf-8"))
            raw.commit()
        finally:
            raw.close()
        with admin.connect() as conn:
            conn.execute(text(f'CREATE ROLE "{ro_name}" LOGIN'))
            conn.execute(text(f'ALTER ROLE "{ro_name}" SET default_transaction_read_only = on'))
        with engine.begin() as conn:
            conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO "{ro_name}"'))
            conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{ro_name}"'))
            conn.execute(text(f'GRANT SELECT ON payment_ledger, entitlements TO "{ro_name}"'))
            conn.execute(text(f'GRANT SELECT ({RO_COLUMNS}) ON subscriptions TO "{ro_name}"'))
        yield {
            "engine": engine,
            "dsn": target.render_as_string(hide_password=False),
            "ro": target.set(username=ro_name, password=None).render_as_string(hide_password=False),
        }
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{ro_name}"'))
        admin.dispose()


@pytest.fixture
def engine(platform, monkeypatch, tmp_path):
    eng = platform["engine"]
    with eng.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
        conn.execute(text(
            "INSERT INTO users (id, email, provider, provider_sub, nickname) "
            "VALUES (900, 'deleted-user@invalid', 'deleted', 'ch2-deleted-user', '탈퇴한 사용자')"
        ))
    monkeypatch.setenv("U5_TEST_DATABASE_URL", platform["dsn"])
    monkeypatch.delenv("CH2_BILLING_RESUMED_AT", raising=False)
    monkeypatch.setattr(settings, "secret_key", SIGNING)
    monkeypatch.setattr(settings, "toss_client_key", "test-client")
    monkeypatch.setattr(settings, "toss_secret_key", TOSS_SECRET)
    monkeypatch.setattr(settings, "ch2_entitlement_mode", "v2")
    _billing(monkeypatch, "open")
    return eng


def _billing(monkeypatch, mode):
    if mode == "open":
        monkeypatch.setattr(settings, "ch2_billing_paused", False)
        monkeypatch.setattr(settings, "ch2_billing_resumed_at", "2026-01-01T00:00:00+09:00")
    else:
        monkeypatch.setattr(settings, "ch2_billing_paused", True)
        monkeypatch.setattr(settings, "ch2_billing_resumed_at", "")


@pytest.fixture
def machine(tmp_path):
    path = tmp_path / "machine-id"
    path.write_text("p6a-test-machine\n", encoding="utf-8")
    return path


class FakeToss:
    """토스 대역. delete는 키별 오류를 줄 수 있고, 부를 때마다 hook을 먼저 부른다."""

    def __init__(self):
        self.deleted: list[str] = []
        self.errors: dict[str, Exception] = {}
        self.hook = None
        self.charges: list[str] = []
        self.payment: object = None
        self.lookups = 0
        self.lookup_hook = None

    def delete(self, key):
        self.deleted.append(key)
        if self.hook:
            self.hook(key)
        error = self.errors.get(key)
        if error is not None:
            raise error

    def charge(self, *args, **kwargs):
        self.charges.append(kwargs.get("order_id", ""))
        raise AssertionError("charged")

    def lookup(self, order):
        self.lookups += 1
        if self.lookup_hook:
            self.lookup_hook(order)
        if isinstance(self.payment, Exception):
            raise self.payment
        if isinstance(self.payment, dict):
            return {"orderId": order, **self.payment}
        raise TossApiError(404, '{"code":"NOT_FOUND_PAYMENT"}')

    def refund(self, *amounts, total=10000):
        done = sum(amounts)
        self.payment = {
            "status": "CANCELED" if done == total else "PARTIAL_CANCELED",
            "totalAmount": total, "balanceAmount": total - done, "paymentKey": PAYMENT_KEY,
            "cancels": [
                {"cancelAmount": a, "cancelStatus": "DONE", "canceledAt": NOW.isoformat()} for a in amounts
            ],
        }


@pytest.fixture
def toss(monkeypatch):
    fake = FakeToss()
    monkeypatch.setattr(ws, "delete_billing_key", fake.delete)
    monkeypatch.setattr(ws, "charge_billing", fake.charge)
    monkeypatch.setattr(ws, "issue_billing_key", lambda *a, **k: pytest.fail("issued"))
    monkeypatch.setattr(ws, "get_payment_by_order", fake.lookup)
    monkeypatch.setattr(billing_report, "get_payment_by_order", fake.lookup)
    monkeypatch.setattr(toss_webhook, "get_payment_by_order", fake.lookup)
    return fake


def _secrets(engine) -> list[str]:
    with engine.connect() as conn:
        orders = conn.execute(text("SELECT order_id FROM payment_ledger")).scalars().all()
    return [EMAIL, KEY, CUSTOMER, NICK, BODY, PAYMENT_KEY, TOSS_SECRET, SIGNING, *orders]


@pytest.fixture
def cli(engine, toss, capfd, caplog):
    """스크립트를 부르고 (종료 코드, JSON). 부를 때마다 출력 꼴과 비밀값·전체 주문번호 누출을 본다."""
    caplog.set_level("DEBUG")

    def call(*argv):
        secrets = _secrets(engine)
        code = script.main([str(a) for a in argv])
        out, err = capfd.readouterr()
        assert out.endswith("\n") and out.count("\n") == 1, out
        body = json.loads(out)
        assert code == (0 if body["ok"] else 2)
        everything = (out + err + caplog.text).lower()
        for secret in secrets:
            assert secret.lower() not in everything, secret
        assert "traceback" not in everything
        return code, body

    return call


# ---------------------------------------------------------------- 자료

def _user(engine, uid, *, customer=False, role="member", provider="google"):
    with engine.begin() as conn:
        conn.execute(text(
            """
            INSERT INTO users (id, email, provider, provider_sub, nickname, role, toss_customer_key)
            VALUES (:id, :email, :provider, :sub, :nick, :role, :ck)
            """
        ), {"id": uid, "email": f"{EMAIL}-{uid}@example.invalid", "provider": provider, "sub": f"p6a-sub-{uid}",
            "nick": f"{NICK}-{uid}", "role": role, "ck": f"{CUSTOMER}-{uid}" if customer else None})
    return uid


def _sub(engine, uid, *, status="active", key=None, cancel=False, plan="ch2_monthly", source="web_toss",
         end=None, due=None, created=OLD):
    with engine.begin() as conn:
        return int(conn.execute(text(
            """
            INSERT INTO subscriptions (user_id, product, source, external_id, status, plan_id, created_at,
                                       current_period_end, next_billing_at, cancel_at_period_end, toss_billing_key)
            VALUES (:uid, 'bundle', :source, NULL, :status, :plan, :created, :end, :due, :cancel, :key)
            RETURNING id
            """
        ), {"uid": uid, "source": source, "status": status, "plan": plan, "created": created, "end": end,
            "due": due, "cancel": cancel, "key": key}).scalar())


def _order(sid, n=1):
    return f"ch2-{sid}-176732304512345{n}-20261201"


def _paid(engine, uid, sid, *, n=1, start=None, end=None, status="approved", cancel_total=0, review=False,
          amount=10000, fresh=False):
    """원장 한 줄(실제 기록 함수로). status가 attempted·unknown이면 승인 전 상태로 둔다."""
    order = _order(sid, n)
    start = start or NOW - timedelta(days=12)
    end = end or start + timedelta(days=30)
    with Session(engine) as db:
        pl.record_attempt(db, order_id=order, user_id=uid, subscription_id=sid, plan_id="ch2_monthly",
                          amount_krw=amount, kind="renewal", at=start, reason="lookup_absent", basis="lookup")
        if status not in ("attempted", "unknown"):
            pl.record_approved(db, order, at=start, basis="charge_response", payment_key=PAYMENT_KEY,
                               approved_at=start, period_start=start, period_end=end)
        db.commit()
    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE payment_ledger SET status=:s, cancel_total_krw=:c, review_needed=:r WHERE order_id=:o"
        ), {"s": status, "c": cancel_total, "r": review, "o": order})
        if status in ("attempted", "unknown") and not fresh:
            # 승인 호출이 끝난 지 오래된 열린 행(FIX1의 open_too_recent에 걸리지 않게)
            conn.execute(text(
                "UPDATE payment_ledger SET updated_at = attempted_at, "
                "last_checked_at = CASE WHEN last_checked_at IS NULL THEN NULL ELSE attempted_at END "
                "WHERE order_id=:o"
            ), {"o": order})
    return order


def _post(engine, uid, body=BODY):
    with engine.begin() as conn:
        return int(conn.execute(text(
            "INSERT INTO posts (user_id, product, category, title, body, is_secret) "
            "VALUES (:u, 'macro', 'question', 't', :b, TRUE) RETURNING id"
        ), {"u": uid, "b": body}).scalar())


def _job(engine, rid, uid, *, status="completed", created=None):
    period = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO ai_allowance_accounts (user_id) VALUES (:id) ON CONFLICT DO NOTHING"),
                     {"id": uid})
        conn.execute(text(
            """
            INSERT INTO ai_allowances (user_id, feature, period_start, period_end, limit_units, used, reserved, policy)
            VALUES (:id, 'macro_question', :s, :e, 10, 1, :r, 'test') ON CONFLICT DO NOTHING
            """
        ), {"id": uid, "s": period, "e": period + timedelta(days=31), "r": 1 if status == "reserved" else 0})
        conn.execute(text(
            """
            INSERT INTO ai_allowance_requests (id, user_id, key, fingerprint, feature, units, period_start, status,
                                               created_at)
            VALUES (:rid, :id, :key, 'fp', 'macro_question', 1, :s, :status, :created)
            """
        ), {"rid": rid, "id": uid, "key": f"job-{rid}", "s": period, "status": status,
            "created": created or NOW - timedelta(days=3)})


def _ent(engine, uid, sid=None):
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO entitlements (user_id, product, source_sub, expires_at) VALUES (:u, 'macro', :s, :e)"
        ), {"u": uid, "s": sid, "e": NOW + timedelta(days=18)})


def _rows(engine, table, where="", **params):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            text(f"SELECT * FROM {table} {where} ORDER BY 1"), params).mappings()]


def _all(engine):
    return {table: _rows(engine, table) for table in TABLES}


def _sub_row(engine, sid):
    rows = _rows(engine, "subscriptions", "WHERE id = :s", s=sid)
    return rows[0] if rows else None


def _fp(key):
    return hmac.new(SIGNING.encode(), key.encode(), hashlib.sha256).hexdigest()[:12]


def _args(uid, machine, receipt="R1", label="TESTLBL"):
    return ["--user", uid, "--receipt", receipt, "--label", label, "--machine-id-file", machine]


def _stop(cli, uid, machine):
    code, preview = cli("stop", *_args(uid, machine))
    assert code == 0 and preview["committed"] is False, preview
    if preview["reason"] == "nothing_to_stop":
        return preview, preview
    return preview, cli("stop", *_args(uid, machine), "--apply", "--confirm", preview["confirm"])[1]


def _delete_preview(cli, uid, machine, *flags):
    return cli("delete", *_args(uid, machine), *flags)[1]


def _delete(cli, uid, machine, *flags, preview=None):
    preview = preview or _delete_preview(cli, uid, machine, *flags)
    return cli("delete", *_args(uid, machine), *flags, "--post-fp", preview["post_fp"],
               "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])


def _refused(cli, engine, reason, *argv):
    before = _all(engine)
    code, body = cli(*argv)
    assert (code, body["ok"], body["committed"], body["reason"]) == (2, False, False, reason), body
    assert _all(engine) == before
    return body


def _gone(engine, uid):
    return not _rows(engine, "users", "WHERE id = :u", u=uid) and not _rows(
        engine, "subscriptions", "WHERE user_id = :u", u=uid)


# ---------------------------------------------------------------- 회원 유형

@pytest.mark.parametrize("billing", ["open", "paused"])
def test_free_member_stops_nothing_and_is_deleted(cli, engine, toss, machine, monkeypatch, billing):
    _billing(monkeypatch, billing)
    _user(engine, 10)
    _post(engine, 10)
    _job(engine, "req-10", 10)
    _ent(engine, 10)
    preview, applied = _stop(cli, 10, machine)
    assert (preview["reason"], preview["targets"], preview["toss_calls"], preview["confirm"]) == (
        "nothing_to_stop", [], 0, None)
    body = _delete_preview(cli, 10, machine)
    assert body["reason"] == "ready" and body["blocks"] == [] and body["refund_hint"] is None
    assert re.fullmatch(r"TEST 삭제 R1 10 TESTLBL ch2_platform_u5p6a_[0-9a-f]+ 결제[0-9a-f]{12}", body["confirm"])
    code, done = _delete(cli, 10, machine, preview=body)
    assert (code, done["reason"], done["committed"]) == (0, "deleted", True)
    assert done["removed"] == {"requests": 1, "posts": 1, "comments": 0, "entitlements": 1, "subscriptions": 0}
    assert all(v == 0 for v in done["counts"].values())
    assert _gone(engine, 10) and toss.deleted == []
    assert _rows(engine, "posts")[0]["user_id"] == 900


def test_old_u5_refuses_the_same_free_member_when_billing_is_open(engine, machine):
    _user(engine, 11)
    with engine.connect() as conn:
        board = free_delete.fingerprints(conn, 11)
        name = str(conn.execute(text("SELECT current_database()")).scalar())
    result = free_delete.delete_account(
        engine, user_id=11, receipt="R1", label="TEST", database_name=name,
        phrase=f"삭제 R1 11 TEST {name}", execute=False, post_fp=board["post_fp"],
        comment_fp=board["comment_fp"], machine_id_file=str(machine),
    )
    assert result["reason"] == "billing_not_paused"


def test_old_prepare_row_and_customer_key(cli, engine, toss, machine):
    _user(engine, 12, customer=True)
    sid = _sub(engine, 12, status="pending", plan="macro_monthly", due=None)
    body = _delete_preview(cli, 12, machine)
    assert body["blocks"] == ["subscription_live"]
    preview, stopped = _stop(cli, 12, machine)
    assert preview["targets"] == [{"sub": sid, "status": "pending", "cancel_at_period_end": False, "has_key": False}]
    assert preview["toss_calls"] == 0
    assert (stopped["reason"], stopped["canceled"], stopped["toss_calls"], stopped["results"]) == (
        "stopped", 1, 0, [{"sub": sid, "result": "none"}])
    code, done = _delete(cli, 12, machine)
    assert (code, done["reason"], done["removed"]["subscriptions"]) == (0, "deleted", 1)
    assert _gone(engine, 12) and toss.deleted == []


def test_customer_key_only_member_is_deleted_directly(cli, engine, toss, machine):
    _user(engine, 13, customer=True)
    assert _stop(cli, 13, machine)[0]["reason"] == "nothing_to_stop"
    code, done = _delete(cli, 13, machine)
    assert (code, done["reason"]) == (0, "deleted") and _gone(engine, 13)


@pytest.mark.parametrize("key_left", [True, False])
def test_history_only_member(cli, engine, toss, machine, key_left):
    _user(engine, 14, customer=True)
    old = _sub(engine, 14, status="expired", key=f"{KEY}-14" if key_left else None)
    failed = _sub(engine, 14, status="past_due")
    _paid(engine, 14, old, start=NOW - timedelta(days=70), end=NOW - timedelta(days=40))
    body = _delete_preview(cli, 14, machine)
    assert body["blocks"] == (["key_left"] if key_left else [])
    assert body["ledger"] == {"rows": 1, "by_status": {"approved": 1}, "cancel_total_krw": 0, "open": 0}
    assert body["this_period"] == [] and body["refund_hint"] is None
    preview, stopped = _stop(cli, 14, machine)
    if key_left:
        assert [t["sub"] for t in preview["targets"]] == [old] and preview["toss_calls"] == 1
        assert stopped["results"] == [{"sub": old, "result": "removed", "key_fp": _fp(f"{KEY}-14")}]
        assert toss.deleted == [f"{KEY}-14"] and stopped["canceled"] == 0
    else:
        assert preview["reason"] == "nothing_to_stop" and toss.deleted == []
    assert _sub_row(engine, failed)["toss_billing_key"] is None
    ledger = _rows(engine, "payment_ledger")
    code, done = _delete(cli, 14, machine)
    assert (code, done["reason"]) == (0, "deleted") and _gone(engine, 14)
    assert _rows(engine, "payment_ledger") == ledger


def test_paid_member_stop_partial_refund_then_delete(cli, engine, toss, machine, capfd):
    _user(engine, 15, customer=True)
    start = datetime.combine(TODAY - timedelta(days=12), datetime.min.time(), KST)
    end = start + timedelta(days=30)
    sid = _sub(engine, 15, key=f"{KEY}-15", end=end, due=end)
    order = _paid(engine, 15, sid, start=start, end=end)
    _ent(engine, 15, sid)
    refund_from = (end - timedelta(days=18)).date().isoformat()
    body = _delete_preview(cli, 15, machine, "--refund-from", refund_from)
    assert body["blocks"] == ["key_left", "subscription_live"]
    assert body["this_period"] == [{
        "order": f"ch2-{sid}-...-20261201", "paid_krw": 10000, "canceled_krw": 0,
        "period_start": start.isoformat(), "period_end": end.isoformat(),
    }]
    assert body["refund_hint"] == {"order": f"ch2-{sid}-...-20261201", "refund_from": refund_from,
                                   "days_total": 30, "days_left": 18, "hint_krw": 6000}
    _, stopped = _stop(cli, 15, machine)
    assert stopped["results"] == [{"sub": sid, "result": "removed", "key_fp": _fp(f"{KEY}-15")}]
    row = _sub_row(engine, sid)
    assert (row["cancel_at_period_end"], row["toss_billing_key"], row["status"]) == (True, None, "active")
    # T가 상점관리자에서 6,000원 부분 환불 → refund-apply
    toss.refund(6000)
    applied = _refund(capfd, "refund-apply", order)
    assert applied["ok"] and applied["committed"], applied
    body = _delete_preview(cli, 15, machine, "--refund-from", refund_from)
    assert body["blocks"] == [] and body["this_period"][0]["canceled_krw"] == 6000
    assert body["refund_hint"]["hint_krw"] == 4000
    ledger = _rows(engine, "payment_ledger")
    code, done = _delete(cli, 15, machine, "--refund-from", refund_from, preview=body)
    assert (code, done["reason"], done["removed"]["entitlements"]) == (0, "deleted", 1)
    assert _rows(engine, "payment_ledger") == ledger and _gone(engine, 15)


def _refund(capfd, *argv):
    """환불 스크립트를 미리보기 → 반영으로 돌린다. 반영 결과(또는 미리보기 거절)를 준다."""
    command, order, *flags = argv
    capfd.readouterr()
    refund_script.main([command, "--order", order, *flags])
    preview = json.loads(capfd.readouterr()[0])
    if not preview.get("ok") or "confirm" not in preview:
        return preview
    refund_script.main([command, "--order", order, *flags, "--apply", "--confirm", preview["confirm"]])
    return json.loads(capfd.readouterr()[0])


@pytest.mark.parametrize(("start", "end", "refund_from", "paid", "canceled", "expected"), [
    (date(2026, 11, 20), date(2026, 12, 20), date(2026, 12, 2), 10000, 0, (30, 18, 6000)),
    (date(2026, 11, 20), date(2026, 12, 20), date(2026, 12, 2), 10000, 5000, (30, 18, 5000)),
    (date(2026, 11, 20), date(2026, 12, 20), date(2026, 12, 2), 10000, 3000, (30, 18, 6000)),
    (date(2027, 1, 31), date(2027, 2, 28), date(2027, 2, 27), 10000, 0, (28, 1, 358)),
    (date(2028, 2, 1), date(2028, 3, 1), date(2028, 2, 15), 10000, 0, (29, 15, 5173)),
    (date(2028, 1, 31), date(2028, 2, 29), date(2028, 2, 29), 10000, 0, (29, 0, 0)),
    (date(2026, 11, 20), date(2026, 12, 20), date(2026, 11, 10), 10000, 2000, None),
])
def test_refund_hint_values(start, end, refund_from, paid, canceled, expected):
    row = {"order_id": "ch2-1-1767323045123451-20261201", "amount_krw": paid, "cancel_total_krw": canceled,
           "period_start": datetime.combine(start, datetime.min.time(), KST),
           "period_end": datetime.combine(end, datetime.min.time(), KST)}
    hint = pd.refund_hint(row, refund_from)
    if expected is None:
        assert hint is None
        return
    assert (hint["days_total"], hint["days_left"], hint["hint_krw"]) == expected
    assert hint["order"] == "ch2-1-...-20261201"


def test_this_period_only_counts_paid_rows_around_now():
    base = {"order_id": "x", "amount_krw": 10000, "cancel_total_krw": 0}
    inside = {**base, "status": "approved", "period_start": NOW - timedelta(days=1), "period_end": NOW + timedelta(days=1)}
    rows = [
        inside,
        {**inside, "status": "canceled"},
        {**inside, "status": "attempted"},
        {**base, "status": "approved", "period_start": NOW - timedelta(days=40), "period_end": NOW - timedelta(days=10)},
        {**base, "status": "partial_canceled", "period_start": NOW, "period_end": NOW + timedelta(days=30)},
    ]
    assert pd.this_period(rows, NOW) == [rows[0], rows[4]]
    assert pd.refund_hint(None, TODAY) is None


@pytest.mark.parametrize("kind", ["unknown", "attempted", "review"])
def test_open_ledger_refuses_and_leave_open_ledger_passes(cli, engine, toss, machine, kind):
    _user(engine, 16, customer=True)
    sid = _sub(engine, 16, status="expired")
    if kind == "review":
        _paid(engine, 16, sid, start=NOW - timedelta(days=70), end=NOW - timedelta(days=40), review=True)
    else:
        _paid(engine, 16, sid, status=kind)
    body = _delete_preview(cli, 16, machine)
    assert body["blocks"] == ["payment_open"] and body["ledger"]["open"] == 1
    _refused(cli, engine, "payment_open", "delete", *_args(16, machine), "--post-fp", body["post_fp"],
             "--comment-fp", body["comment_fp"], "--apply", "--confirm", body["confirm"])
    left = _delete_preview(cli, 16, machine, "--leave-open-ledger")
    assert left["blocks"] == [] and left["open_ledger_left"] == 1
    assert left["confirm"] == body["confirm"] + " 원장남김"
    # 붙이지 않은 문구로는 반영되지 않는다.
    _refused(cli, engine, "confirm_mismatch", "delete", *_args(16, machine), "--leave-open-ledger",
             "--post-fp", body["post_fp"], "--comment-fp", body["comment_fp"], "--apply", "--confirm", body["confirm"])
    ledger = _rows(engine, "payment_ledger")
    code, done = _delete(cli, 16, machine, "--leave-open-ledger", preview=left)
    assert (code, done["reason"], done["open_ledger_left"]) == (0, "deleted", 1)
    assert _rows(engine, "payment_ledger") == ledger


def test_leave_open_ledger_still_refuses_keys_and_live_subscriptions(cli, engine, toss, machine):
    _user(engine, 17, customer=True)
    sid = _sub(engine, 17, key=f"{KEY}-17", end=NOW + timedelta(days=5), due=NOW + timedelta(days=5))
    _paid(engine, 17, sid, status="unknown")
    body = _delete_preview(cli, 17, machine, "--leave-open-ledger")
    assert body["blocks"] == ["key_left", "subscription_live"]
    _refused(cli, engine, "key_left", "delete", *_args(17, machine), "--leave-open-ledger",
             "--post-fp", body["post_fp"], "--comment-fp", body["comment_fp"], "--apply", "--confirm", body["confirm"])


def test_foreign_subscription_refuses(cli, engine, toss, machine):
    _user(engine, 18)
    _sub(engine, 18, status="expired", source="play")
    assert _delete_preview(cli, 18, machine)["blocks"] == ["foreign_subscription"]
    preview, _ = _stop(cli, 18, machine)
    assert preview["reason"] == "nothing_to_stop"


# ---------------------------------------------------------------- stop

def test_cancel_is_committed_before_the_toss_call(cli, engine, toss, machine, platform):
    _user(engine, 20, customer=True)
    sid = _sub(engine, 20, key=f"{KEY}-20", end=NOW + timedelta(days=9), due=NOW + timedelta(days=9))
    seen = []
    other = create_engine(platform["dsn"])

    def look(_key):
        with other.connect() as conn:
            seen.append(conn.execute(text(
                "SELECT cancel_at_period_end, toss_billing_key IS NOT NULL FROM subscriptions WHERE id=:s"
            ), {"s": sid}).one())

    toss.hook = look
    try:
        _, stopped = _stop(cli, 20, machine)
    finally:
        other.dispose()
    assert seen == [(True, True)]
    assert stopped["ok"] and stopped["canceled"] == 1


@pytest.mark.parametrize(("error", "result"), [
    (TossApiError(400, '{"code":"INVALID_BILL_KEY_REQUEST"}'), {"result": "failed", "status": 400,
                                                                 "code": "INVALID_BILL_KEY_REQUEST"}),
    (TossApiError(500, "not json"), {"result": "failed", "status": 500, "code": "OTHER"}),
    (httpx.ReadTimeout("timed out"), {"result": "unknown", "type": "ReadTimeout"}),
    (httpx.ConnectError("reset"), {"result": "unknown", "type": "ConnectError"}),
])
def test_two_keys_one_fails(cli, engine, toss, machine, error, result):
    _user(engine, 21, customer=True)
    good = _sub(engine, 21, key=f"{KEY}-21a", end=NOW + timedelta(days=9), due=NOW + timedelta(days=9))
    bad = _sub(engine, 21, status="expired", key=f"{KEY}-21b")
    toss.errors[f"{KEY}-21b"] = error
    _, first = _stop(cli, 21, machine)
    assert (first["ok"], first["reason"], first["committed"]) == (False, "key_not_removed", True)
    assert first["results"] == [
        {"sub": good, "result": "removed", "key_fp": _fp(f"{KEY}-21a")}, {"sub": bad, **result}]
    assert toss.deleted == [f"{KEY}-21a", f"{KEY}-21b"]
    assert _sub_row(engine, good)["toss_billing_key"] is None
    assert _sub_row(engine, bad)["toss_billing_key"] == f"{KEY}-21b"
    assert _delete_preview(cli, 21, machine)["blocks"] == ["key_left"]
    # 다시 돌리면 남은 키만 부른다.
    preview, second = _stop(cli, 21, machine)
    assert preview["toss_calls"] == 1 and toss.deleted[2:] == [f"{KEY}-21b"]
    assert second["results"] == [{"sub": good, "result": "none"}, {"sub": bad, **result}]
    del toss.errors[f"{KEY}-21b"]
    _, third = _stop(cli, 21, machine)
    assert third["ok"] and third["reason"] == "stopped"
    assert third["results"] == [{"sub": good, "result": "none"},
                                {"sub": bad, "result": "removed", "key_fp": _fp(f"{KEY}-21b")}]
    assert toss.deleted[3:] == [f"{KEY}-21b"]


@pytest.mark.parametrize("retry_answer", ["error", "success"])
def test_clear_failed_and_the_next_run(cli, engine, toss, machine, monkeypatch, retry_answer):
    _user(engine, 22, customer=True)
    sid = _sub(engine, 22, status="expired", key=f"{KEY}-22")
    real = pd._step
    fail = {"on": True}

    def step(name):
        if name == "clear_key" and fail["on"]:
            raise RuntimeError("injected")
        real(name)

    monkeypatch.setattr(pd, "_step", step)
    _, first = _stop(cli, 22, machine)
    assert (first["ok"], first["reason"], first["results"]) == (
        False, "key_not_removed", [{"sub": sid, "result": "clear_failed"}])
    assert _sub_row(engine, sid)["toss_billing_key"] == f"{KEY}-22"
    fail["on"] = False
    if retry_answer == "error":
        # 토스에서 이미 지운 키를 다시 지우라고 하면 오류로 답한다고 본 경우(실제 응답은 P10에서 본다).
        toss.errors[f"{KEY}-22"] = TossApiError(404, '{"code":"NOT_FOUND_BILLING_KEY"}')
    _, second = _stop(cli, 22, machine)
    assert toss.deleted == [f"{KEY}-22", f"{KEY}-22"]
    if retry_answer == "error":
        assert second["results"] == [{"sub": sid, "result": "failed", "status": 404, "code": "NOT_FOUND_BILLING_KEY"}]
        assert _sub_row(engine, sid)["toss_billing_key"] == f"{KEY}-22"  # 운영자 수동 확인으로 넘어간다
    else:
        assert second["results"] == [{"sub": sid, "result": "removed", "key_fp": _fp(f"{KEY}-22")}]
        assert _sub_row(engine, sid)["toss_billing_key"] is None


def test_shared_key_is_deleted_once(cli, engine, toss, machine):
    _user(engine, 23, customer=True)
    a = _sub(engine, 23, key=f"{KEY}-23", end=NOW + timedelta(days=9), due=NOW + timedelta(days=9))
    b = _sub(engine, 23, status="expired", key=f"{KEY}-23")
    preview, stopped = _stop(cli, 23, machine)
    assert preview["toss_calls"] == 1 and toss.deleted == [f"{KEY}-23"]
    assert stopped["results"] == [{"sub": a, "result": "removed", "key_fp": _fp(f"{KEY}-23")},
                                  {"sub": b, "result": "removed", "key_fp": _fp(f"{KEY}-23")}]
    assert stopped["toss_calls"] == 1


def test_key_shared_with_another_member_is_refused(cli, engine, toss, machine):
    _user(engine, 24, customer=True)
    _user(engine, 25, customer=True)
    _sub(engine, 24, status="expired", key=f"{KEY}-shared")
    _sub(engine, 25, status="expired", key=f"{KEY}-shared")
    _refused(cli, engine, "key_shared", "stop", *_args(24, machine))
    assert toss.deleted == []


def test_stop_twice_calls_toss_once(cli, engine, toss, machine):
    _user(engine, 26, customer=True)
    sid = _sub(engine, 26, key=f"{KEY}-26", end=NOW + timedelta(days=9), due=NOW + timedelta(days=9))
    _, first = _stop(cli, 26, machine)
    preview, second = _stop(cli, 26, machine)
    assert preview["toss_calls"] == 0 and preview["targets"] == [
        {"sub": sid, "status": "active", "cancel_at_period_end": True, "has_key": False}]
    assert (second["ok"], second["canceled"], second["toss_calls"], second["results"]) == (
        True, 0, 0, [{"sub": sid, "result": "none"}])
    assert toss.deleted == [f"{KEY}-26"] and first["ok"]


def test_stop_phrase_changes_when_state_changes(cli, engine, toss, machine):
    _user(engine, 27, customer=True)
    sid = _sub(engine, 27, key=f"{KEY}-27", end=NOW + timedelta(days=9), due=NOW + timedelta(days=9))
    _, preview = cli("stop", *_args(27, machine))
    with engine.begin() as conn:
        conn.execute(text("UPDATE subscriptions SET cancel_at_period_end = TRUE WHERE id=:s"), {"s": sid})
    _refused(cli, engine, "state_changed", "stop", *_args(27, machine), "--apply", "--confirm", preview["confirm"])
    _refused(cli, engine, "confirm_mismatch", "stop", *_args(27, machine, receipt="R2"), "--apply", "--confirm",
             preview["confirm"])
    assert toss.deleted == []


def _hold(engine, sid):
    lock = ws._acquire_billing_lock(engine, sid)
    assert lock is not None
    return lock


def test_stop_is_busy_while_a_subscription_lock_is_held(cli, engine, toss, machine):
    _user(engine, 28, customer=True)
    a = _sub(engine, 28, status="expired", key=f"{KEY}-28a")
    b = _sub(engine, 28, key=f"{KEY}-28b", end=NOW + timedelta(days=9), due=NOW + timedelta(days=9))
    _, preview = cli("stop", *_args(28, machine))
    lock = _hold(engine, b)
    try:
        _refused(cli, engine, "busy", "stop", *_args(28, machine), "--apply", "--confirm", preview["confirm"])
    finally:
        ws._release_billing_lock(lock, b)
    # 잡았던 a의 잠금은 풀려 있다.
    again = _hold(engine, a)
    ws._release_billing_lock(again, a)
    assert toss.deleted == []


def test_stop_is_busy_while_the_member_row_is_locked(cli, engine, toss, machine, platform):
    _user(engine, 29, customer=True)
    _sub(engine, 29, key=f"{KEY}-29", end=NOW + timedelta(days=9), due=NOW + timedelta(days=9))
    _, preview = cli("stop", *_args(29, machine))
    other = create_engine(platform["dsn"])
    try:
        with other.connect() as conn:
            conn.execute(text("SELECT 1 FROM users WHERE id=29 FOR UPDATE"))
            _refused(cli, engine, "busy", "stop", *_args(29, machine), "--apply", "--confirm", preview["confirm"])
            conn.rollback()
    finally:
        other.dispose()


def _due_member(engine, uid, *, key=True):
    _user(engine, uid, customer=True)
    due = NOW - timedelta(hours=1)
    return _sub(engine, uid, key=f"{KEY}-{uid}" if key else None, end=due, due=due)


def test_stop_is_busy_while_renewal_holds_the_lock(cli, engine, toss, machine):
    sid = _due_member(engine, 30)
    _, preview = cli("stop", *_args(30, machine))
    seen = []

    def during(_order):
        seen.append(cli("stop", *_args(30, machine), "--apply", "--confirm", preview["confirm"])[1]["reason"])
        raise httpx.ConnectError("stop the renewal here")

    toss.lookup_hook = during
    with Session(engine) as db:
        assert ws._process_due(db, sid, NOW) == "unknown"
    assert seen == ["busy"] and toss.deleted == [] and toss.charges == []
    assert _sub_row(engine, sid)["cancel_at_period_end"] is False


def test_stop_is_busy_while_refund_apply_holds_the_lock(cli, engine, toss, machine, capfd):
    _user(engine, 31, customer=True)
    sid = _sub(engine, 31, key=f"{KEY}-31", end=NOW + timedelta(days=18), due=NOW + timedelta(days=18))
    order = _paid(engine, 31, sid)
    _, preview = cli("stop", *_args(31, machine))
    toss.refund(6000)
    seen = []
    state = {"armed": False}

    def during(_order):
        if state["armed"]:
            state["armed"] = False
            capfd.readouterr()
            script.main([str(a) for a in ("stop", *_args(31, machine), "--apply", "--confirm", preview["confirm"])])
            seen.append(json.loads(capfd.readouterr()[0])["reason"])

    capfd.readouterr()
    refund_script.main(["refund-apply", "--order", order])
    phrase = json.loads(capfd.readouterr()[0])["confirm"]
    toss.lookup_hook = during
    state["armed"] = True
    refund_script.main(["refund-apply", "--order", order, "--apply", "--confirm", phrase])
    assert json.loads(capfd.readouterr()[0])["ok"]
    assert seen == ["busy"] and toss.deleted == []


def test_stop_is_busy_while_the_cancel_webhook_holds_the_lock(cli, engine, toss, machine, monkeypatch):
    _user(engine, 32, customer=True)
    sid = _sub(engine, 32, key=f"{KEY}-32", end=NOW + timedelta(days=18), due=NOW + timedelta(days=18))
    order = _paid(engine, 32, sid)
    _, preview = cli("stop", *_args(32, machine))
    toss.refund(10000)
    seen = []
    real = pl.flag_cancel_signal

    def flag(*args, **kwargs):
        seen.append(cli("stop", *_args(32, machine), "--apply", "--confirm", preview["confirm"])[1]["reason"])
        return real(*args, **kwargs)

    monkeypatch.setattr(pl, "flag_cancel_signal", flag)
    with Session(engine) as db:
        assert toss_webhook.process_event(
            db, {"eventType": toss_webhook.PAYMENT_STATUS_CHANGED, "data": {"orderId": order}}, now=NOW
        ) == (200, "cancel_signal")
    assert seen == ["busy"] and toss.deleted == []


def test_renewal_skips_while_stop_holds_the_lock(cli, engine, toss, machine):
    sid = _due_member(engine, 33)
    results = []

    def during(_key):
        with Session(engine) as db:
            results.append(ws._process_due(db, sid, NOW))

    toss.hook = during
    _, stopped = _stop(cli, 33, machine)
    assert results == ["skipped"] and stopped["ok"] and toss.charges == [] and toss.lookups == 0


def test_after_stop_undo_renewal_and_period_end(cli, engine, toss, machine):
    _user(engine, 34, customer=True)
    end = NOW + timedelta(days=3)
    sid = _sub(engine, 34, key=f"{KEY}-34", end=end, due=end)
    _stop(cli, 34, machine)
    with Session(engine) as db:
        with pytest.raises(ValueError, match="billing_key_missing"):
            ws.set_cancel_at_period_end(db, 34, False)
    assert _sub_row(engine, sid)["cancel_at_period_end"] is True
    with Session(engine) as db:
        assert ws.renew_due_subscriptions(db, now=end + timedelta(hours=1)) == 0
    assert toss.charges == [] and toss.lookups == 0
    assert _sub_row(engine, sid)["status"] == "expired"


# ---------------------------------------------------------------- delete

def _ready_paid(engine, uid):
    """stop이 끝난 유료 회원(키 없음, 해지 예약, 이번 기간 승인)."""
    _user(engine, uid, customer=True)
    end = NOW + timedelta(days=18)
    sid = _sub(engine, uid, cancel=True, end=end, due=end)
    order = _paid(engine, uid, sid)
    _ent(engine, uid, sid)
    return sid, order


def _change_new_prepare(engine, uid, sid, order):
    _sub(engine, uid, status="pending", created=NOW)


def _change_new_ledger(engine, uid, sid, order):
    _paid(engine, uid, sid, n=2, start=NOW - timedelta(days=42), end=NOW - timedelta(days=12))


def _change_refund(engine, uid, sid, order):
    with engine.begin() as conn:
        conn.execute(text("UPDATE payment_ledger SET status='partial_canceled', cancel_total_krw=6000 "
                          "WHERE order_id=:o"), {"o": order})


def _change_webhook(engine, uid, sid, order):
    with Session(engine) as db:
        pl.flag_cancel_signal(db, order, at=NOW, basis="webhook", actor="test")
        db.commit()


@pytest.mark.parametrize("change", [_change_new_prepare, _change_new_ledger, _change_refund, _change_webhook])
def test_changes_after_preview_are_refused(cli, engine, toss, machine, change):
    sid, order = _ready_paid(engine, 40)
    preview = _delete_preview(cli, 40, machine)
    assert preview["blocks"] == []
    change(engine, 40, sid, order)
    _refused(cli, engine, "state_changed", "delete", *_args(40, machine), "--post-fp", preview["post_fp"],
             "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])


@pytest.mark.parametrize("where", ["entitlements_deleted", "subscriptions_deleted", "user_deleted"])
def test_failure_in_the_middle_rolls_everything_back(cli, engine, toss, machine, monkeypatch, where):
    _ready_paid(engine, 41)
    _post(engine, 41)
    _job(engine, "req-41", 41)
    preview = _delete_preview(cli, 41, machine)
    before = _all(engine)

    def step(name):
        if name == where:
            raise RuntimeError("injected")

    monkeypatch.setattr(pd, "_step", step)
    code, body = _delete(cli, 41, machine, preview=preview)
    assert (code, body["committed"], body["reason"]) == (2, False, "internal_error type=RuntimeError")
    assert _all(engine) == before


def test_ledger_and_other_members_are_untouched(cli, engine, toss, machine):
    sid, order = _ready_paid(engine, 42)
    _paid(engine, 42, sid, n=2, start=NOW - timedelta(days=42), end=NOW - timedelta(days=12))
    other_sid, _ = _ready_paid(engine, 43)
    with engine.begin() as conn:
        conn.execute(text("UPDATE subscriptions SET toss_billing_key=:k WHERE id=:s"),
                     {"k": f"{KEY}-43", "s": other_sid})
    def others():
        found = {t: _rows(engine, t, "WHERE user_id <> 42") for t in ("subscriptions", "entitlements", "payment_ledger")}
        return {**found, "users": _rows(engine, "users", "WHERE id <> 42")}

    before = others()
    mine = _rows(engine, "payment_ledger", "WHERE user_id = 42")
    code, done = _delete(cli, 42, machine)
    assert (code, done["reason"]) == (0, "deleted")
    assert others() == before
    assert _rows(engine, "payment_ledger", "WHERE user_id = 42") == mine and len(mine) == 2


def test_delete_is_busy_while_a_lock_is_held_and_renewal_skips_during_delete(cli, engine, toss, machine,
                                                                             monkeypatch):
    sid, _order = _ready_paid(engine, 44)
    preview = _delete_preview(cli, 44, machine)
    lock = _hold(engine, sid)
    try:
        _refused(cli, engine, "busy", "delete", *_args(44, machine), "--post-fp", preview["post_fp"],
                 "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])
    finally:
        ws._release_billing_lock(lock, sid)
    seen = []

    def step(name):
        if name == "entitlements_deleted":
            with Session(engine) as db:
                seen.append(ws._process_due(db, sid, NOW))
                seen.append(toss_webhook.process_event(
                    db, {"eventType": toss_webhook.PAYMENT_STATUS_CHANGED, "data": {"orderId": _order}}, now=NOW))

    toss.refund(10000)
    monkeypatch.setattr(pd, "_step", step)
    code, done = _delete(cli, 44, machine, preview=preview)
    assert (code, done["reason"]) == (0, "deleted")
    assert seen == ["skipped", (503, "busy")]


def test_delete_waits_out_the_member_lock_as_busy(cli, engine, toss, machine, platform):
    _ready_paid(engine, 45)
    preview = _delete_preview(cli, 45, machine)
    other = create_engine(platform["dsn"])
    try:
        with other.connect() as conn:
            conn.execute(text("SELECT 1 FROM users WHERE id=45 FOR UPDATE"))
            _refused(cli, engine, "busy", "delete", *_args(45, machine), "--post-fp", preview["post_fp"],
                     "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])
            conn.rollback()
    finally:
        other.dispose()


def test_concurrent_delete_and_renewal_threads_do_not_deadlock(cli, engine, toss, machine, monkeypatch):
    sid, order = _ready_paid(engine, 46)
    with engine.begin() as conn:
        conn.execute(text("UPDATE subscriptions SET next_billing_at = :d WHERE id=:s"),
                     {"d": NOW - timedelta(hours=1), "s": sid})
    preview = _delete_preview(cli, 46, machine)
    gate = threading.Event()
    results = {}

    def renewal():
        gate.wait(5)
        with Session(engine) as db:
            results["renewal"] = ws._process_due(db, sid, NOW)

    worker = threading.Thread(target=renewal)
    worker.start()
    real = pd._step

    def step(name):
        if name == "entitlements_deleted":
            gate.set()
            worker.join(10)
        real(name)

    monkeypatch.setattr(pd, "_step", step)
    code, done = _delete(cli, 46, machine, preview=preview)
    worker.join(10)
    assert not worker.is_alive()
    assert (code, done["reason"], results["renewal"]) == (0, "deleted", "skipped")


@pytest.mark.parametrize(("setup", "reason"), [
    ("used_today", "used_today"), ("in_progress", "in_progress"), ("admin", "refused_account"),
    ("email", "refused_account"), ("substitute", "substitute_account"), ("absent", "absent"),
    ("board", "board_mismatch"), ("no_substitute", "substitute_missing"),
])
def test_u5_reasons_are_the_same(cli, engine, toss, machine, monkeypatch, setup, reason):
    uid = 900 if setup == "substitute" else 50
    if setup not in ("substitute", "absent"):
        _user(engine, 50, role="admin" if setup == "admin" else "member",
              provider="email" if setup == "email" else "google")
    if setup == "used_today":
        _job(engine, "req-50", 50, created=NOW)
    if setup == "in_progress":
        _job(engine, "req-50", 50, status="reserved")
    if setup == "no_substitute":
        _post(engine, 50)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM users WHERE id=900"))
    preview = _delete_preview(cli, uid, machine)
    if setup == "board":
        _post(engine, 50)  # 미리보기 뒤 새 글 → 게시판 지문이 다르다
    else:
        assert preview["reason"] == reason
    _refused(cli, engine, reason, "delete", *_args(uid, machine), "--post-fp", preview["post_fp"],
             "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])
    # 결제를 일시정지하면 옛 U5도 같은 사유로 거절한다.
    _billing(monkeypatch, "paused")
    with engine.connect() as conn:
        name = str(conn.execute(text("SELECT current_database()")).scalar())
    old = free_delete.delete_account(
        engine, user_id=uid, receipt="R1", label="TEST", database_name=name, phrase=f"삭제 R1 {uid} TEST {name}",
        execute=False, post_fp=preview["post_fp"], comment_fp=preview["comment_fp"], machine_id_file=str(machine),
    )
    assert old["reason"] == reason


def test_same_end_state_as_u5_for_a_free_member(cli, engine, toss, machine, monkeypatch):
    """결제를 일시정지한 무료 회원: U5로 지운 뒤의 표 전부와 이 스크립트로 지운 뒤의 표 전부가 같다."""
    _billing(monkeypatch, "paused")

    def seed():
        with engine.begin() as conn:
            conn.execute(text(f"TRUNCATE TABLE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
            conn.execute(text(
                "INSERT INTO users (id, email, provider, provider_sub, nickname) "
                "VALUES (900, 'deleted-user@invalid', 'deleted', 'ch2-deleted-user', '탈퇴한 사용자')"
            ))
        _user(engine, 60)
        _user(engine, 61)
        pid = _post(engine, 60)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO comments (post_id, user_id, body) VALUES (:p, 60, 'c'), (:p, 61, 'd')"),
                         {"p": pid})
            conn.execute(text("INSERT INTO ops_events (product, event_name, visitor_id, user_id) "
                              "VALUES ('macro', 'page_view', 'v', 60)"))
        _job(engine, "req-60", 60)
        _job(engine, "req-61", 61)
        _ent(engine, 60)

    def snapshot():
        state = _all(engine)
        for rows in state.values():
            for row in rows:
                for column in ("created_at", "updated_at", "occurred_at"):
                    row.pop(column, None)
        return state

    seed()
    with engine.connect() as conn:
        board = free_delete.fingerprints(conn, 60)
        name = str(conn.execute(text("SELECT current_database()")).scalar())
    old = free_delete.delete_account(
        engine, user_id=60, receipt="R1", label="TEST", database_name=name, phrase=f"삭제 R1 60 TEST {name}",
        execute=True, post_fp=board["post_fp"], comment_fp=board["comment_fp"], machine_id_file=str(machine),
    )
    assert old["committed"] is True
    after_u5 = snapshot()
    seed()
    code, done = _delete(cli, 60, machine)
    assert (code, done["reason"]) == (0, "deleted")
    assert snapshot() == after_u5


def test_arguments_and_phrases(cli, engine, toss, machine, monkeypatch):
    _user(engine, 70)
    preview = _delete_preview(cli, 70, machine)
    for argv in (("--database-url=postgresql://x/y",), ("--database", "x")):
        code, body = cli("delete", *_args(70, machine), *argv)
        assert (code, body["reason"]) == (2, "destination_argument")
    assert cli("purge", *_args(70, machine))[1]["reason"] == "bad_arguments"
    assert cli("delete", *_args(70, machine, receipt="bad receipt"))[1]["reason"] == "bad_arguments"
    assert cli("stop", *_args(70, machine), "--leave-open-ledger")[1]["reason"] == "bad_arguments"
    assert cli("delete", *_args(70, machine), "--expect", f"1:{'0' * 12}")[1]["reason"] == "bad_arguments"
    assert cli("delete", *_args(70, machine), "--apply")[1]["reason"] == "confirm_required"
    assert cli("delete", *_args(70, machine), "--confirm", "x")[1]["reason"] == "bad_arguments"
    assert cli("delete", *_args(70, machine), "--refund-from", "2026-02-30")[1]["reason"] == "bad_arguments"
    no_test = preview["confirm"].removeprefix("TEST ")
    _refused(cli, engine, "test_phrase_required", "delete", *_args(70, machine), "--post-fp", preview["post_fp"],
             "--comment-fp", preview["comment_fp"], "--apply", "--confirm", no_test)
    _refused(cli, engine, "confirm_mismatch", "delete", *_args(70, machine, label="OTHER"), "--post-fp",
             preview["post_fp"], "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])
    missing = machine.parent / "nope"
    assert cli("delete", *_args(70, missing))[1]["reason"] == "machine_id_unreadable"
    monkeypatch.setattr(free_delete, "on_server", lambda: True)
    assert cli("delete", *_args(70, machine))[1]["reason"] == "test_url_on_server"


def test_preview_shows_and_server_id(cli, engine, toss, machine):
    _user(engine, 71)
    body = _delete_preview(cli, 71, machine)
    assert body["server_id"] == hashlib.sha256(machine.read_bytes()).hexdigest()[:12]
    assert body["database"].startswith("ch2_platform_u5p6a_") and body["user_id"] == 71


def test_fp_secret_is_required_for_key_removal(cli, engine, toss, machine, monkeypatch):
    _user(engine, 72, customer=True)
    _sub(engine, 72, status="expired", key=f"{KEY}-72")
    _, preview = cli("stop", *_args(72, machine))
    monkeypatch.setattr(settings, "secret_key", "change_me")
    _refused(cli, engine, "fp_secret_unset", "stop", *_args(72, machine), "--apply", "--confirm", preview["confirm"])
    assert toss.deleted == []
    assert pd.FP_SECRET_NAME == "SECRET_KEY"


def test_sources_never_write_the_ledger():
    pattern = re.compile(r"(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+payment_ledger", re.IGNORECASE)
    for path in (MODULE, SCRIPT):
        source = path.read_text(encoding="utf-8")
        assert not pattern.search(source), path
        assert "payment_ledger import" not in source and "record_" not in source


# ---------------------------------------------------------------- 삭제 뒤

def test_after_delete_other_paths(cli, engine, toss, machine, capfd, platform, monkeypatch):
    """범위 밖 모듈을 그대로 돌려 실제 결과를 적는다."""
    sid, order = _ready_paid(engine, 80)
    _, done = _delete(cli, 80, machine)
    assert done["reason"] == "deleted"
    found = {}
    # ① 취소 웹훅
    toss.refund(4000)
    with Session(engine) as db:
        found["webhook"] = toss_webhook.process_event(
            db, {"eventType": toss_webhook.PAYMENT_STATUS_CHANGED, "data": {"orderId": order}}, now=NOW)
    row = _rows(engine, "payment_ledger", "WHERE order_id = :o", o=order)[0]
    found["webhook_review"] = row["review_needed"]
    # ② refund-apply·review-off·attempt-settle
    found["refund-apply"] = _refund(capfd, "refund-apply", order)
    found["review-off"] = _refund(capfd, "review-off", order, "--why", "late-signal")
    found["attempt-settle"] = _refund(capfd, "attempt-settle", order)
    # ②' 다른 회원(지운 뒤 전액 환불): 접근 선택 없이, 그다음 --revoke로
    sid2, order2 = _ready_paid(engine, 81)
    _, done2 = _delete(cli, 81, machine)
    assert done2["reason"] == "deleted"
    toss.refund(10000)
    found["refund-full"] = _refund(capfd, "refund-apply", order2)
    found["refund-full-revoke"] = _refund(capfd, "refund-apply", order2, "--revoke")
    toss.refund(4000)
    # ③ 현황 스크립트
    monkeypatch.setattr(settings, "platform_ro_database_url", platform["ro"])
    monkeypatch.setattr(billing_report, "_resumed_at", lambda: "unset")
    out = io.StringIO()
    found["report"] = billing_report.main(["--json"], now=NOW, sleep=lambda _s: None, out=out)
    out2 = io.StringIO()
    found["report_since"] = billing_report.main(["--since", "2026-01-01T00:00:00+09:00", "--json"], now=NOW,
                                                sleep=lambda _s: None, out=out2)
    since = json.loads(out2.getvalue())
    # ④ 갱신
    with Session(engine) as db:
        found["renewal"] = ws.renew_due_subscriptions(db, now=NOW + timedelta(days=40))
    # ⑤ 같은 로그인 재가입
    with Session(engine) as db:
        new_id, _nick, _role = _get_or_create_oauth_user(
            db, provider="google", sub="p6a-sub-80", email=f"{EMAIL}-80@example.invalid", nickname_seed="seed")
    print("P6A_AFTER_DELETE", json.dumps({
        "webhook": found["webhook"], "webhook_review": found["webhook_review"],
        "refund-apply": {k: found["refund-apply"].get(k) for k in ("ok", "reason", "access", "committed")},
        "review-off": {k: found["review-off"].get(k) for k in ("ok", "reason", "committed")},
        "attempt-settle": {k: found["attempt-settle"].get(k) for k in ("ok", "reason", "committed")},
        "refund-full": {k: found["refund-full"].get(k) for k in ("ok", "reason", "access", "committed", "needs")},
        "refund-full-revoke": {k: found["refund-full-revoke"].get(k) for k in ("ok", "reason", "access", "committed")},
        "report": found["report"], "report_since": found["report_since"],
        "since_orders": [r.get("order") for r in since.get("rows", [])],
        "renewal": found["renewal"], "new_id": new_id,
    }, ensure_ascii=False))
    assert found["webhook"] == (200, "cancel_signal") and found["webhook_review"] is True
    # 부분 환불은 access keep(구독이 없어도 이용권 판단을 하지 않는다), 확인 표시는 refund-apply가 이미 껐다.
    assert found["refund-apply"]["ok"] and found["refund-apply"]["access"] == "keep"
    assert (found["review-off"]["ok"], found["review-off"]["reason"]) == (True, "not_flagged")
    assert found["attempt-settle"]["reason"] == "not_settleable"
    assert (found["refund-full"]["ok"], found["refund-full"]["access"]) == (True, "no_subscription")
    assert found["refund-full-revoke"]["reason"] == "access_choice_not_applicable"
    assert found["report"] == 0 and found["report_since"] == 0
    assert f"ch2-{sid}-...-20261201" in json.dumps(since)
    assert found["renewal"] == 0 and toss.charges == []
    assert new_id != 80
    assert _rows(engine, "payment_ledger", "WHERE user_id = :u", u=new_id) == []


# ---------------------------------------------------------------- 재적용

def _restored(engine, uid, keys):
    """복원된 회원: 키가 든 구독들(해지 예약 안 됨)."""
    _user(engine, uid, customer=True)
    end = NOW + timedelta(days=10)
    return [_sub(engine, uid, status="active" if i == 0 else "expired", key=k, end=end, due=end)
            for i, k in enumerate(keys)]


def test_reapply_with_matching_fingerprints(cli, engine, toss, machine, monkeypatch):
    _billing(monkeypatch, "paused")
    subs = _restored(engine, 90, [f"{KEY}-90a", f"{KEY}-90b"])
    expect = [f"{subs[0]}:{_fp(f'{KEY}-90a')}", f"{subs[1]}:{_fp(f'{KEY}-90b')}"]
    preview = _delete_preview(cli, 90, machine, "--reapply", "--expect", *expect)
    assert preview["blocks"] == [] and preview["confirm"].endswith(" 재적용")
    code, done = _delete(cli, 90, machine, "--reapply", "--expect", *expect, preview=preview)
    assert (code, done["reason"], done["removed"]["subscriptions"]) == (0, "deleted", 2)
    assert toss.deleted == [] and _gone(engine, 90)


def test_reapply_mismatch_and_missing_and_open_billing(cli, engine, toss, machine, monkeypatch):
    _billing(monkeypatch, "paused")
    subs = _restored(engine, 91, [f"{KEY}-91a", f"{KEY}-91b"])
    good = f"{subs[0]}:{_fp(f'{KEY}-91a')}"
    wrong = f"{subs[1]}:{_fp('another-key')}"
    for expect in ([good, wrong], [good]):
        preview = _delete_preview(cli, 91, machine, "--reapply", "--expect", *expect)
        assert preview["blocks"] == ["reapply_mismatch"]
        _refused(cli, engine, "reapply_mismatch", "delete", *_args(91, machine), "--reapply", "--expect", *expect,
                 "--post-fp", preview["post_fp"], "--comment-fp", preview["comment_fp"], "--apply", "--confirm",
                 preview["confirm"])
    assert _delete_preview(cli, 91, machine, "--reapply")["blocks"] == ["reapply_mismatch"]
    _billing(monkeypatch, "open")
    expect = [good, f"{subs[1]}:{_fp(f'{KEY}-91b')}"]
    preview = _delete_preview(cli, 91, machine, "--reapply", "--expect", *expect)
    assert preview["blocks"] == ["billing_not_paused"]
    _refused(cli, engine, "billing_not_paused", "delete", *_args(91, machine), "--reapply", "--expect", *expect,
             "--post-fp", preview["post_fp"], "--comment-fp", preview["comment_fp"], "--apply", "--confirm",
             preview["confirm"])
    assert toss.deleted == []


def test_reapply_without_expect_needs_no_keys(cli, engine, toss, machine, monkeypatch):
    _billing(monkeypatch, "paused")
    _user(engine, 92, customer=True)
    _sub(engine, 92, status="active", end=NOW + timedelta(days=4), due=NOW + timedelta(days=4))
    code, done = _delete(cli, 92, machine, "--reapply")
    assert (code, done["reason"]) == (0, "deleted") and toss.deleted == []


# ---------------------------------------------------------------- FIX1: release-stuck

def _stuck(engine, uid, rid, created):
    _job(engine, rid, uid, status="reserved", created=created)


def _release_args(uid, machine, started=None):
    started = started or (NOW - timedelta(hours=1)).isoformat()
    return [*_args(uid, machine), "--service-started-at", started]


@pytest.mark.parametrize("billing", ["open", "paused"])
def test_release_stuck_works_with_billing_open_or_paused(cli, engine, toss, machine, monkeypatch, capfd, billing):
    _billing(monkeypatch, billing)
    _user(engine, 100, customer=True)
    end = NOW + timedelta(days=9)
    sid = _sub(engine, 100, key=f"{KEY}-100", end=end, due=end)
    _paid(engine, 100, sid)
    _ent(engine, 100, sid)
    _stuck(engine, 100, "req-stuck-100", NOW - timedelta(days=2))
    assert "in_progress" in _delete_preview(cli, 100, machine)["blocks"]
    billing_rows = {t: _rows(engine, t) for t in ("subscriptions", "payment_ledger", "entitlements", "users")}
    code, preview = cli("release-stuck", *_release_args(100, machine))
    assert (code, preview["reason"], preview["count"], preview["committed"]) == (0, "ready", 1, False)
    assert re.fullmatch(r"TEST 예약풀기 R1 100 TESTLBL ch2_platform_u5p6a_[0-9a-f]+ 요청[0-9a-f]{12}", preview["confirm"])
    code, done = cli("release-stuck", *_release_args(100, machine), "--apply", "--confirm", preview["confirm"])
    assert (code, done["reason"], done["released"], done["committed"]) == (0, "released", 1, True)
    for body in (preview, done):
        assert "req-stuck" not in json.dumps(body)
    job = _rows(engine, "ai_allowance_requests", "WHERE id = 'req-stuck-100'")[0]
    assert (job["status"], job["error"]) == ("failed", "operator_recovered")
    assert _rows(engine, "ai_allowance_adjustments")[0]["request_id"] == "req-stuck-100"
    assert _rows(engine, "ai_allowances", "WHERE user_id = 100")[0]["reserved"] == 0
    assert "in_progress" not in _delete_preview(cli, 100, machine)["blocks"]
    assert {t: _rows(engine, t) for t in billing_rows} == billing_rows
    assert toss.deleted == [] and toss.charges == [] and toss.lookups == 0
    again = cli("release-stuck", *_release_args(100, machine))[1]
    assert (again["ok"], again["reason"], again["count"], again["confirm"]) == (True, "nothing_to_release", 0, None)


@pytest.mark.parametrize(("created", "started_ago"), [
    (timedelta(minutes=40), timedelta(hours=1)),   # 서비스 시작 뒤에 만든 예약
    (timedelta(minutes=10), timedelta(minutes=1)),  # 30분이 안 된 예약
])
def test_release_stuck_skips_live_or_young_reservations(cli, engine, toss, machine, created, started_ago):
    _user(engine, 101)
    _stuck(engine, 101, "req-young-101", NOW - created)
    before = _all(engine)
    code, body = cli("release-stuck", *_release_args(101, machine, (NOW - started_ago).isoformat()))
    assert (code, body["reason"], body["count"]) == (0, "nothing_to_release", 0)
    code, body = cli("release-stuck", *_release_args(101, machine, (NOW - started_ago).isoformat()), "--apply",
                     "--confirm", "TEST 예약풀기 R1 101 TESTLBL x 요청000000000000")
    assert body["reason"] == "nothing_to_release" and _all(engine) == before


def test_release_stuck_refuses_when_targets_change(cli, engine, toss, machine):
    _user(engine, 102)
    _stuck(engine, 102, "req-a-102", NOW - timedelta(days=2))
    preview = cli("release-stuck", *_release_args(102, machine))[1]
    _stuck(engine, 102, "req-b-102", NOW - timedelta(days=1))
    _refused(cli, engine, "state_changed", "release-stuck", *_release_args(102, machine), "--apply", "--confirm",
             preview["confirm"])
    _refused(cli, engine, "confirm_mismatch", "release-stuck", *_release_args(102, machine), "--apply", "--confirm",
             preview["confirm"].replace(" R1 ", " R2 "))


@pytest.mark.parametrize("started", ["garbage", "n/a"])
def test_release_stuck_needs_a_readable_start_time(cli, engine, toss, machine, started):
    _user(engine, 103)
    _stuck(engine, 103, "req-103", NOW - timedelta(days=2))
    _refused(cli, engine, "service_start_unreadable", "release-stuck", *_release_args(103, machine, started))


def test_release_stuck_arguments(cli, engine, toss, machine):
    _user(engine, 104)
    assert cli("release-stuck", *_release_args(104, machine), "--leave-open-ledger")[1]["reason"] == "bad_arguments"
    assert cli("delete", *_args(104, machine), "--service-started-at", "x")[1]["reason"] == "bad_arguments"
    assert cli("stop", *_args(104, machine), "--operator", "op")[1]["reason"] == "bad_arguments"
    assert cli("release-stuck", *_release_args(104, machine), "--reason", "bad;reason")[1]["reason"] == "bad_arguments"


def test_release_stuck_reuses_the_old_functions_only():
    source = MODULE.read_text(encoding="utf-8")
    body = source.split("def _release_stuck", 1)[1]
    assert "fd.stuck_requests(" in body and "release_abandoned(" in body
    assert "release_stuck(" not in body.replace("_release_stuck(", "")
    assert "subscriptions" not in body and "payment_ledger" not in body
    script_source = SCRIPT.read_text(encoding="utf-8")
    assert "read_service_start" in script_source and "u5_free_delete.py" in script_source


# ---------------------------------------------------------------- FIX1: open_too_recent

def _open_member(engine, uid):
    _user(engine, uid, customer=True)
    return _sub(engine, uid, status="expired")


def _touch(engine, order, **ago):
    sets = ", ".join(f"{column} = :{column}" for column in ago)
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE payment_ledger SET {sets} WHERE order_id = :o"),
                     {"o": order, **{c: NOW - v for c, v in ago.items()}})


@pytest.mark.parametrize(("minutes", "blocked"), [(5, True), (11, False)])
def test_leave_open_refuses_a_just_attempted_payment(cli, engine, toss, machine, minutes, blocked):
    sid = _open_member(engine, 110)
    order = _paid(engine, 110, sid, status="attempted", fresh=True)
    ago = timedelta(minutes=minutes)
    _touch(engine, order, attempted_at=ago, updated_at=ago)
    assert _delete_preview(cli, 110, machine)["blocks"] == ["payment_open"]
    preview = _delete_preview(cli, 110, machine, "--leave-open-ledger")
    if blocked:
        assert preview["blocks"] == ["open_too_recent"]
        _refused(cli, engine, "open_too_recent", "delete", *_args(110, machine), "--leave-open-ledger", "--post-fp",
                 preview["post_fp"], "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])
    else:
        assert preview["blocks"] == []
        code, done = _delete(cli, 110, machine, "--leave-open-ledger", preview=preview)
        assert (code, done["reason"]) == (0, "deleted")


def test_leave_open_refuses_an_old_attempt_next_to_a_just_checked_unknown(cli, engine, toss, machine):
    sid = _open_member(engine, 111)
    old = _paid(engine, 111, sid, status="attempted")
    recent = _paid(engine, 111, sid, n=2, status="unknown", fresh=True)
    day = timedelta(days=1)
    _touch(engine, old, attempted_at=day, updated_at=day)
    _touch(engine, recent, attempted_at=day, updated_at=day, last_checked_at=timedelta(minutes=2))
    preview = _delete_preview(cli, 111, machine, "--leave-open-ledger")
    assert preview["blocks"] == ["open_too_recent"]
    _touch(engine, recent, last_checked_at=timedelta(minutes=11))
    assert _delete_preview(cli, 111, machine, "--leave-open-ledger")["blocks"] == []


def test_open_too_recent_ignores_a_flagged_fresh_approval(cli, engine, toss, machine):
    sid = _open_member(engine, 112)
    order = _paid(engine, 112, sid, review=True, start=NOW - timedelta(minutes=1))
    _touch(engine, order, updated_at=timedelta(minutes=1))
    assert _delete_preview(cli, 112, machine)["blocks"] == ["payment_open"]
    preview = _delete_preview(cli, 112, machine, "--leave-open-ledger")
    assert preview["blocks"] == [] and preview["open_ledger_left"] == 1


def test_open_too_recent_rejudged_under_the_lock(cli, engine, toss, machine):
    sid = _open_member(engine, 113)
    order = _paid(engine, 113, sid, status="unknown")
    preview = _delete_preview(cli, 113, machine, "--leave-open-ledger")
    assert preview["blocks"] == []
    _touch(engine, order, last_checked_at=timedelta(seconds=10))  # 원장 요약(지문)은 그대로
    _refused(cli, engine, "open_too_recent", "delete", *_args(113, machine), "--leave-open-ledger", "--post-fp",
             preview["post_fp"], "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])


# ---------------------------------------------------------------- FIX1: 일할 참고값 경계

@pytest.mark.parametrize(("refund_from", "expected"), [
    (date(2026, 11, 19), None), (date(2026, 12, 21), None),
    (date(2026, 11, 20), (30, 30, 10000)), (date(2026, 12, 20), (30, 0, 0)),
])
def test_refund_hint_outside_the_period_is_null(refund_from, expected):
    row = {"order_id": "ch2-1-1767323045123451-20261201", "amount_krw": 10000, "cancel_total_krw": 0,
           "period_start": datetime.combine(date(2026, 11, 20), datetime.min.time(), KST),
           "period_end": datetime.combine(date(2026, 12, 20), datetime.min.time(), KST)}
    hint = pd.refund_hint(row, refund_from)
    if expected is None:
        assert hint is None
    else:
        assert (hint["days_total"], hint["days_left"], hint["hint_krw"]) == expected


def test_refund_hint_null_through_the_cli(cli, engine, toss, machine):
    _user(engine, 114, customer=True)
    start = datetime.combine(TODAY - timedelta(days=12), datetime.min.time(), KST)
    end = start + timedelta(days=30)
    sid = _sub(engine, 114, cancel=True, end=end, due=end)
    _paid(engine, 114, sid, start=start, end=end)
    before = (start - timedelta(days=1)).date().isoformat()
    body = _delete_preview(cli, 114, machine, "--refund-from", before)
    assert body["this_period"] and body["refund_hint"] is None


# ---------------------------------------------------------------- FIX1: 다른 회원의 이용권

def test_other_members_entitlement_pointing_at_the_subscription_refuses(cli, engine, toss, machine, monkeypatch):
    sid, _order = _ready_paid(engine, 21)
    _user(engine, 22)
    _ent(engine, 22, sid)
    before = _all(engine)
    preview = _delete_preview(cli, 21, machine)
    assert preview["blocks"] == ["foreign_entitlement"]
    _refused(cli, engine, "foreign_entitlement", "delete", *_args(21, machine), "--post-fp", preview["post_fp"],
             "--comment-fp", preview["comment_fp"], "--apply", "--confirm", preview["confirm"])
    # 판정을 지나쳐도(대상 확인 뒤 생긴 경우) 구독을 지우기 직전에 다시 막는다.
    real = pd._foreign_entitlements
    reached = {"remove": False}
    monkeypatch.setattr(pd, "_step", lambda name: reached.update(remove=reached["remove"] or name ==
                                                                  "entitlements_deleted"))
    monkeypatch.setattr(pd, "_foreign_entitlements", lambda conn, uid: real(conn, uid) if reached["remove"] else 0)
    code, body = _delete(cli, 21, machine)
    assert (code, body["reason"], body["committed"]) == (2, "count_mismatch", False)
    assert _all(engine) == before



# ---------------------------------------------------------------- FIX1: 절차 문장 확인(key_not_removed → refund-hold)

def test_key_not_removed_then_refund_hold_blocks_undo_and_renewal(cli, engine, toss, machine, capfd):
    _user(engine, 115, customer=True)
    end = NOW + timedelta(days=18)
    sid = _sub(engine, 115, key=f"{KEY}-115", end=end, due=end)
    order = _paid(engine, 115, sid)
    toss.errors[f"{KEY}-115"] = TossApiError(500, '{"code":"INTERNAL_ERROR"}')
    _, stopped = _stop(cli, 115, machine)
    assert stopped["reason"] == "key_not_removed"
    held = _refund(capfd, "refund-hold", order)
    assert held["ok"] and held["committed"], held
    with Session(engine) as db:
        with pytest.raises(ValueError, match="review_pending"):
            ws.set_cancel_at_period_end(db, 115, False)
    with engine.begin() as conn:
        conn.execute(text("UPDATE subscriptions SET next_billing_at = :d WHERE id = :s"),
                     {"d": NOW - timedelta(hours=1), "s": sid})
    with Session(engine) as db:
        assert ws.renew_due_subscriptions(db, now=NOW) == 0
    assert toss.charges == []
    assert _sub_row(engine, sid)["cancel_at_period_end"] is True
