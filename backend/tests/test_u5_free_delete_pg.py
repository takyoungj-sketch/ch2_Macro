"""U5 삭제 시험. U5_TEST_DATABASE_URL 이 가리키는 로컬 시험 DB만 연다."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from app.ai import allowances as q
from app.ai.allowances import Ticket, record_provider, tracking
from app.config import settings
from app.platform.free_delete import delete_account, fingerprints, release_stuck

NOW = datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc)
YESTERDAY = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
TODAY = datetime(2026, 11, 29, 16, 0, tzinfo=timezone.utc)
PERIOD = datetime(2026, 11, 1, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def engine():
    url = os.environ.get("U5_TEST_DATABASE_URL", "")
    name = urlparse(url).path.lstrip("/") if url else ""
    if not name.startswith("ch2_platform_u5"):
        pytest.skip("U5_TEST_DATABASE_URL is not set")
    eng = create_engine(url)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def paused(monkeypatch):
    monkeypatch.setattr(settings, "ch2_billing_paused", True)


@pytest.fixture
def db(engine):
    with engine.begin() as conn:
        for table in (
            "comments", "posts", "entitlements", "subscriptions", "ops_events",
            "ai_provider_calls", "ai_allowance_results", "ai_allowance_adjustments",
            "ai_allowance_requests", "ai_allowances", "ai_allowance_accounts", "users",
        ):
            conn.execute(text(f"DELETE FROM {table}"))
    return engine


def _user(conn, user_id, *, email="member@example.test", provider="google", sub=None,
          nick=None, role="member", customer_key=None):
    conn.execute(text(
        """
        INSERT INTO users (id, email, provider, provider_sub, nickname, role, toss_customer_key)
        VALUES (:id, :email, :provider, :sub, :nick, :role, :key)
        """
    ), {
        "id": user_id, "email": email, "provider": provider,
        "sub": sub or f"sub-{user_id}", "nick": nick or f"nick-{user_id}",
        "role": role, "key": customer_key,
    })


def _substitute(conn):
    _user(conn, 900, email="deleted-user@invalid", provider="deleted",
          sub="ch2-deleted-user", nick="탈퇴한 사용자")


def _post(conn, user_id, title="제목", body="본문", secret=True):
    return int(conn.execute(text(
        """
        INSERT INTO posts (user_id, product, category, title, body, is_secret)
        VALUES (:id, 'macro', 'question', :title, :body, :secret)
        RETURNING id
        """
    ), {"id": user_id, "title": title, "body": body, "secret": secret}).scalar())


def _job(conn, request_id, user_id, *, status="completed", created=YESTERDAY, key="job"):
    conn.execute(text("INSERT INTO ai_allowance_accounts (user_id) VALUES (:id) ON CONFLICT DO NOTHING"), {"id": user_id})
    conn.execute(text(
        """
        INSERT INTO ai_allowances
            (user_id, feature, period_start, period_end, limit_units, used, reserved, policy)
        VALUES (:id, 'macro_question', :start, :end, 10, 1, :reserved, 'test')
        ON CONFLICT DO NOTHING
        """
    ), {"id": user_id, "start": PERIOD, "end": PERIOD + timedelta(days=31),
        "reserved": 1 if status == "reserved" else 0})
    conn.execute(text(
        """
        INSERT INTO ai_allowance_requests
            (id, user_id, key, fingerprint, feature, units, period_start, status, created_at)
        VALUES (:rid, :id, :key, 'fp', 'macro_question', 1, :start, :status, :created)
        """
    ), {"rid": request_id, "id": user_id, "key": key, "start": PERIOD,
        "status": status, "created": created})


def _dbname(engine) -> str:
    with engine.connect() as conn:
        return str(conn.execute(text("SELECT current_database()")).scalar())


def _phrase(user_id, database_name, receipt="R1"):
    return f"삭제 {receipt} {user_id} TEST {database_name}"


def _run(engine, user_id, *, execute, post_fp, comment_fp, machine, receipt="R1", now=NOW):
    database_name = _dbname(engine)
    return delete_account(
        engine, user_id=user_id, receipt=receipt, label="TEST",
        database_name=database_name, phrase=_phrase(user_id, database_name, receipt),
        execute=execute, post_fp=post_fp, comment_fp=comment_fp,
        machine_id_file=str(machine), now=now,
    )


def _fps(engine, user_id):
    with engine.connect() as conn:
        board = fingerprints(conn, user_id)
    return board["post_fp"], board["comment_fp"]


def _machine(tmp_path):
    path = tmp_path / "machine-id"
    path.write_text("test-machine\n", encoding="utf-8")
    return path


def _empty_fp():
    return hashlib.sha256(b"board-fp-v1").hexdigest()


def test_billing_false_missing_and_unreadable_refuse(db, tmp_path, monkeypatch):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 10)
    post_fp, comment_fp = _fps(db, 10)
    monkeypatch.setattr(settings, "ch2_billing_paused", False)
    assert _run(db, 10, execute=False, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "billing_not_paused"
    monkeypatch.setattr("app.config.settings", type("Missing", (), {})())
    assert _run(db, 10, execute=False, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "billing_unreadable"

    class Boom:
        @property
        def ch2_billing_paused(self):
            raise RuntimeError("unreadable")

    monkeypatch.setattr("app.config.settings", Boom())
    assert _run(db, 10, execute=False, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "billing_unreadable"


def test_free_account_dry_run_matches_delete_and_hides_text(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 10, email="hidden@example.test", nick="hidden-name")
        _post(conn, 10, title="비밀제목", body="비밀본문", secret=True)
        _job(conn, "req-10", 10)
        conn.execute(text(
            "INSERT INTO entitlements (user_id, product) VALUES (10, 'macro')"
        ))
        conn.execute(text(
            """
            INSERT INTO ops_events (product, event_name, visitor_id, user_id)
            VALUES ('macro', 'page_view', 'visitor-10', 10)
            """
        ))
    post_fp, comment_fp = _fps(db, 10)
    dry = _run(db, 10, execute=False, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
    assert dry["ok"] and dry["committed"] is False
    assert dry["counts"]["posts"] == 1 and dry["counts"]["requests"] == 1
    live = _run(db, 10, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
    assert live["committed"] is True
    assert live["removed"]["posts"] == dry["counts"]["posts"]
    assert live["removed"]["requests"] == dry["counts"]["requests"]
    assert all(value == 0 for value in live["counts"].values())
    dumped = json.dumps(live, ensure_ascii=False)
    assert "hidden@example.test" not in dumped and "비밀본문" not in dumped and "hidden-name" not in dumped
    with db.connect() as conn:
        assert conn.execute(text("SELECT user_id FROM posts WHERE id IS NOT NULL")).scalar() == 900
        assert conn.execute(text("SELECT is_secret FROM posts")).scalar() is True
        assert conn.execute(text("SELECT user_id FROM ops_events")).scalar() is None
        assert conn.execute(text("SELECT count(*) FROM users WHERE id=10")).scalar() == 0


def test_board_move_keeps_secret_and_refuses_the_substitute(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 11)
        post_id = _post(conn, 11, secret=True)
        conn.execute(text(
            "INSERT INTO comments (post_id, user_id, body) VALUES (:post, 11, '댓글')"
        ), {"post": post_id})
    post_fp, comment_fp = _fps(db, 11)
    live = _run(db, 11, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
    assert live["committed"] is True
    with db.connect() as conn:
        assert conn.execute(text("SELECT is_secret FROM posts")).scalar() is True
        assert conn.execute(text("SELECT user_id FROM comments")).scalar() == 900
    sub_fp, sub_comment = _fps(db, 900)
    refused = _run(db, 900, execute=True, post_fp=sub_fp, comment_fp=sub_comment, machine=machine)
    assert refused["reason"] == "substitute_account"


def test_ai_rows_of_the_account_go_and_shared_balance_stays(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 10)
        _user(conn, 20)
        _job(conn, "parent-10", 10, status="completed")
        _job(conn, "failed-10", 10, status="failed", key="other")
        conn.execute(text(
            """
            INSERT INTO ai_allowance_results (request_id, payload) VALUES ('parent-10', 'stored-result')
            """
        ))
        conn.execute(text(
            """
            INSERT INTO ai_provider_calls
                (id, request_id, stage, model, input_tokens, output_tokens, cached_tokens, status, created_at)
            VALUES ('call-1', 'parent-10', 'generation', 'gpt-4o-mini', 1, 1, 0, 'completed', :created),
                   ('call-2', 'parent-10', 'repair', 'gpt-4o-mini', 1, 1, 0, 'completed', :created)
            """
        ), {"created": YESTERDAY})
        conn.execute(text(
            """
            INSERT INTO ai_allowance_adjustments (request_id, operator, reason, created_at)
            VALUES ('failed-10', 'op', 'note', :created)
            """
        ), {"created": YESTERDAY})
        _job(conn, "child-0", 0, status="completed", key="fn-daily:parent-10")
        _job(conn, "same-key-20", 20, status="completed", key="fn-daily:parent-10")
        conn.execute(text("UPDATE ai_allowances SET used=3, policy='shared' WHERE user_id=0"))
        _job(conn, "other-20", 20, status="completed", key="keep")
    post_fp, comment_fp = _fps(db, 10)
    live = _run(db, 10, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
    assert live["committed"] is True
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM ai_allowance_requests WHERE id IN ('parent-10','failed-10','child-0')")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM ai_provider_calls WHERE request_id='parent-10'")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM ai_allowances WHERE user_id=0")).scalar() == 1
        assert conn.execute(text("SELECT count(*) FROM ai_allowance_accounts WHERE user_id=0")).scalar() == 1
        assert conn.execute(text("SELECT count(*) FROM ai_allowance_requests WHERE user_id=20")).scalar() == 2
        assert conn.execute(text("SELECT count(*) FROM ai_allowance_requests WHERE id='same-key-20'")).scalar() == 1


def test_today_request_or_call_refuses(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 12)
        _job(conn, "today-12", 12, created=TODAY)
    post_fp, comment_fp = _fps(db, 12)
    assert _run(db, 12, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "used_today"
    with db.begin() as conn:
        conn.execute(text("DELETE FROM ai_allowance_requests WHERE id='today-12'"))
        _job(conn, "old-12", 12, created=YESTERDAY, key="old")
        conn.execute(text(
            """
            INSERT INTO ai_provider_calls
                (id, request_id, stage, model, input_tokens, output_tokens, cached_tokens, status, created_at)
            VALUES ('call-today', 'old-12', 'generation', 'gpt-4o-mini', 1, 1, 0, 'completed', :created)
            """
        ), {"created": TODAY})
    refused = _run(db, 12, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
    assert refused["reason"] == "used_today"
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users WHERE id=12")).scalar() == 1


def test_reserved_and_unknown_refuse_without_a_status_change(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 14)
        _job(conn, "busy-14", 14, status="reserved")
        _user(conn, 15)
        _job(conn, "unk-15", 15, status="unknown", key="unk")
    for user_id, request_id in ((14, "busy-14"), (15, "unk-15")):
        post_fp, comment_fp = _fps(db, user_id)
        result = _run(db, user_id, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
        assert result["reason"] == "in_progress" and result["committed"] is False
        with db.connect() as conn:
            status = conn.execute(text("SELECT status FROM ai_allowance_requests WHERE id=:id"), {"id": request_id}).scalar()
        assert status in {"reserved", "unknown"}


def test_any_subscription_or_customer_key_refuses(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 16)
    post_fp, comment_fp = _fps(db, 16)
    for status in ("active", "pending", "canceled", "expired", "past_due"):
        with db.begin() as conn:
            conn.execute(text("DELETE FROM subscriptions WHERE user_id=16"))
            conn.execute(text(
                """
                INSERT INTO subscriptions (user_id, product, source, status)
                VALUES (16, 'macro', 'admin', :status)
                """
            ), {"status": status})
        assert _run(db, 16, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "payment_trace"
    with db.begin() as conn:
        conn.execute(text("DELETE FROM subscriptions WHERE user_id=16"))
        conn.execute(text("UPDATE users SET toss_customer_key='cus_test' WHERE id=16"))
    assert _run(db, 16, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "payment_trace"


def test_fingerprint_change_refuses_and_leaves_the_user(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 11)
        _post(conn, 11, body="처음")
    post_fp, comment_fp = _fps(db, 11)
    with db.begin() as conn:
        _post(conn, 11, body="추가")
    refused = _run(db, 11, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
    assert refused["reason"] == "board_mismatch"
    with db.begin() as conn:
        conn.execute(text("DELETE FROM posts WHERE body='추가'"))
        conn.execute(text("UPDATE posts SET body='고친본문' WHERE user_id=11"))
    refused = _run(db, 11, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
    assert refused["reason"] == "board_mismatch"
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users WHERE id=11")).scalar() == 1
        assert conn.execute(text("SELECT count(*) FROM posts WHERE user_id=11")).scalar() == 1


def test_mid_transaction_failure_rolls_back(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 77)
        _post(conn, 77)
        conn.execute(text(
            """
            CREATE OR REPLACE FUNCTION u5_fail_delete() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'forced'; END $$ LANGUAGE plpgsql
            """
        ))
        conn.execute(text(
            """
            CREATE TRIGGER u5_fail_delete BEFORE DELETE ON users
            FOR EACH ROW WHEN (OLD.id = 77)
            EXECUTE FUNCTION u5_fail_delete()
            """
        ))
    post_fp, comment_fp = _fps(db, 77)
    try:
        with pytest.raises(Exception):
            _run(db, 77, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)
        with db.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM users WHERE id=77")).scalar() == 1
            assert conn.execute(text("SELECT count(*) FROM posts WHERE user_id=77")).scalar() == 1
    finally:
        with db.begin() as conn:
            conn.execute(text("DROP TRIGGER IF EXISTS u5_fail_delete ON users"))
            conn.execute(text("DROP FUNCTION IF EXISTS u5_fail_delete()"))


def test_missing_substitute_admin_email_and_zero_refuse(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _user(conn, 11)
        _post(conn, 11)
        _user(conn, 18, role="admin", nick="admin-nick")
        _user(conn, 19, provider="email", nick="review-nick")
        _user(conn, 0, nick="zero-nick")
    post_fp, comment_fp = _fps(db, 11)
    assert _run(db, 11, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "substitute_missing"
    for user_id in (18, 19, 0):
        fps = _fps(db, user_id)
        assert _run(db, user_id, execute=False, post_fp=fps[0], comment_fp=fps[1], machine=machine)["reason"] == "refused_account"


def test_restart_boundary_releases_only_old_reserved(db, tmp_path):
    machine = _machine(tmp_path)
    started = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 22)
        _job(conn, "young-22", 22, status="reserved", created=NOW - timedelta(minutes=10))
        _user(conn, 23)
        _job(conn, "old-23", 23, status="reserved", created=YESTERDAY, key="old")
        _user(conn, 24)
        _job(conn, "after-24", 24, status="reserved", created=started + timedelta(hours=1), key="after")
        _user(conn, 15)
        _job(conn, "unk-15", 15, status="unknown", created=YESTERDAY, key="unk")
    young = release_stuck(
        db, 22, started, execute=True, operator="op", reason="restart",
        phrase=_phrase(22, _dbname(db)), receipt="R1", label="TEST", database_name=_dbname(db),
        machine_id_file=str(machine),
    )
    assert young["count"] == 0
    post_fp, comment_fp = _fps(db, 22)
    assert _run(db, 22, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "in_progress"
    unreadable = release_stuck(
        db, 23, None, execute=True, operator="op", reason="restart",
        phrase=_phrase(23, _dbname(db)), receipt="R1", label="TEST", database_name=_dbname(db),
        machine_id_file=str(machine),
    )
    assert unreadable["reason"] == "service_start_unreadable"
    post_fp, comment_fp = _fps(db, 23)
    assert _run(db, 23, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["reason"] == "in_progress"
    later = release_stuck(
        db, 24, started, execute=True, operator="op", reason="restart",
        phrase=_phrase(24, _dbname(db)), receipt="R1", label="TEST", database_name=_dbname(db),
        machine_id_file=str(machine),
    )
    assert later["count"] == 0
    unknown = release_stuck(
        db, 15, started, execute=True, operator="op", reason="restart",
        phrase=_phrase(15, _dbname(db)), receipt="R1", label="TEST", database_name=_dbname(db),
        machine_id_file=str(machine),
    )
    assert unknown["count"] == 0
    with db.connect() as conn:
        assert conn.execute(text("SELECT status FROM ai_allowance_requests WHERE id='unk-15'")).scalar() == "unknown"
    released = release_stuck(
        db, 23, started, execute=True, operator="op", reason="restart",
        phrase=_phrase(23, _dbname(db)), receipt="R1", label="TEST", database_name=_dbname(db),
        machine_id_file=str(machine),
    )
    assert released["committed"] is True and released["count"] == 1
    with db.connect() as conn:
        row = conn.execute(text(
            "SELECT status, error FROM ai_allowance_requests WHERE id='old-23'"
        )).one()
    assert row.status == "failed" and row.error == "operator_recovered"
    post_fp, comment_fp = _fps(db, 23)
    assert _run(db, 23, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["committed"] is True
    ticket = Ticket(db, q.Grant(23, "bundle", PERIOD, PERIOD + timedelta(days=31)), "old-23", "macro_question", 1)
    with tracking(ticket):
        record_provider(model="gpt-4o-mini", prompt_tokens=3, completion_tokens=1)
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM ai_provider_calls WHERE request_id='old-23'")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM ai_allowance_accounts WHERE user_id=23")).scalar() == 0


def test_reserve_does_not_hold_the_user_lock_after_return(db):
    with db.begin() as conn:
        _user(conn, 21)
    start = datetime.now(timezone.utc)
    ticket = q.reserve(db, q.Grant(21, "bundle", start, start + timedelta(days=31)),
                       "macro_question", 1, "lock-check", "digest")
    with db.connect() as conn:
        conn.execute(text("SET lock_timeout = '300ms'"))
        conn.execute(text("SELECT id FROM users WHERE id=21 FOR UPDATE"))
    assert ticket.id


def test_delete_lock_then_reserve_does_not_recreate_the_account(db):
    with db.begin() as conn:
        _user(conn, 21)
    ready = threading.Event()

    def hold_and_delete():
        with db.connect() as conn:
            trans = conn.begin()
            conn.execute(text("SELECT id FROM users WHERE id=21 FOR UPDATE"))
            ready.set()
            threading.Event().wait(0.4)
            conn.execute(text("DELETE FROM users WHERE id=21"))
            trans.commit()

    worker = threading.Thread(target=hold_and_delete)
    worker.start()
    assert ready.wait(5)
    start = datetime.now(timezone.utc)
    with pytest.raises(HTTPException) as exc:
        q.reserve(db, q.Grant(21, "bundle", start, start + timedelta(days=31)),
                  "macro_question", 1, "during-delete", "digest")
    worker.join(5)
    assert exc.value.status_code == 401
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM ai_allowance_accounts WHERE user_id=21")).scalar() == 0


def test_same_email_rejoin_gets_a_new_id(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 26, email="again@example.test", sub="old-sub")
        _post(conn, 26, body="옛글")
    post_fp, comment_fp = _fps(db, 26)
    assert _run(db, 26, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine)["committed"] is True
    with db.begin() as conn:
        _user(conn, 27, email="again@example.test", sub="new-sub", nick="nick-27")
    with db.connect() as conn:
        owner = conn.execute(text("SELECT user_id FROM posts")).scalar()
        new_id = conn.execute(text(
            "SELECT id FROM users WHERE provider='google' AND provider_sub='new-sub'"
        )).scalar()
    assert owner == 900 and new_id == 27


def test_wrong_database_name_refuses(db, tmp_path):
    machine = _machine(tmp_path)
    with db.begin() as conn:
        _substitute(conn)
        _user(conn, 10)
    post_fp, comment_fp = _fps(db, 10)
    result = delete_account(
        db, user_id=10, receipt="R1", label="prod", database_name="ch2_platform",
        phrase="삭제 R1 10 TEST ch2_platform", execute=True, post_fp=post_fp,
        comment_fp=comment_fp, machine_id_file=str(machine), now=NOW,
    )
    assert result["reason"] == "confirm_mismatch"
    assert _empty_fp() == post_fp


def test_reapply_deletes_a_restored_user(db, tmp_path, monkeypatch):
    import contextlib
    import importlib.util
    import io
    import shlex

    machine = _machine(tmp_path)
    with db.begin() as conn:
        _user(conn, 10)
    post_fp, comment_fp = _fps(db, 10)
    first = _run(db, 10, execute=True, post_fp=post_fp, comment_fp=comment_fp, machine=machine, receipt="R10")
    assert first["committed"] is True and all(value == 0 for value in first["counts"].values())
    with db.begin() as conn:
        _user(conn, 10)
    name = _dbname(db)
    root = tmp_path / "ledger"
    root.mkdir()
    path = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "u5_delete_wrapper.py"
    spec = importlib.util.spec_from_file_location("u5_delete_wrapper_pg", path)
    wrapper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wrapper)
    ledger = root / "ledger.txt"
    for stage, committed in (("본인확인완료", False), ("삭제승인", False), ("실행시작", False), ("완료", True)):
        wrapper.append_stage(ledger, "R10", 10, stage, committed)
    before = ledger.read_bytes()
    from app.platform.free_delete import machine_hash12

    config = {"labels": {"TEST": {
        "ip": "203.0.113.10", "host_key_fingerprint": "SHA256:example-prod-fingerprint",
        "machine_id_hash12": machine_hash12(str(machine)), "database_name": name,
    }}}
    (root / "wrapper.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("U5_LEDGER_DIR", str(root))
    monkeypatch.setenv("U5_WRAPPER_CONFIG", str(root / "wrapper.json"))
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "platform_paid_delete.py"
    script_spec = importlib.util.spec_from_file_location("platform_paid_delete_pg", script_path)
    script = importlib.util.module_from_spec(script_spec)
    script_spec.loader.exec_module(script)
    calls = []

    def runner(args):
        # 가짜 ssh: 조립된 원격 문자열을 셸처럼 나눠 실제 P6 스크립트를 이 시험 DB(U5_TEST_DATABASE_URL)로 부른다.
        remote = args[-1]
        calls.append(remote)
        parts = shlex.split(remote.split("&&", 1)[1])
        assert parts[:2] == [".venv/bin/python", "scripts/platform_paid_delete.py"]
        argv = [str(machine) if part == "/etc/machine-id" else part for part in parts[2:]]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            script.main(argv)
        return {"stdout": out.getvalue()}

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        copies = tmp_path / "copies"

        def save(raw, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)

        code = wrapper.main(["reapply", "--label", "TEST"], runner=runner, encrypt=save, copy_root=copies)
    body = json.loads(buf.getvalue())
    assert code == 0 and body["open_service"] is True
    assert body["rows"][0]["class"] == "커밋 확인" and body["rows"][0]["committed"] is True
    assert "--apply" not in calls[0] and "--apply" in calls[1]
    assert all("u5_free_delete" not in call and "--reapply" in call for call in calls)
    assert ledger.read_bytes() == before
    report = next(root.glob("reapply_*.txt")).read_text(encoding="utf-8")
    assert "R10\t10\t커밋 확인\ttrue\tdeleted" in report
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users WHERE id=10")).scalar() == 0
        for table in ("posts", "comments", "ai_allowance_accounts", "ai_allowance_requests"):
            assert conn.execute(text(f"SELECT count(*) FROM {table} WHERE user_id=10")).scalar() == 0
