"""U5 무료 삭제. 래퍼는 가짜 SSH, 삭제는 시험 데이터베이스만 연다."""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text

from app.ai import allowances as q
from app.config import settings
from app import product_gate
from app.platform.free_delete import billing_gate, delete_account, machine_hash12, release_stuck, stuck_requests


def _wrapper():
    path = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "u5_delete_wrapper.py"
    spec = importlib.util.spec_from_file_location("u5_delete_wrapper", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_billing_gate_closes_on_false_missing_and_failure():
    class Good:
        ch2_billing_paused = True

    class Off:
        ch2_billing_paused = False

    class Missing:
        pass

    class Boom:
        @property
        def ch2_billing_paused(self):
            raise RuntimeError("unreadable")

    assert billing_gate(Good()) is None
    assert billing_gate(Off()) == "billing_not_paused"
    assert billing_gate(Missing()) == "billing_unreadable"
    assert billing_gate(Boom()) == "billing_unreadable"


def test_needs_macro_false_does_not_ask_the_member_db(monkeypatch):
    called = {"n": 0}

    def boom(request):
        called["n"] += 1
        raise AssertionError("public screen must ignore the token")

    monkeypatch.setattr(product_gate, "caller_access", boom)
    from starlette.requests import Request
    request = Request({"type": "http", "method": "GET", "path": "/api/free/v2/stats",
                       "headers": [(b"authorization", b"Bearer stale")], "query_string": b"window_years=5"})
    import asyncio
    assert asyncio.run(product_gate.product_gate_response(request)) is None
    assert called["n"] == 0


def test_member_db_failure_on_macro_path_is_503(monkeypatch):
    monkeypatch.setattr(product_gate, "get_platform_session_factory", lambda: None)
    from starlette.requests import Request
    request = Request({"type": "http", "method": "GET", "path": "/api/rent/meta",
                       "headers": [(b"authorization", b"Bearer stale")], "query_string": b""})
    import asyncio
    response = asyncio.run(product_gate.product_gate_response(request))
    assert response.status_code == 503


def test_reserve_does_not_create_an_account_when_the_user_row_is_gone(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'u5.db'}", connect_args={"timeout": 10})
    q.meta.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    start = datetime(2026, 11, 7, tzinfo=timezone.utc)
    with pytest.raises(HTTPException) as exc:
        q.reserve(engine, q.Grant(99, "bundle", start, start + timedelta(days=31)),
                  "macro_question", 1, "gone", "digest")
    assert exc.value.status_code == 401
    with engine.connect() as conn:
        assert conn.execute(select(q.accounts)).all() == []
    engine.dispose()


def test_wrapper_refuses_a_different_fingerprint_or_same_restore_ip(tmp_path):
    wrapper = _wrapper()
    config = json.loads((Path(__file__).resolve().parents[2] / "scripts" / "ops" / "u5_delete_wrapper.example.json").read_text(encoding="utf-8"))
    ledger = tmp_path / "ledger.txt"
    marker = tmp_path / "ledger.sha"
    known = tmp_path / "known_hosts"

    def wrong(**kwargs):
        return {"ip": kwargs["ip"], "fingerprint": "SHA256:other", "machine_id_hash12": "exampleprod01"}

    result = wrapper.prepare_delete(config, "prod", ledger=ledger, marker=marker, known_hosts=known,
                                     runner=wrong, encrypt=lambda raw: raw)
    assert result["reason"] == "destination_mismatch"
    assert "StrictHostKeyChecking=yes" in known.read_text(encoding="utf-8") or known.exists()

    config["labels"]["restore"]["ip"] = config["labels"]["prod"]["ip"]
    with pytest.raises(ValueError):
        wrapper._entry(config, "restore")


def test_wrapper_blocks_open_ledger_and_skips_withdrawal(tmp_path):
    wrapper = _wrapper()
    ledger = tmp_path / "ledger.txt"
    wrapper.append_stage(ledger, "R1", 7, "실행시작", False)
    assert wrapper.last_stage(ledger) == "실행시작"
    config = {"labels": {"prod": {"ip": "203.0.113.10", "host_key_fingerprint": "SHA256:example-prod-fingerprint", "machine_id_hash12": "exampleprod01"}}}
    result = wrapper.prepare_delete(
        config, "prod", ledger=ledger, marker=tmp_path / "m", known_hosts=tmp_path / "k",
        runner=lambda **kwargs: kwargs, encrypt=lambda raw: raw,
    )
    assert result["reason"] == "ledger_open"
    wrapper.append_stage(ledger, "R1", 7, "완료", True)
    wrapper.append_stage(ledger, "R2", 8, "철회", False)
    wrapper.append_stage(ledger, "R3", 9, "실행시작", False)
    targets = wrapper.reapply_targets(ledger)
    assert {item["user_id"] for item in targets} == {7, 9}


def test_wrapper_writes_start_before_the_script_and_blocks_a_bad_copy(tmp_path):
    wrapper = _wrapper()
    config = {"labels": {"prod": {
        "ip": "203.0.113.10", "host_key_fingerprint": "SHA256:example-prod-fingerprint",
        "machine_id_hash12": "exampleprod01",
    }, "restore": {
        "ip": "203.0.113.20", "host_key_fingerprint": "SHA256:example-restore-fingerprint",
        "machine_id_hash12": "exampleres02",
    }}}
    ledger = tmp_path / "ledger.txt"
    marker = tmp_path / "ledger.sha"
    called = {"n": 0}

    def runner(**kwargs):
        return {"ip": "203.0.113.10", "fingerprint": "SHA256:example-prod-fingerprint", "machine_id_hash12": "exampleprod01"}

    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    blocked = wrapper.execute_delete(
        config, "prod", receipt="R9", user_id=9, ledger=blocker / "ledger.txt", marker=marker,
        known_hosts=tmp_path / "known", runner=runner, encrypt=lambda raw: raw,
        script=lambda: called.__setitem__("n", called["n"] + 1),
    )
    assert blocked["reason"] == "ledger_write_failed"
    assert called["n"] == 0

    def script():
        called["n"] += 1
        return {"ok": True, "committed": True, "reason": "deleted"}

    done = wrapper.execute_delete(
        config, "prod", receipt="R9", user_id=9, ledger=ledger, marker=marker,
        known_hosts=tmp_path / "known", runner=runner, encrypt=lambda raw: (_ for _ in ()).throw(OSError("copy")),
        script=script,
    )
    assert done["called"] and done["committed"] and done["copied"] is False
    assert wrapper.last_stage(ledger) == "완료"
    again = wrapper.prepare_delete(
        config, "prod", ledger=ledger, marker=marker, known_hosts=tmp_path / "known2",
        runner=runner, encrypt=lambda raw: raw,
    )
    assert again["reason"] == "copy_mismatch"
    plan = wrapper.reapply(
        ledger,
        user_exists=lambda user_id: user_id == 9,
        run_delete=lambda item: {"ok": False, "reason": "in_progress", "unclear": item["stage"] == "실행시작"},
    )
    assert plan["open_service"] is False


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "u5_free_delete.py"
    spec = importlib.util.spec_from_file_location("u5_free_delete", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_service_start_parser_refuses_blank_and_reads_systemd_text():
    parse_started = _script().parse_started
    assert parse_started("") is None
    assert parse_started("ActiveEnterTimestamp=") is None
    parsed = parse_started("ActiveEnterTimestamp=Mon 2026-11-30 02:16:16 UTC")
    assert parsed.year == 2026 and parsed.tzinfo is not None


def test_machine_id_file_must_be_readable(tmp_path):
    assert machine_hash12(tmp_path / "missing") is None
    path = tmp_path / "machine-id"
    path.write_text("abc\n", encoding="utf-8")
    assert len(machine_hash12(path)) == 12
