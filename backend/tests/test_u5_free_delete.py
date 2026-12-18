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


def _ready(wrapper, ledger, marker, known, receipt="R1", user_id=7):
    wrapper.append_stage(ledger, receipt, user_id, "본인확인완료", False)
    wrapper.append_stage(ledger, receipt, user_id, "삭제승인", False)
    marker.write_text(wrapper.ledger_digest(ledger), encoding="utf-8")
    known.write_text("203.0.113.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyOnly\n", encoding="utf-8")


def test_wrapper_refuses_a_different_destination_or_same_restore_ip(tmp_path):
    wrapper = _wrapper()
    config = json.loads((Path(__file__).resolve().parents[2] / "scripts" / "ops" / "u5_delete_wrapper.example.json").read_text(encoding="utf-8"))
    ledger = tmp_path / "ledger.txt"
    marker = tmp_path / "ledger.sha"
    known = tmp_path / "known_hosts"
    _ready(wrapper, ledger, marker, known)
    seen = {}

    def wrong(args):
        seen["args"] = args
        return {"ip": "198.51.100.9", "machine_id_hash12": "exampleprod01", "database": "ch2_platform"}

    result = wrapper.prepare_delete(
        config, "prod", receipt="R1", user_id=7, ledger=ledger, marker=marker, known_hosts=known, runner=wrong,
    )
    assert result["reason"] == "destination_mismatch"
    assert "StrictHostKeyChecking=yes" in seen["args"]
    assert seen["args"][-2].endswith("@203.0.113.10")
    assert "--database-url" not in seen["args"][-1]
    config["labels"]["restore"]["ip"] = config["labels"]["prod"]["ip"]
    with pytest.raises(ValueError):
        wrapper._entry(config, "restore")


def test_wrapper_blocks_open_ledger_and_skips_withdrawal(tmp_path):
    wrapper = _wrapper()
    ledger = tmp_path / "ledger.txt"
    wrapper.append_stage(ledger, "R1", 7, "본인확인완료", False)
    wrapper.append_stage(ledger, "R1", 7, "삭제승인", False)
    wrapper.append_stage(ledger, "R1", 7, "실행시작", False)
    assert wrapper.last_stage(ledger) == "실행시작"
    config = {"labels": {"prod": {
        "ip": "203.0.113.10", "host_key_fingerprint": "SHA256:example-prod-fingerprint",
        "machine_id_hash12": "exampleprod01", "database_name": "ch2_platform",
    }}}
    result = wrapper.prepare_delete(
        config, "prod", receipt="R1", user_id=7, ledger=ledger, marker=tmp_path / "m",
        known_hosts=tmp_path / "k", runner=lambda args: {},
    )
    assert result["reason"] == "ledger_open"
    wrapper.append_stage(ledger, "R1", 7, "완료", True)
    wrapper.append_stage(ledger, "R2", 8, "본인확인완료", False)
    wrapper.append_stage(ledger, "R2", 8, "철회", False)
    wrapper.append_stage(ledger, "R3", 9, "본인확인완료", False)
    wrapper.append_stage(ledger, "R3", 9, "삭제승인", False)
    wrapper.append_stage(ledger, "R3", 9, "실행시작", False)
    targets = wrapper.reapply_targets(ledger)
    assert {item["user_id"] for item in targets} == {7, 9}
    with pytest.raises(ValueError):
        wrapper.append_stage(ledger, "R2", 8, "실행시작", False)


def test_wrapper_writes_start_before_the_script_and_blocks_a_bad_copy(tmp_path):
    wrapper = _wrapper()
    config = {"labels": {"prod": {
        "ip": "203.0.113.10", "host_key_fingerprint": "SHA256:example-prod-fingerprint",
        "machine_id_hash12": "exampleprod01", "database_name": "ch2_platform",
    }, "restore": {
        "ip": "203.0.113.20", "host_key_fingerprint": "SHA256:example-restore-fingerprint",
        "machine_id_hash12": "exampleres02", "database_name": "ch2_platform",
    }}}
    ledger = tmp_path / "ledger.txt"
    marker = tmp_path / "ledger.sha"
    known = tmp_path / "known"
    called = {"n": 0}

    def runner(args):
        body = {"ok": True, "reason": "ready", "server_id": "exampleprod01", "database": "ch2_platform"}
        return {"ip": "203.0.113.10", "stdout": json.dumps(body)}

    blocked = wrapper.execute_delete(
        config, "prod", receipt="R9", user_id=9, ledger=ledger, marker=marker,
        known_hosts=known, runner=runner, encrypt=lambda raw: raw,
        script=lambda: called.__setitem__("n", called["n"] + 1),
    )
    assert blocked["reason"] == "identity_missing"
    assert called["n"] == 0
    _ready(wrapper, ledger, marker, known, receipt="R9", user_id=9)
    real_append = wrapper.append_stage

    def refuse_start(path, receipt, user_id, stage, committed):
        if stage == "실행시작":
            raise OSError("read only")
        return real_append(path, receipt, user_id, stage, committed)

    wrapper.append_stage = refuse_start
    blocked = wrapper.execute_delete(
        config, "prod", receipt="R9", user_id=9, ledger=ledger, marker=marker,
        known_hosts=known, runner=runner, encrypt=lambda raw: raw,
        script=lambda: called.__setitem__("n", called["n"] + 1),
    )
    wrapper.append_stage = real_append
    assert blocked["reason"] == "ledger_write_failed"
    assert blocked["called"] is False
    assert called["n"] == 0

    def script():
        called["n"] += 1
        return {"ok": True, "committed": True, "reason": "deleted"}

    done = wrapper.execute_delete(
        config, "prod", receipt="R9", user_id=9, ledger=ledger, marker=marker,
        known_hosts=known, runner=runner, encrypt=lambda raw, dest: (_ for _ in ()).throw(OSError("copy")),
        script=script,
    )
    assert done["called"] and done["committed"] and done["copied"] is False
    assert wrapper.last_stage(ledger) == "완료"
    again = wrapper.prepare_delete(
        config, "prod", receipt="R9", user_id=9, ledger=ledger, marker=marker,
        known_hosts=known, runner=runner,
    )
    assert again["reason"] == "copy_mismatch"
    plan = wrapper.reapply_accounts(
        ledger,
        invoke=lambda item, execute: {"ok": False, "reason": "in_progress", "committed": False},
        write_report=lambda rows: True,
    )
    assert plan["open_service"] is False
    assert plan["rows"][0]["class"] == "막힘"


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


def test_s1_rejects_a_database_argument_and_a_server_test_url(monkeypatch, tmp_path):
    script = _script()
    from app.platform import free_delete
    assert script.main(["--database-url", "postgresql://localhost/db", "--user", "1"]) == 2
    assert script.main(["--database", "ch2_platform", "--user", "1"]) == 2
    monkeypatch.setenv("U5_TEST_DATABASE_URL", "postgresql://localhost/ch2_platform_u5review")
    monkeypatch.setattr(free_delete, "on_server", lambda: True)
    machine = tmp_path / "machine-id"
    machine.write_text("abc\n", encoding="utf-8")
    refused = script.main([
        "--user", "1", "--receipt", "R", "--label", "TEST",
        "--phrase", "삭제 R 1 TEST ch2_platform_u5review", "--machine-id-file", str(machine),
    ])
    assert refused == 2
    monkeypatch.setattr(free_delete, "on_server", lambda: False)
    missing = script.main([
        "--user", "1", "--receipt", "R", "--label", "lab",
        "--phrase", "삭제 R 1 lab ch2_platform_u5review", "--machine-id-file", str(machine),
    ])
    assert missing == 2


def test_request_user_rejects_different_cookie_and_bearer(monkeypatch):
    from starlette.requests import Request
    from app.ai.allowances import request_user

    def decode(token):
        return {"sub": "1"} if "cookie" in token else {"sub": "2"}

    monkeypatch.setattr("app.platform.deps.decode_access_token", decode)
    called = {"n": 0}

    def factory():
        called["n"] += 1
        raise AssertionError("member db")

    monkeypatch.setattr("app.platform.db.get_platform_session_factory", factory)
    request = Request({"type": "http", "headers": [
        (b"cookie", b"ch2_session=cookie-token"),
        (b"authorization", b"Bearer bearer-token"),
    ], "path": "/api/ai/chat"})
    with pytest.raises(HTTPException) as exc:
        request_user(request)
    assert exc.value.status_code == 401 and called["n"] == 0
    monkeypatch.setattr("app.platform.deps.decode_access_token", lambda token: {"sub": "1"})
    monkeypatch.setattr("app.platform.jwt_util.decode_access_token", lambda token: {"sub": "1"})
    monkeypatch.setattr("app.platform.db.get_platform_session_factory", lambda: None)
    same = Request({"type": "http", "headers": [
        (b"cookie", b"ch2_session=cookie-token"),
        (b"authorization", b"Bearer cookie-token"),
    ], "path": "/api/ai/chat"})
    with pytest.raises(HTTPException) as exc:
        request_user(same)
    assert exc.value.status_code == 503


def test_pin_host_writes_an_openssh_line_and_rejects_a_different_fingerprint(tmp_path):
    import shutil
    import subprocess
    wrapper = _wrapper()
    ssh_keygen = shutil.which("ssh-keygen") or r"C:\Windows\System32\OpenSSH\ssh-keygen.exe"
    key = tmp_path / "id_ed25519"
    subprocess.run([ssh_keygen, "-q", "-t", "ed25519", "-f", str(key), "-N", ""], check=True)
    kind, blob, *_rest = (key.with_suffix(".pub")).read_text(encoding="utf-8").split()
    fingerprint = wrapper.fingerprint_sha256(blob)
    entry = {"ip": "203.0.113.10", "host_key_fingerprint": fingerprint}
    known = tmp_path / "known_hosts"
    pinned = wrapper.pin_host(entry, known, keyscan=lambda ip: f"{ip} {kind} {blob}\n")
    assert pinned["ok"] is True
    found = subprocess.run([ssh_keygen, "-F", "203.0.113.10", "-f", str(known)], capture_output=True, text=True)
    assert found.returncode == 0 and "203.0.113.10" in found.stdout
    other = tmp_path / "rejected"
    refused = wrapper.pin_host(
        {**entry, "host_key_fingerprint": "SHA256:not-the-key"}, other, keyscan=lambda ip: f"{ip} {kind} {blob}\n",
    )
    assert refused["reason"] == "fingerprint_mismatch"
    assert not other.exists()


def test_wrapper_cli_stays_on_the_mapped_host_and_blocks_withdrawal(tmp_path, monkeypatch):
    wrapper = _wrapper()
    monkeypatch.setenv("U5_LEDGER_DIR", str(tmp_path))
    example = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "u5_delete_wrapper.example.json"
    (tmp_path / "wrapper.json").write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    ledger = tmp_path / "ledger.txt"
    marker = tmp_path / "ledger.sha"
    known = tmp_path / "known_hosts_prod"
    _ready(wrapper, ledger, marker, known)
    seen = []

    def runner(args):
        seen.append(args)
        body = {"ok": True, "committed": False, "server_id": "exampleprod01", "database": "ch2_platform", "reason": "ready"}
        return {"stdout": json.dumps(body)}

    assert wrapper.main(["dry-run", "--label", "prod", "--receipt", "R1", "--user", "7"], runner=runner) == 0
    assert seen[0][-2].endswith("@203.0.113.10")
    assert "--database-url" not in seen[0][-1] and "203.0.113.20" not in seen[0][-1]
    assert wrapper.main(["dry-run", "--label", "prod", "--ip", "198.51.100.8", "--receipt", "R1", "--user", "7"], runner=runner) == 2
    wrapper.append_stage(ledger, "R8", 8, "본인확인완료", False)
    wrapper.append_stage(ledger, "R8", 8, "철회", False)
    marker.write_text(wrapper.ledger_digest(ledger), encoding="utf-8")
    assert wrapper.main(["execute", "--label", "prod", "--receipt", "R8", "--user", "8"], runner=runner, encrypt=lambda raw: None) == 2
    assert wrapper.main(["dry-run", "--label", "prod", "--receipt", "R0", "--user", "3"], runner=runner) == 2


def _stage_line(receipt, user_id, stage, committed="false"):
    return f"{receipt}\t{user_id}\t2026-11-30T10:00:00+09:00\t{stage}\t{committed}"


def _save_copy(raw, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)


def _run_reapply(wrapper, tmp_path, monkeypatch, lines, responses, encrypt=None):
    import contextlib
    import io

    ledger = tmp_path / "ledger.txt"
    ledger.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    before = ledger.read_bytes()
    config = {
        "labels": {"prod": {
            "ip": "203.0.113.10", "host_key_fingerprint": "SHA256:example-prod-fingerprint",
            "machine_id_hash12": "exampleprod01", "database_name": "ch2_platform",
        }},
    }
    (tmp_path / "wrapper.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("U5_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("U5_WRAPPER_CONFIG", str(tmp_path / "wrapper.json"))
    pending = list(responses)
    calls = []

    def runner(args):
        remote = args[-1]
        calls.append(remote)
        payload = pending.pop(0)
        if isinstance(payload, dict) and "stdout" in payload and "ok" not in payload:
            return payload
        payload = {"server_id": "exampleprod01", "database": "ch2_platform", **payload}
        return {"stdout": json.dumps(payload)}

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = wrapper.main(
            ["reapply", "--label", "prod"], runner=runner,
            encrypt=encrypt or _save_copy, copy_root=tmp_path / "copies",
        )
    return {
        "code": code,
        "body": json.loads(buf.getvalue()),
        "calls": calls,
        "same_ledger": ledger.read_bytes() == before,
        "report": next(tmp_path.glob("reapply_*.txt")).read_text(encoding="utf-8"),
    }


def test_reapply_opens_only_after_the_delete_commits(tmp_path, monkeypatch):
    wrapper = _wrapper()
    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"ok": True, "committed": False, "reason": "ready"},
        {"ok": True, "committed": True, "reason": "deleted"},
    ])
    assert done["code"] == 0
    assert done["body"]["open_service"] is True
    assert done["body"]["rows"][0]["class"] == "커밋 확인"
    assert "--apply" not in done["calls"][0] and "--apply" in done["calls"][1]
    assert "--reapply" in done["calls"][0] and "--reapply" in done["calls"][1]
    assert done["same_ledger"] is True
    assert "R1\t7\t커밋 확인\ttrue\tdeleted" in done["report"]
    assert (tmp_path / (next(tmp_path.glob("reapply_*.txt")).name + ".sha")).is_file()


def test_reapply_blocks_when_execute_does_not_commit(tmp_path, monkeypatch):
    wrapper = _wrapper()
    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"ok": True, "committed": False, "reason": "ready"},
        {"ok": True, "committed": False, "reason": "deleted"},
    ])
    assert done["code"] != 0
    assert done["body"]["open_service"] is False
    assert done["body"]["rows"][0]["class"] == "막힘"


def test_reapply_skips_execute_when_the_user_is_already_gone(tmp_path, monkeypatch):
    wrapper = _wrapper()
    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"ok": False, "committed": False, "reason": "absent"},
    ])
    assert done["code"] == 0
    assert done["body"]["open_service"] is True
    assert done["calls"] and "--apply" not in done["calls"][0]
    assert done["body"]["rows"][0]["class"] == "재적용 불필요(삭제 유지)"


def test_reapply_blocks_when_s1_refuses(tmp_path, monkeypatch):
    wrapper = _wrapper()
    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"ok": False, "committed": False, "reason": "payment_trace"},
    ])
    assert done["code"] != 0
    assert done["body"]["open_service"] is False
    assert len(done["calls"]) == 1
    assert done["body"]["rows"][0]["class"] == "막힘"


def test_reapply_blocks_on_a_missing_or_broken_response(tmp_path, monkeypatch):
    wrapper = _wrapper()
    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"stdout": ""},
    ])
    assert done["code"] != 0
    assert done["body"]["rows"][0]["class"] == "막힘"
    broken = tmp_path / "broken"
    broken.mkdir()
    done = _run_reapply(wrapper, broken, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"stdout": "not-json"},
    ])
    assert done["body"]["rows"][0]["class"] == "막힘"
    assert done["body"]["open_service"] is False


def test_reapply_asks_the_operator_when_only_the_start_was_recorded(tmp_path, monkeypatch):
    wrapper = _wrapper()
    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "실행시작")], [])
    assert done["calls"] == []
    assert done["code"] != 0
    assert done["body"]["open_service"] is False
    assert done["body"]["rows"][0]["class"] == "운영자 확인 필요"
    assert "운영자 확인 필요" in done["report"]


def test_reapply_leaves_a_withdrawn_user_out(tmp_path, monkeypatch):
    wrapper = _wrapper()
    done = _run_reapply(wrapper, tmp_path, monkeypatch, [
        _stage_line("R8", 8, "철회"),
        _stage_line("R1", 7, "완료", "true"),
    ], [{"ok": False, "committed": False, "reason": "absent"}])
    assert [row["user_id"] for row in done["body"]["rows"]] == [7]
    assert done["body"]["open_service"] is True
    assert "R8" not in done["report"]


def test_reapply_blocks_when_the_copy_cannot_be_written(tmp_path, monkeypatch):
    wrapper = _wrapper()

    def refuse(raw, dest):
        raise OSError("copy")

    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"ok": True, "committed": False, "reason": "ready"},
        {"ok": True, "committed": True, "reason": "deleted"},
    ], encrypt=refuse)
    assert done["body"]["rows"][0]["class"] == "커밋 확인"
    assert done["body"]["open_service"] is False
    assert done["code"] != 0
    assert done["same_ledger"] is True


def test_copy_check_stays_on_the_ledger_marker(tmp_path):
    wrapper = _wrapper()
    ledger = tmp_path / "ledger.txt"
    ledger.write_bytes(b"ledger\n")
    marker = tmp_path / "ledger.sha"
    marker.write_text(wrapper.ledger_digest(ledger), encoding="utf-8")
    (tmp_path / "reapply_20261130T120000.txt.sha").write_text("other\n", encoding="utf-8")
    (tmp_path / "reapply_20261130T120000.txt.gpg").write_bytes(b"cipher")
    assert wrapper.copy_matches(ledger, marker) is True


def test_reapply_rejects_an_encrypt_that_writes_nothing(tmp_path, monkeypatch):
    wrapper = _wrapper()

    def noop(raw, dest):
        return None

    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"ok": True, "committed": False, "reason": "ready"},
        {"ok": True, "committed": True, "reason": "deleted"},
    ], encrypt=noop)
    assert done["body"]["copied"] is False
    assert done["body"]["open_service"] is False
    assert done["code"] != 0
    assert list((tmp_path / "copies").glob("*.gpg")) == []


def test_reapply_rejects_an_encrypt_that_changes_the_ledger_copy(tmp_path, monkeypatch):
    wrapper = _wrapper()
    copies = tmp_path / "copies"
    copies.mkdir()
    original = b"original-ledger-cipher"
    (copies / "ledger.txt.gpg").write_bytes(original)

    def clobber(raw, dest):
        dest.write_bytes(b"report-cipher")
        (dest.parent / "ledger.txt.gpg").write_bytes(b"changed-ledger-copy")

    done = _run_reapply(wrapper, tmp_path, monkeypatch, [_stage_line("R1", 7, "완료", "true")], [
        {"ok": True, "committed": False, "reason": "ready"},
        {"ok": True, "committed": True, "reason": "deleted"},
    ], encrypt=clobber)
    assert done["body"]["copied"] is False
    assert done["body"]["open_service"] is False
    assert done["code"] != 0
    assert (copies / "ledger.txt.gpg").read_bytes() != original


def test_default_encrypt_writes_the_report_beside_the_ledger_copy(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    import tempfile

    gpg = r"C:\Program Files\Git\usr\bin\gpg.exe"
    home = Path(tempfile.mkdtemp(prefix="u5gpg"))
    drive = home.drive.rstrip(":").lower()
    rest = home.as_posix().split(":", 1)[1]
    monkeypatch.setenv("GNUPGHOME", f"/{drive}{rest}")
    monkeypatch.setenv("PATH", str(Path(gpg).parent) + os.pathsep + os.environ.get("PATH", ""))
    try:
        made = subprocess.run(
            [gpg, "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
             "--quick-gen-key", "ch2-platform-backup-2026", "rsa2048", "encrypt", "0"],
            capture_output=True,
        )
        assert made.returncode == 0, made.stderr.decode("utf-8", "replace")[-400:]
        listed = subprocess.run(
            [gpg, "--batch", "--with-colons", "--list-keys", "ch2-platform-backup-2026"],
            check=True, capture_output=True, text=True,
        )
        fingerprint = next(line.split(":")[9] for line in listed.stdout.splitlines() if line.startswith("fpr:"))
        subprocess.run(
            [gpg, "--batch", "--import-ownertrust"],
            input=f"{fingerprint}:6:\n", text=True, check=True, capture_output=True,
        )
        wrapper = _wrapper()
        copies = tmp_path / "copies"
        copies.mkdir()
        ledger = tmp_path / "ledger.txt"
        ledger.write_bytes(b"ledger-body\n")
        assert wrapper.write_copy(ledger, tmp_path / "ledger.sha", wrapper._encrypt, copies / "ledger.txt.gpg")
        ledger_gpg = (copies / "ledger.txt.gpg").read_bytes()
        assert len(ledger_gpg) > 0
        plain = subprocess.run(
            [gpg, "--batch", "--decrypt", wrapper._gpg_path(copies / "ledger.txt.gpg")],
            check=True, capture_output=True,
        ).stdout
        assert plain == b"ledger-body\n"
        report = tmp_path / "reapply_20261130T120000.txt"
        report.write_bytes("R1\t7\t커밋 확인\ttrue\n".encode("utf-8"))
        assert wrapper.write_copy(
            report, tmp_path / "reapply.sha", wrapper._encrypt,
            copies / "reapply_20261130T120000.txt.gpg", ledger_gpg=copies / "ledger.txt.gpg",
        )
        assert (copies / "reapply_20261130T120000.txt.gpg").stat().st_size > 0
        assert (copies / "ledger.txt.gpg").read_bytes() == ledger_gpg
        report_plain = subprocess.run(
            [gpg, "--batch", "--decrypt", wrapper._gpg_path(copies / "reapply_20261130T120000.txt.gpg")],
            check=True, capture_output=True,
        ).stdout
        assert report_plain == report.read_bytes()
    finally:
        shutil.rmtree(home, ignore_errors=True)
