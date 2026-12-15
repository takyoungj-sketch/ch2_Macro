"""PAY-S3D1 운영자 스크립트: 해지 예약 걸기(한 건·전체) · 남은 빌링키 지우기.

토스는 대역, DB는 test_fn006_billing의 로컬 임시 PostgreSQL을 쓴다(없으면 건너뛴다).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.platform import billing_refund as admin
from app.platform import free_delete
from app.platform import web_subscription as ws
from app.platform.toss_client import TossApiError
from test_fn006_billing import DUE, _sub
from test_fn006_billing import db, platform  # noqa: F401 - fixtures

BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND / "scripts" / "platform_billing_refund.py"
MODULE = BACKEND / "app" / "platform" / "billing_refund.py"
KEY = "SECRET-billing-key-marker"
EMAIL = "secret-email-marker"
CUSTOMER = "secret-customer-marker"
PHRASE = re.compile(r"TEST (BLOCK|BLOCK-ALL|DROP-KEY) sub=(ALL|[0-9]+) n=[0-9]+ fp=[0-9a-f]{12}")
KEYS = {"ok", "command", "committed", "reason", "targets", "will_change", "changed", "confirm", "count", "remaining"}
TARGET_KEYS = {"sub", "status", "cancel_at_period_end", "has_key", "next_billing_at"}


def _load_script():
    spec = importlib.util.spec_from_file_location("platform_billing_refund_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load_script()


# ---------------------------------------------------------------- 공통

class FakeDelete:
    def __init__(self):
        self.calls: list[str] = []
        self.hook = None

    def __call__(self, key):
        self.calls.append(key)
        if self.hook:
            self.hook(key)


@pytest.fixture
def toss(monkeypatch):
    fake = FakeDelete()
    monkeypatch.setattr(ws, "delete_billing_key", fake)
    monkeypatch.setattr(ws, "charge_billing", lambda *a, **k: pytest.fail("charged"))
    monkeypatch.setattr(ws, "issue_billing_key", lambda *a, **k: pytest.fail("issued"))
    monkeypatch.setattr(ws, "get_payment_by_order", lambda *a, **k: pytest.fail("looked up"))
    return fake


@pytest.fixture
def cli(db, platform, toss, monkeypatch, capfd, caplog):  # noqa: F811
    """스크립트를 부르고 (종료 코드, JSON)을 준다. 부를 때마다 출력 꼴과 비밀값 누출을 본다."""
    caplog.set_level("DEBUG")
    monkeypatch.setenv("U5_TEST_DATABASE_URL", platform["dsn"])
    monkeypatch.setattr(settings, "ch2_billing_paused", True)
    monkeypatch.setattr(settings, "toss_client_key", "test-client")
    monkeypatch.setattr(settings, "toss_secret_key", "SECRET-toss-marker")

    def call(*argv):
        code = script.main([str(arg) for arg in argv])
        out, err = capfd.readouterr()
        assert out.endswith("\n") and out.count("\n") == 1
        body = json.loads(out)
        assert set(body) <= KEYS
        assert all(set(target) == TARGET_KEYS for target in body.get("targets", []))
        assert code == (0 if body["ok"] else 2)
        everything = (out + err + caplog.text).lower()
        for secret in (KEY, EMAIL, CUSTOMER, "SECRET-toss-marker"):
            assert secret.lower() not in everything
        assert "traceback" not in everything
        return code, body

    return call


def _add(db, n=1, **kwargs):  # noqa: F811
    """회원 하나와 구독 하나. 회원 ID가 구독 ID와 겹치지 않게 100부터 쓴다."""
    user_id = db.execute(text(
        "INSERT INTO users (id, email, provider_sub, nickname, toss_customer_key) "
        "VALUES (:id, :email, :tag, :tag, :customer) RETURNING id"
    ), {"id": 100 + n, "email": f"{EMAIL}-{n}@example.invalid", "tag": f"s3d1-{n}", "customer": f"{CUSTOMER}-{n}"}).scalar()
    values = {"status": "active", "key": f"{KEY}-{n}", "ext": f"s3d1-{n}"}
    values.update(kwargs)
    source = values.pop("source", "web_toss")
    sub_id = _sub(db, user_id, **values)
    if source != "web_toss":
        _set(db, sub_id, "source = 'play'")
    db.commit()
    return sub_id


def _set(db, sub_id, change):  # noqa: F811
    db.execute(text(f"UPDATE subscriptions SET {change} WHERE id = :s"), {"s": sub_id})
    db.commit()


def _table(db, name="subscriptions"):  # noqa: F811
    rows = [dict(row) for row in db.execute(text(f"SELECT * FROM {name} ORDER BY id")).mappings()]
    db.rollback()
    return rows


def _confirm(cli, *argv):
    code, body = cli(*argv)
    assert code == 0, body
    return body["confirm"]


def _refused(cli, db, reason, *argv):  # noqa: F811
    before = _table(db)
    code, body = cli(*argv)
    assert (code, body["ok"], body["committed"], body["reason"]) == (2, False, False, reason)
    assert _table(db) == before


def _other_engine(platform):  # noqa: F811
    return create_engine(platform["dsn"], isolation_level="AUTOCOMMIT")


# ---------------------------------------------------------------- 미리보기

@pytest.mark.parametrize(("argv", "status", "head"), [
    (("block", "--sub", 1), "active", "TEST BLOCK sub=1 n=1 fp="),
    (("block-all",), "active", "TEST BLOCK-ALL sub=ALL n=1 fp="),
    (("drop-key", "--sub", 1), "expired", "TEST DROP-KEY sub=1 n=1 fp="),
])
def test_preview_changes_nothing_and_repeats_the_phrase(cli, db, toss, argv, status, head):  # noqa: F811
    assert _add(db, status=status) == 1
    before = _table(db)
    code, body = cli(*argv)
    assert (code, body["committed"], body["will_change"]) == (0, False, 1)
    assert PHRASE.fullmatch(body["confirm"]) and body["confirm"].startswith(head)
    assert body["targets"] == [{
        "sub": 1, "status": status, "cancel_at_period_end": False, "has_key": True,
        "next_billing_at": admin._iso(DUE),
    }]
    assert cli(*argv)[1] == body
    assert _table(db) == before and toss.calls == []


def test_reads_run_in_a_read_only_transaction(cli, db, monkeypatch):  # noqa: F811
    _add(db)
    seen = []
    real = admin._read

    def read(conn, *args):
        seen.append(conn.execute(text("SHOW transaction_read_only")).scalar())
        return real(conn, *args)

    monkeypatch.setattr(admin, "_read", read)
    cli("block", "--sub", 1)
    cli("block-all")
    cli("leftover-keys")
    assert seen == ["on", "on", "on"]


@pytest.mark.parametrize("change", [
    "status = 'pending'", "cancel_at_period_end = TRUE", "toss_billing_key = NULL",
    "next_billing_at = next_billing_at + interval '1 month'", "updated_at = updated_at + interval '1 microsecond'",
])
def test_fingerprint_covers_the_state(cli, db, change):  # noqa: F811
    _add(db)
    before = _confirm(cli, "block", "--sub", 1)
    _set(db, 1, change)
    assert _confirm(cli, "block", "--sub", 1)[-12:] != before[-12:]


def test_fingerprint_does_not_use_the_key_value(cli, db):  # noqa: F811
    _add(db)
    before = _confirm(cli, "block", "--sub", 1)
    _set(db, 1, "toss_billing_key = 'another-value'")
    assert _confirm(cli, "block", "--sub", 1) == before


# ---------------------------------------------------------------- block

def _only_canceled(before, after, changed):
    """changed의 해지 예약(과 updated_at)만 바뀌고 나머지 행·열은 그대로다."""
    assert len(before) == len(after)
    for old, new in zip(before, after):
        if old["id"] in changed:
            assert new["cancel_at_period_end"] is True and new["updated_at"] > old["updated_at"]
            old = {**old, "cancel_at_period_end": True, "updated_at": new["updated_at"]}
        assert new == old


@pytest.mark.parametrize("state", [{"status": "active"}, {"status": "pending"}, {"status": "active", "key": None}])
def test_block_sets_only_that_row(cli, db, state):  # noqa: F811
    target, _other = _add(db, 1, **state), _add(db, 2)
    phrase = _confirm(cli, "block", "--sub", target)
    before = _table(db)
    code, body = cli("block", "--sub", target, "--apply", "--confirm", phrase)
    assert (code, body["committed"], body["changed"]) == (0, True, 1)
    _only_canceled(before, _table(db), {target})
    _refused(cli, db, "state_changed", "block", "--sub", target, "--apply", "--confirm", phrase)


def test_block_already_canceled_is_a_clean_no_op(cli, db):  # noqa: F811
    sub_id = _add(db, cancel=True)
    before = _table(db)
    code, body = cli("block", "--sub", sub_id)
    assert (code, body["will_change"]) == (0, 0) and " n=0 " in body["confirm"]
    code, body = cli("block", "--sub", sub_id, "--apply", "--confirm", body["confirm"])
    assert (code, body["committed"], body["changed"]) == (0, False, 0)
    assert _table(db) == before


@pytest.mark.parametrize("state", [
    {"status": "pending", "key": None}, {"status": "pending", "key": ""}, {"status": "expired"},
    {"status": "past_due"}, {"status": "canceled"}, {"source": "play"},
])
def test_block_refuses_other_rows(cli, db, state):  # noqa: F811
    sub_id = _add(db, **state)
    _refused(cli, db, "not_blockable", "block", "--sub", sub_id)
    _refused(cli, db, "not_blockable", "block", "--sub", 999)


@pytest.mark.parametrize("change", [
    "cancel_at_period_end = TRUE, updated_at = now()",
    "next_billing_at = next_billing_at + interval '1 month', updated_at = now()",
    "status = 'expired', updated_at = now()", "status = 'pending'",
])
def test_block_refuses_a_row_changed_after_preview(cli, db, change):  # noqa: F811
    sub_id = _add(db)
    phrase = _confirm(cli, "block", "--sub", sub_id)
    _set(db, sub_id, change)
    _refused(cli, db, "state_changed", "block", "--sub", sub_id, "--apply", "--confirm", phrase)


def test_wrong_phrases_are_refused(cli, db):  # noqa: F811
    sub_id, other = _add(db, 1), _add(db, 2)
    phrase = _confirm(cli, "block", "--sub", sub_id)
    apply = ("block", "--sub", sub_id, "--apply")
    _refused(cli, db, "confirm_required", *apply)
    _refused(cli, db, "confirm_required", *apply, "--confirm", "")
    _refused(cli, db, "test_phrase_required", *apply, "--confirm", phrase.removeprefix("TEST "))
    for wrong in (phrase + " ", phrase.lower().replace("test", "TEST"), phrase[:-1], "TEST "):
        _refused(cli, db, "state_changed", *apply, "--confirm", wrong)
    _refused(cli, db, "state_changed", "block", "--sub", other, "--apply", "--confirm", phrase)
    _refused(cli, db, "bad_arguments", "block", "--sub", sub_id, "--confirm", phrase)


def test_block_waits_for_no_subscription_or_member_lock(cli, db, platform):  # noqa: F811
    sub_id = _add(db)
    phrase = _confirm(cli, "block", "--sub", sub_id)
    engine = _other_engine(platform)
    lock = ws._acquire_billing_lock(engine, sub_id)
    holder = create_engine(platform["dsn"]).connect()
    try:
        holder.execute(text("SELECT 1 FROM users FOR UPDATE"))
        assert cli("block", "--sub", sub_id, "--apply", "--confirm", phrase)[1]["changed"] == 1
    finally:
        holder.close()
        ws._release_billing_lock(lock, sub_id)
        engine.dispose()


def _between_read_and_update(monkeypatch, action):
    """반영의 다시 읽기(행 잠금)와 UPDATE 사이에 action(반영 연결)을 끼운다."""
    real = admin._reread

    def reread(conn, *args, **kwargs):
        rows = real(conn, *args, **kwargs)
        action(conn)
        return rows

    monkeypatch.setattr(admin, "_reread", reread)


@pytest.mark.parametrize("argv", [("block", "--sub", 1), ("block-all",)])
@pytest.mark.parametrize("change", ["cancel_at_period_end = TRUE", "status = 'expired'"])
def test_a_row_that_drops_out_before_the_update_rolls_everything_back(cli, db, monkeypatch, argv, change):  # noqa: F811
    """잠근 행은 다른 연결이 못 바꾸므로 반영 연결 안에서 바꿔 UPDATE 조건·건수 비교를 본다."""
    _add(db, 1), _add(db, 2)
    phrase = _confirm(cli, *argv)
    _between_read_and_update(
        monkeypatch, lambda conn: conn.execute(text(f"UPDATE subscriptions SET {change} WHERE id = 1")))
    _refused(cli, db, "state_changed", *argv, "--apply", "--confirm", phrase)


@pytest.mark.parametrize("argv", [("block", "--sub", 1), ("block-all",)])
def test_a_renewal_cannot_slip_in_before_the_update(cli, db, platform, monkeypatch, argv):  # noqa: F811
    """F1: 다시 읽은 뒤에는 다른 연결의 pending → active가 반영 커밋까지 막힌다."""
    _add(db, status="pending")
    phrase = _confirm(cli, *argv)
    engine = _other_engine(platform)
    seen, limits = [], []

    def renew():
        with engine.connect() as conn:
            seen.append(conn.execute(text(
                "UPDATE subscriptions SET status = 'active' WHERE id = 1 RETURNING cancel_at_period_end"
            )).scalar())

    thread = threading.Thread(target=renew, daemon=True)

    def act(conn):
        limits.append(conn.execute(text("SHOW lock_timeout")).scalar())
        thread.start()
        thread.join(0.5)
        assert thread.is_alive() and seen == []

    _between_read_and_update(monkeypatch, act)
    code, body = cli(*argv, "--apply", "--confirm", phrase)
    thread.join(10)
    engine.dispose()
    assert (code, body["committed"], body["changed"]) == (0, True, 1)
    assert seen == [True] and limits == ["3s"]
    row = _table(db)[0]
    assert (row["status"], row["cancel_at_period_end"]) == ("active", True)


@pytest.mark.parametrize("argv", [("block", "--sub", 1), ("block-all",)])
def test_a_renewal_after_preview_is_refused(cli, db, argv):  # noqa: F811
    _add(db, status="pending")
    phrase = _confirm(cli, *argv)
    _set(db, 1, "status = 'active'")
    _refused(cli, db, "state_changed", *argv, "--apply", "--confirm", phrase)


@pytest.mark.parametrize("argv", [("block", "--sub", 1), ("block-all",)])
def test_a_locked_row_is_busy_after_the_timeout(cli, db, platform, monkeypatch, argv):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, *argv)
    assert admin._LOCK_TIMEOUT == "3s"
    monkeypatch.setattr(admin, "_LOCK_TIMEOUT", "200ms")
    engine = create_engine(platform["dsn"])
    holder = engine.connect()
    holder.execute(text("SELECT 1 FROM subscriptions WHERE id = 1 FOR UPDATE"))
    timer = threading.Timer(3, holder.rollback)  # 상한이 없어도 시험이 멈추지 않게 풀어 준다
    timer.start()
    try:
        assert cli(*argv)[1]["confirm"] == phrase  # 미리보기는 행 잠금을 기다리지 않는다
        _refused(cli, db, "busy", *argv, "--apply", "--confirm", phrase)
        assert timer.is_alive()
    finally:
        timer.cancel()
        timer.join()
        holder.close()
        engine.dispose()
    assert cli(*argv, "--apply", "--confirm", phrase)[1]["changed"] == 1


@pytest.mark.parametrize("victim", ["block", "block-all"])
def test_a_deadlock_victim_is_busy(cli, db, platform, monkeypatch, victim):  # noqa: F811
    """FIX3: 단건이 행을 쥐고 멈춘 사이 일괄이 표를 잠그고 그 행을 기다린다. PostgreSQL이 한쪽을 끊는다.

    교착 검사는 기다리기 시작하고 1초(deadlock_timeout) 뒤 한 번 돈다. 고리가 생긴 뒤 검사한 쪽이 끊긴다.
    두 대기가 몇 ms 차이로 시작하면 어느 쪽이 먼저 검사할지 정해지지 않으므로 사이를 벌린다.
    """
    _add(db, 1), _add(db, 2)
    single, everything = _confirm(cli, "block", "--sub", 1), _confirm(cli, "block-all")
    monkeypatch.setattr(admin, "_LOCK_TIMEOUT", "20s")  # 잠금 상한이 아니라 교착으로 끊기게 한다
    engine = _other_engine(platform)
    results = {}
    thread = threading.Thread(
        target=lambda: results.update({"block-all": admin.run("block-all", apply=True, confirm=everything)}), daemon=True)

    def act(conn):
        if threading.current_thread() is thread:
            return
        pid = conn.execute(text("SELECT pg_backend_pid()")).scalar()
        thread.start()
        deadline = time.monotonic() + 10
        with engine.connect() as other:
            # 이 단건의 연결 때문에 기다리는 것은 일괄뿐이다
            while not other.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))"
            ), {"pid": pid}).scalar():
                assert time.monotonic() < deadline
                time.sleep(0.02)
        # block: 일괄의 교착 검사가 먼저 지나가게 한다. block-all: 일괄이 확실히 먼저 검사하게 한다
        time.sleep(1.5 if victim == "block" else 0.3)

    _between_read_and_update(monkeypatch, act)
    _code, results["block"] = cli("block", "--sub", 1, "--apply", "--confirm", single)
    thread.join(30)
    engine.dispose()
    winner = "block-all" if victim == "block" else "block"
    assert results[victim] == {"ok": False, "command": victim, "committed": False, "reason": "busy"}
    assert (results[winner]["ok"], results[winner]["committed"]) == (True, True)
    changed = {1, 2} if winner == "block-all" else {1}
    assert results[winner]["changed"] == len(changed)
    assert {row["id"] for row in _table(db) if row["cancel_at_period_end"]} == changed


@pytest.mark.parametrize("argv", [("block", "--sub", 1), ("block-all",)])
def test_a_lost_connection_is_not_busy(cli, db, platform, monkeypatch, argv):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, *argv)
    engine = _other_engine(platform)

    def act(conn):
        pid = conn.execute(text("SELECT pg_backend_pid()")).scalar()
        with engine.connect() as other:
            assert other.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}).scalar()

    _between_read_and_update(monkeypatch, act)
    _refused(cli, db, "internal_error type=OperationalError", *argv, "--apply", "--confirm", phrase)
    engine.dispose()


def test_a_deadlock_during_the_commit_stays_unknown(cli, db, monkeypatch):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, "block", "--sub", 1)

    class Deadlock(Exception):
        pgcode = "40P01"

    def commit(_conn):
        raise OperationalError("COMMIT", {}, Deadlock())

    monkeypatch.setattr(Connection, "commit", commit)
    code, body = cli("block", "--sub", 1, "--apply", "--confirm", phrase)
    assert (code, body["reason"], "committed" in body) == (2, "internal_error type=OperationalError", False)


# ---------------------------------------------------------------- block-all

@pytest.mark.parametrize("resumed", ["2026-06-01T00:00:00+09:00", "", "2026-06-01", "2999-01-01T00:00:00+09:00"])
def test_block_all_needs_the_pause(cli, db, monkeypatch, resumed):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, "block-all")
    monkeypatch.setattr(settings, "ch2_billing_paused", False)
    monkeypatch.setattr(settings, "ch2_billing_resumed_at", resumed)
    _refused(cli, db, "billing_not_paused", "block-all")
    _refused(cli, db, "billing_not_paused", "block-all", "--apply", "--confirm", phrase)
    assert cli("block", "--sub", 1)[0] == 0  # 한 건은 결제 문과 상관없다


def _mixed(db):  # noqa: F811
    targets = {_add(db, 1), _add(db, 2, status="pending")}
    _add(db, 3, key=None), _add(db, 4, cancel=True), _add(db, 5, status="expired")
    _add(db, 6, status="past_due"), _add(db, 7, status="pending", key=None), _add(db, 8, key="")
    _add(db, 9, source="play")
    return targets


def test_block_all_sets_exactly_the_open_rows_with_a_key(cli, db):  # noqa: F811
    targets = _mixed(db)
    code, body = cli("block-all")
    assert {row["sub"] for row in body["targets"]} == targets and body["will_change"] == 2
    before = _table(db)
    phrase = body["confirm"]
    code, body = cli("block-all", "--apply", "--confirm", phrase)
    assert (code, body["committed"], body["changed"], body["remaining"]) == (0, True, 2, 0)
    _only_canceled(before, _table(db), targets)
    _refused(cli, db, "state_changed", "block-all", "--apply", "--confirm", phrase)


@pytest.mark.parametrize("how", ["added", "left", "swapped"])
def test_block_all_refuses_a_changed_target_list(cli, db, how):  # noqa: F811
    _mixed(db)
    phrase = _confirm(cli, "block-all")
    if how in ("left", "swapped"):
        _set(db, 1, "cancel_at_period_end = TRUE")
    if how in ("added", "swapped"):
        _add(db, 10)
    _refused(cli, db, "state_changed", "block-all", "--apply", "--confirm", phrase)


def test_block_all_without_targets(cli, db):  # noqa: F811
    _add(db, cancel=True)
    before = _table(db)
    phrase = _confirm(cli, "block-all")
    assert " n=0 " in phrase
    code, body = cli("block-all", "--apply", "--confirm", phrase)
    assert (code, body["committed"], body["changed"], body["targets"], body["remaining"]) == (0, False, 0, [], 0)
    assert _table(db) == before


def _writes_are_free(platform):  # noqa: F811
    """다른 연결의 UPDATE가 기다리지 않고 된다(표 잠금과 1번 행 잠금이 풀려 있다)."""
    engine = create_engine(platform["dsn"])
    try:
        with engine.connect() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '500ms'"))
            return conn.execute(text("UPDATE subscriptions SET plan_id = plan_id WHERE id = 1")).rowcount == 1
    finally:
        engine.dispose()


def test_block_all_holds_every_writer_until_commit(cli, db, platform, monkeypatch):  # noqa: F811
    """FIX2: 문구 비교 뒤에는 키 저장도 새 행도 커밋까지 막힌다. 읽기는 막지 않는다."""
    _add(db, 1), _add(db, 2, status="pending", key=None), _add(db, 3, status="expired", key=None)
    phrase = _confirm(cli, "block-all")
    engine = _other_engine(platform)
    done, reads = [], []

    def write(name, sql):
        with engine.connect() as conn:
            conn.execute(text(sql))
            done.append(name)

    threads = [threading.Thread(target=write, args=args, daemon=True) for args in (
        ("save-key", f"UPDATE subscriptions SET toss_billing_key = '{KEY}-2' WHERE id = 2"),
        ("new-row", "INSERT INTO subscriptions (user_id, product, source, external_id, status, toss_billing_key) "
                    f"VALUES (103, 'bundle', 'web_toss', 's3d1-new', 'pending', '{KEY}-new')"),
    )]

    def act(conn):
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(0.5)
        assert all(thread.is_alive() for thread in threads) and done == []
        with engine.connect() as other:
            other.execute(text("SET lock_timeout = '500ms'"))
            reads.append(other.execute(text("SELECT count(*) FROM subscriptions WHERE status = 'active'")).scalar())

    _between_read_and_update(monkeypatch, act)
    _code, body = cli("block-all", "--apply", "--confirm", phrase)
    for thread in threads:
        thread.join(10)
    engine.dispose()
    assert (body["committed"], body["changed"], [row["sub"] for row in body["targets"]]) == (True, 1, [1])
    # 막혔던 쓰기가 다시 세기보다 먼저 끝났는지에 따라 달라진다.
    assert body["ok"] is (body["remaining"] == 0) and body["remaining"] <= 2
    assert sorted(done) == ["new-row", "save-key"] and reads == [1]
    assert [row["cancel_at_period_end"] for row in _table(db)] == [True, False, False, False]
    assert cli("block-all")[1]["will_change"] == 2  # 다음 미리보기에는 나온다


def test_an_open_write_makes_only_block_all_busy(cli, db, platform, monkeypatch):  # noqa: F811
    _add(db, 1), _add(db, 2, status="expired")
    everything, single = _confirm(cli, "block-all"), _confirm(cli, "block", "--sub", 1)
    monkeypatch.setattr(admin, "_LOCK_TIMEOUT", "200ms")
    engine = create_engine(platform["dsn"])
    holder = engine.connect()
    holder.execute(text("UPDATE subscriptions SET plan_id = plan_id WHERE id = 2"))  # 대상이 아닌 행
    timer = threading.Timer(3, holder.rollback)  # 상한이 없어도 시험이 멈추지 않게 풀어 준다
    timer.start()
    try:
        _refused(cli, db, "busy", "block-all", "--apply", "--confirm", everything)
        assert _writes_are_free(platform)
        assert cli("block", "--sub", 1, "--apply", "--confirm", single)[1]["changed"] == 1
        assert timer.is_alive()
    finally:
        timer.cancel()
        timer.join()
        holder.close()
        engine.dispose()


def test_block_all_leaves_no_lock_behind(cli, db, platform, monkeypatch):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, "block-all")
    free = []
    real = admin._count_remaining
    monkeypatch.setattr(admin, "_count_remaining", lambda engine: free.append(_writes_are_free(platform)) or real(engine))
    _refused(cli, db, "state_changed", "block-all", "--apply", "--confirm", phrase[:-1])
    assert _writes_are_free(platform) and free == []
    assert cli("block-all", "--apply", "--confirm", phrase)[1]["ok"] is True
    assert cli("block-all", "--apply", "--confirm", _confirm(cli, "block-all"))[1]["changed"] == 0
    assert free == [True, True] and _writes_are_free(platform)


@pytest.mark.parametrize("first", [False, True])
def test_targets_that_appear_after_the_commit_are_reported(cli, db, monkeypatch, first):  # noqa: F811
    """first: 처음부터 바꿀 것이 없던 경우(n=0). 이때는 반영한 것이 없어 committed가 거짓이다."""
    _add(db, 1, cancel=first)
    phrase = _confirm(cli, "block-all")
    real = admin._count_remaining
    monkeypatch.setattr(admin, "_count_remaining", lambda engine: (_add(db, 2), real(engine))[1])
    code, body = cli("block-all", "--apply", "--confirm", phrase)
    assert (code, body["ok"], body["reason"], body["remaining"]) == (2, False, "targets_remain", 1)
    assert (body["committed"], body["changed"]) == ((False, 0) if first else (True, 1))
    assert [row["cancel_at_period_end"] for row in _table(db)] == [True, False]


def test_a_failed_recount_still_says_committed(cli, db, monkeypatch):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, "block-all")
    monkeypatch.setattr(admin, "_count_remaining", _raise_read)
    code, body = cli("block-all", "--apply", "--confirm", phrase)
    assert (code, body["committed"], body["reason"]) == (2, True, "internal_error type=RuntimeError")
    assert _table(db)[0]["cancel_at_period_end"] is True


def test_the_recount_is_read_only(cli, db, platform):  # noqa: F811
    _add(db, 1), _add(db, 2, cancel=True)
    engine = create_engine(platform["dsn"])
    seen = []
    event.listen(engine, "after_cursor_execute", lambda conn, cur, sql, *rest: seen.append(sql.strip()))
    assert admin._count_remaining(engine) == 1
    engine.dispose()
    assert "SET TRANSACTION READ ONLY" in seen and "FOR UPDATE" not in seen[-1]


# ---------------------------------------------------------------- drop-key

def _lock_is_free(platform, sub_id):  # noqa: F811
    engine = _other_engine(platform)
    try:
        lock = ws._acquire_billing_lock(engine, sub_id)
        if lock is None:
            return False
        ws._release_billing_lock(lock, sub_id)
        return True
    finally:
        engine.dispose()


@pytest.mark.parametrize("status", ["expired", "past_due"])
def test_drop_key_deletes_once_then_clears(cli, db, platform, toss, status):  # noqa: F811
    sub_id, _other = _add(db, 1, status=status), _add(db, 2, status=status)
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    before = _table(db)
    toss.hook = lambda key: held.append(not _lock_is_free(platform, sub_id))
    held = []
    code, body = cli("drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    assert (code, body["committed"], body["reason"], body["changed"]) == (0, True, "dropped", 1)
    assert toss.calls == [f"{KEY}-1"] and held == [True]
    after = _table(db)
    assert after[0] == {**before[0], "toss_billing_key": None, "updated_at": after[0]["updated_at"]}
    assert after[1] == before[1]
    assert _lock_is_free(platform, sub_id)
    _refused(cli, db, "state_changed", "drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    _refused(cli, db, "not_droppable", "drop-key", "--sub", sub_id)
    assert len(toss.calls) == 1


def _raise(exc):
    def hook(key):
        raise exc
    return hook


@pytest.mark.parametrize("exc", [
    TossApiError(500, json.dumps({"code": "FAILED_INTERNAL_SYSTEM_PROCESSING", "message": KEY})),
    httpx.ConnectError(f"https://api.tosspayments.com/v1/billing/{KEY}"),
    RuntimeError(KEY),
])
def test_drop_key_failure_keeps_the_key(cli, db, platform, toss, exc):  # noqa: F811
    sub_id = _add(db, status="expired")
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    toss.hook = _raise(exc)
    _refused(cli, db, "delete_failed", "drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    assert len(toss.calls) == 1 and _lock_is_free(platform, sub_id)


def test_drop_key_releases_the_lock_even_when_the_call_escapes(cli, db, platform, monkeypatch):  # noqa: F811
    sub_id = _add(db, status="expired")
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    monkeypatch.setattr(ws, "_drop_billing_key", lambda *a: (_ for _ in ()).throw(RuntimeError(KEY)))
    code, body = cli("drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    assert (code, body["reason"]) == (2, "internal_error type=RuntimeError")
    assert "committed" not in body  # 지웠는지 알 수 없는 구간
    assert _lock_is_free(platform, sub_id)


@pytest.mark.parametrize("state", [
    {"status": "active"}, {"status": "pending"}, {"status": "canceled"}, {"status": "expired", "key": None},
    {"status": "past_due", "key": ""}, {"status": "expired", "source": "play"},
])
def test_drop_key_refuses_other_rows(cli, db, toss, state):  # noqa: F811
    sub_id = _add(db, **state)
    _refused(cli, db, "not_droppable", "drop-key", "--sub", sub_id)
    _refused(cli, db, "state_changed", "drop-key", "--sub", sub_id, "--apply", "--confirm",
             f"TEST DROP-KEY sub={sub_id} n=1 fp=000000000000")
    assert toss.calls == []


@pytest.mark.parametrize(("ended", "live"), [("expired", "active"), ("past_due", "pending")])
def test_drop_key_refuses_a_key_a_live_row_uses(cli, db, toss, ended, live):  # noqa: F811
    sub_id = _add(db, 1, status=ended, key=f"{KEY}-shared")
    other = _add(db, 2, status=live, key=f"{KEY}-shared")
    _refused(cli, db, "key_in_use", "drop-key", "--sub", sub_id)
    _set(db, other, "status = 'expired'")
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    _set(db, other, f"status = '{live}'")  # 미리보기 뒤 다른 행이 그 키로 살아났다
    _refused(cli, db, "key_in_use", "drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    assert toss.calls == []


@pytest.mark.parametrize("other", ["expired", "past_due"])
def test_drop_key_goes_on_when_only_ended_rows_share_the_key(cli, db, toss, other):  # noqa: F811
    sub_id = _add(db, 1, status="expired", key=f"{KEY}-shared")
    _add(db, 2, status=other, key=f"{KEY}-shared"), _add(db, 3)
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    assert cli("drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)[1]["reason"] == "dropped"
    assert toss.calls == [f"{KEY}-shared"]


def test_sql_errors_never_carry_the_key(cli, db, monkeypatch):  # noqa: F811
    """빌링키를 바인드값으로 쓰는 비우기 UPDATE가 실패해도 예외 문자열에 값이 없다(hide_parameters)."""
    sub_id = _add(db, status="expired")
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    errors = []
    real = admin.create_engine

    def engine(*args, **kwargs):
        made = real(*args, **kwargs)
        event.listen(made, "handle_error", lambda ctx: errors.append(
            f"{ctx.sqlalchemy_exception} {ctx.sqlalchemy_exception!r} {ctx.original_exception}"))
        return made

    monkeypatch.setattr(admin, "create_engine", engine)
    db.execute(text("ALTER TABLE subscriptions ADD CONSTRAINT s3d1_keep CHECK (toss_billing_key IS NOT NULL)"))
    db.commit()
    try:
        _refused(cli, db, "delete_failed", "drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    finally:
        db.rollback()
        db.execute(text("ALTER TABLE subscriptions DROP CONSTRAINT s3d1_keep"))
        db.commit()
    assert len(errors) == 1 and "toss_billing_key = NULL" in errors[0]
    assert KEY not in errors[0]


def test_drop_key_is_busy_while_another_connection_holds_the_lock(cli, db, platform, toss):  # noqa: F811
    sub_id = _add(db, status="expired")
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    engine = _other_engine(platform)
    lock = ws._acquire_billing_lock(engine, sub_id)
    try:
        _refused(cli, db, "busy", "drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    finally:
        ws._release_billing_lock(lock, sub_id)
        engine.dispose()
    assert toss.calls == []


@pytest.mark.parametrize("change", ["status = 'active'", "toss_billing_key = NULL", "updated_at = now()"])
def test_drop_key_refuses_a_row_changed_after_preview(cli, db, platform, toss, change):  # noqa: F811
    sub_id = _add(db, status="expired")
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    _set(db, sub_id, change)
    _refused(cli, db, "state_changed", "drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    assert toss.calls == [] and _lock_is_free(platform, sub_id)


def test_drop_key_needs_toss_settings(cli, db, toss, monkeypatch):  # noqa: F811
    sub_id = _add(db, status="expired")
    phrase = _confirm(cli, "drop-key", "--sub", sub_id)
    monkeypatch.setattr(settings, "toss_secret_key", "")
    _refused(cli, db, "toss_unconfigured", "drop-key", "--sub", sub_id)
    _refused(cli, db, "toss_unconfigured", "drop-key", "--sub", sub_id, "--apply", "--confirm", phrase)
    assert toss.calls == []


# ---------------------------------------------------------------- leftover-keys

def test_leftover_keys_lists_and_never_writes(cli, db, toss):  # noqa: F811
    _mixed(db)
    before = _table(db)
    code, body = cli("leftover-keys")
    assert (code, body["committed"], body["count"]) == (0, False, 2)
    assert [(row["sub"], row["status"]) for row in body["targets"]] == [(5, "expired"), (6, "past_due")]
    assert _table(db) == before and toss.calls == []
    _refused(cli, db, "read_only_command", "leftover-keys", "--apply")
    _refused(cli, db, "read_only_command", "leftover-keys", "--apply", "--confirm", "TEST x")


# ---------------------------------------------------------------- 접속·출력

@pytest.mark.parametrize("flag", [
    ("--database-url", "postgresql://u:SECRET-toss-marker@h/d"), ("--database-url=postgresql://h/SECRET-toss-marker",),
    ("--database", "SECRET-toss-marker"), ("--database=SECRET-toss-marker",),
])
def test_destination_arguments_are_refused(cli, db, flag):  # noqa: F811
    _add(db)
    _refused(cli, db, "destination_argument", "block", "--sub", 1, *flag)


@pytest.mark.parametrize("argv", [
    (), ("refund",), ("block",), ("drop-key",), ("block-all", "--sub", "1"), ("leftover-keys", "--sub", "1"),
    ("block", "--sub", KEY), ("block", "--sub", "0"), ("block", "--sub", "-1"), ("block", "--sub", "2147483648"),
    ("block", "--sub", "１"), ("block", "--sub", "1", "--app"), ("block", "--sub", "1", KEY), ("--help",),
])
def test_bad_arguments(cli, db, argv):  # noqa: F811
    _add(db)
    _refused(cli, db, "bad_arguments", *argv)


def test_test_url_is_refused_on_the_server(cli, db, monkeypatch):  # noqa: F811
    _add(db)
    monkeypatch.setattr(free_delete, "on_server", lambda: True)
    _refused(cli, db, "test_url_on_server", "block", "--sub", 1)
    _refused(cli, db, "test_url_on_server", "leftover-keys")


def test_server_settings_connection_has_no_test_prefix(cli, db, platform, monkeypatch):  # noqa: F811
    _add(db)
    test_phrase = _confirm(cli, "block", "--sub", 1)
    monkeypatch.delenv("U5_TEST_DATABASE_URL")
    monkeypatch.setattr(settings, "platform_database_url", platform["dsn"])
    monkeypatch.setattr(free_delete, "on_server", lambda: True)
    phrase = _confirm(cli, "block", "--sub", 1)
    assert "TEST " + phrase == test_phrase
    _refused(cli, db, "state_changed", "block", "--sub", 1, "--apply", "--confirm", test_phrase)
    assert cli("block", "--sub", 1, "--apply", "--confirm", phrase)[1]["changed"] == 1
    monkeypatch.setattr(settings, "platform_database_url", "")
    _refused(cli, db, "database_unconfigured", "leftover-keys")


def test_errors_show_only_their_type(cli, db, monkeypatch):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, "block", "--sub", 1)
    real = admin._read
    monkeypatch.setattr(admin, "_read", _raise_read)
    _refused(cli, db, "internal_error type=RuntimeError", "block", "--sub", 1)
    _refused(cli, db, "internal_error type=RuntimeError", "block", "--sub", 1, "--apply", "--confirm", phrase)
    monkeypatch.setattr(admin, "_read", real)
    monkeypatch.setenv("U5_TEST_DATABASE_URL", "postgresql://u:SECRET-toss-marker@127.0.0.1:1/none")
    _refused(cli, db, "internal_error type=OperationalError", "block", "--sub", 1)


def _raise_read(*args, **kwargs):
    raise RuntimeError(KEY + EMAIL + CUSTOMER)


@pytest.mark.parametrize("when", ["commit", "after"])
def test_error_after_the_update_tells_what_is_known(cli, db, monkeypatch, when):  # noqa: F811
    _add(db)
    phrase = _confirm(cli, "block", "--sub", 1)
    if when == "commit":
        real = admin.create_engine

        def engine(*args, **kwargs):
            made = real(*args, **kwargs)
            event.listen(made, "commit", lambda conn: _raise_read())
            return made

        monkeypatch.setattr(admin, "create_engine", engine)
    else:
        monkeypatch.setattr(admin, "_applied", _raise_read)
    code, body = cli("block", "--sub", 1, "--apply", "--confirm", phrase)
    assert (code, body["reason"]) == (2, "internal_error type=RuntimeError")
    assert body.get("committed") is (True if when == "after" else None)


def test_script_runs_as_a_process(db, platform):  # noqa: F811
    _add(db)
    env = {**os.environ, "U5_TEST_DATABASE_URL": platform["dsn"], "PYTHONIOENCODING": "ascii"}
    done = subprocess.run([sys.executable, str(SCRIPT), "block", "--sub", "1"], env=env, cwd=BACKEND,
                          capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stderr) == (0, "")
    assert PHRASE.fullmatch(json.loads(done.stdout)["confirm"])
    done = subprocess.run([sys.executable, str(SCRIPT), "block"], env=env, cwd=BACKEND,
                          capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stderr, json.loads(done.stdout)["reason"]) == (2, "", "bad_arguments")


@pytest.mark.parametrize("how", ["reader-gone", "closed", "none"])
def test_failed_output_exits_two_without_a_traceback(db, platform, how):  # noqa: F811
    _add(db)
    env = {**os.environ, "U5_TEST_DATABASE_URL": platform["dsn"]}
    argv = [sys.executable, str(SCRIPT), "block", "--sub", "1"]
    if how != "reader-gone":
        close = "sys.stdout.close()" if how == "closed" else "sys.stdout = None"
        code = f"import runpy, sys; sys.argv = sys.argv[1:]; {close}; runpy.run_path(sys.argv[0], run_name='__main__')"
        argv = [sys.executable, "-c", code, *argv[1:]]
    read_end, write_end = os.pipe()
    os.close(read_end)  # 읽는 쪽이 없는 파이프
    try:
        done = subprocess.run(argv, env=env, cwd=BACKEND, stdout=write_end, stderr=subprocess.PIPE, timeout=60)
    finally:
        os.close(write_end)
    assert (done.returncode, done.stderr) == (2, b"")


# ---------------------------------------------------------------- 쓰기 범위

def test_sources_touch_only_subscriptions():
    for path in (MODULE, SCRIPT):
        source = path.read_text(encoding="utf-8")
        for word in ("payment_ledger", "entitlements", "INSERT", "DELETE"):
            assert word not in source
        assert set(re.findall(r"\b(?:FROM|UPDATE|JOIN|INTO)\s+([a-z_]+)", source)) <= {"subscriptions"}
    assert MODULE.read_text(encoding="utf-8").count("UPDATE subscriptions") == 1


def test_other_tables_stay_the_same(cli, db):  # noqa: F811
    _add(db, 1), _add(db, 2), _add(db, 3, status="expired")
    db.execute(text("INSERT INTO entitlements (user_id, product, source_sub, expires_at) VALUES (101, 'macro', 1, :e)"),
               {"e": DUE + timedelta(days=30)})
    db.execute(text(
        "INSERT INTO payment_ledger (order_id, user_id, subscription_id, plan_id, amount_krw, kind, status, attempted_at) "
        "VALUES ('ch2-1-1-20261201', 101, 1, 'ch2_monthly', 10000, 'first', 'approved', now())"))
    db.commit()
    names = ("payment_ledger", "entitlements", "users")
    before = [_table(db, name) for name in names]
    assert all(before)
    for argv in (("block", "--sub", 1), ("block-all",), ("drop-key", "--sub", 3)):
        assert cli(*argv, "--apply", "--confirm", _confirm(cli, *argv))[1]["changed"] == 1
    assert [_table(db, name) for name in names] == before
