"""PAY-P6B: PC 래퍼(scripts/ops/u5_delete_wrapper.py)가 platform_paid_delete.py만 부르고 삭제 장부를 쓴다.

ssh·gpg·keyscan은 대역이다. 장부 폴더는 tmp_path(U5_LEDGER_DIR·U5_WRAPPER_CONFIG). D:\\CH2_backup·G:\\는 건드리지 않는다.
끝에서 끝까지 시험은 격리 PostgreSQL(CH2_TEST_PG_URL)에 P6A 시험과 같은 방식으로 DB를 만들고, 가짜 ssh가
조립된 원격 문자열을 셸처럼 나눠 실제 platform_paid_delete.py를 부른다(토스는 대역).
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]
WRAPPER_PATH = ROOT / "scripts" / "ops" / "u5_delete_wrapper.py"
EXAMPLE = ROOT / "scripts" / "ops" / "u5_delete_wrapper.example.json"
SERVER = "exampleprod01"
DATABASE = "ch2_platform"
IP = "203.0.113.10"
FP_A = "a" * 64
FP_B = "b" * 64
PHRASE = "청구중단 R1 7 prod ch2_platform 구독0123456789ab"
# 공백·한글·따옴표·$·;·백틱이 든 문구. 셸이 해석하면 tmp 폴더에 marker 파일이 생긴다(해석되면 안 된다).
NASTY = "삭제 R1 7 prod ch2_platform 결제0123456789ab 'x' \"y\" $(touch marker) ; touch marker2 `touch marker3` $HOME"


def _wrapper():
    spec = importlib.util.spec_from_file_location("u5_delete_wrapper_p6b", WRAPPER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


W = _wrapper()


# ---------------------------------------------------------------- 대역

def _save(raw, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)


def _refuse(raw, dest):
    raise OSError("copy")


def _server(command, **extra):
    body = {"ok": True, "command": command, "committed": False, "reason": "ready", "user_id": 7,
            "receipt": "R1", "label": "prod", "database": DATABASE, "server_id": SERVER}
    body.update(extra)
    return body


def _parts(remote: str) -> list[str]:
    head, tail = remote.split("&&", 1)
    assert head.strip() == "cd /opt/ch2_Macro/backend"
    return shlex.split(tail)


def _command(remote: str) -> str:
    return _parts(remote)[2]


class Fake:
    """가짜 ssh. responses의 항목은 dict(서버 출력), str(그대로 stdout), 또는 parts를 받는 함수."""

    def __init__(self, ledger: Path, *responses):
        self.ledger = ledger
        self.pending = list(responses)
        self.calls: list[list[str]] = []
        self.remotes: list[str] = []
        self.ledger_at_call: list[str] = []

    def __call__(self, args):
        self.calls.append(args)
        self.remotes.append(args[-1])
        self.ledger_at_call.append(self.ledger.read_text(encoding="utf-8") if self.ledger.exists() else "")
        item = self.pending.pop(0)
        if callable(item):
            item = item(_parts(args[-1]))
        if isinstance(item, str):
            return {"stdout": item}
        return {"stdout": json.dumps(item, ensure_ascii=False) + "\n"}


def _no_remote(args):
    raise AssertionError(f"remote called: {args}")


@pytest.fixture
def box(tmp_path, monkeypatch):
    root = tmp_path / "ledger"
    root.mkdir()
    config = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    (root / "wrapper.json").write_text(json.dumps(config), encoding="utf-8")
    (root / "known_hosts_prod").write_text(f"{IP} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyOnly\n",
                                            encoding="utf-8")
    monkeypatch.setenv("U5_LEDGER_DIR", str(root))
    monkeypatch.setenv("U5_WRAPPER_CONFIG", str(root / "wrapper.json"))
    copies = tmp_path / "copies"

    class Box:
        ledger = root / "ledger.txt"
        marker = root / "ledger.sha"
        gpg = copies / "ledger.txt.gpg"

        @staticmethod
        def run(*argv, runner=None, encrypt=_save, now=None, label="prod", receipt="R1", user=7):
            out = io.StringIO()
            full = [*argv, "--label", label]
            if receipt is not None:
                full += ["--receipt", receipt]
            if user is not None:
                full += ["--user", str(user)]
            with contextlib.redirect_stdout(out):
                code = W.main(full, runner=runner or _no_remote, encrypt=encrypt, copy_root=copies, now=now)
            text_out = out.getvalue()
            assert text_out.count("\n") == 1 and "Traceback" not in text_out
            body = json.loads(text_out)
            assert code == (0 if body.get("ok") else 2)
            return code, body

        @staticmethod
        def lines():
            return [W.parse_line(line) for line in Box.ledger.read_text(encoding="utf-8").splitlines() if line]

        @staticmethod
        def records(kind):
            return [row for row in Box.lines() if row["stage"] == kind]

        @staticmethod
        def ready(approve=True, receipt="R1", user=7, received="2026-12-10"):
            assert Box.run("confirm-identity", "--received", received, receipt=receipt, user=user)[0] == 0
            if approve:
                assert Box.run("approve", receipt=receipt, user=user)[0] == 0

    return Box


# ---------------------------------------------------------------- 1. 원격 명령 문자열

def test_remote_command_is_only_the_p6_script_and_quotes_each_argument():
    for command in ("stop", "delete", "release-stuck"):
        remote = W.remote_command("prod", command, receipt="R1", user_id=7, extra=["--apply", "--confirm", NASTY])
        parts = _parts(remote)
        assert parts[:3] == [".venv/bin/python", "scripts/platform_paid_delete.py", command]
        assert parts[parts.index("--machine-id-file") + 1] == "/etc/machine-id"
        assert parts[-2:] == ["--confirm", NASTY]
        assert "u5_free_delete" not in remote and "-m" not in parts
    source = WRAPPER_PATH.read_text(encoding="utf-8")
    assert "u5_free_delete" not in source and "--execute" not in source and "--phrase" not in source
    with pytest.raises(ValueError):
        W.remote_command("prod", "delete", receipt="R1", user_id=7, extra=["--database-url=postgresql://x"])
    with pytest.raises(ValueError):
        W.remote_command("prod", "delete", receipt="R1", user_id=7, extra=["--database", "x"])
    with pytest.raises(ValueError):
        W.remote_command("prod", "recover", receipt="R1", user_id=7)


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh 없음")
def test_remote_confirm_stays_one_argument_in_a_real_shell(tmp_path):
    remote = W.remote_command("prod", "delete", receipt="R1", user_id=7, extra=["--apply", "--confirm", NASTY])
    tail = remote.split("&&", 1)[1]
    probe = subprocess.run(
        ["sh", "-c", f"set -- {tail}; for a in \"$@\"; do printf '%s\\n' \"$a\"; done"],
        cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    args = probe.stdout.splitlines()
    assert args[-1] == NASTY and args[-2] == "--confirm"
    assert list(tmp_path.iterdir()) == []


def test_connection_arguments_are_refused_before_anything(box):
    for argv in (["dry-run", "--database-url=postgresql://x"], ["dry-run", "--database", "x"],
                 ["dry-run", "--ip", "198.51.100.8"], ["stop-preview", "--host", "x"],
                 ["execute", "--destination", "x"]):
        code, body = box.run(*argv)
        assert body["reason"] == "destination_argument"
    assert not box.ledger.exists()
    code, body = box.run("recover")
    assert body["reason"] == "bad_arguments"


def test_each_command_sends_the_right_p6_command(box):
    box.ready()
    fake = Fake(box.ledger,
                _server("stop", confirm=PHRASE),
                _server("release-stuck", count=0, reason="nothing_to_release", confirm=None),
                _server("delete", confirm="삭제 X", post_fp=FP_A, comment_fp=FP_B, blocks=[]))
    assert box.run("stop-preview", runner=fake)[0] == 0
    assert box.run("release-preview", "--service-started-at", "2026-12-17T14:05:49+00:00", runner=fake)[0] == 0
    assert box.run("dry-run", "--refund-from", "2026-12-18", runner=fake)[0] == 0
    assert [_command(r) for r in fake.remotes] == ["stop", "release-stuck", "delete"]
    release = _parts(fake.remotes[1])
    assert release[release.index("--service-started-at") + 1] == "2026-12-17T14:05:49+00:00"
    assert "--operator" not in release and "--reason" not in release
    assert "--refund-from" in _parts(fake.remotes[2])
    for args in fake.calls:
        assert args[:5] == ["ssh", "-o", "StrictHostKeyChecking=yes", "-o",
                            f"UserKnownHostsFile={box.ledger.parent / 'known_hosts_prod'}"]
        assert args[5] == f"ubuntu@{IP}"


@pytest.mark.parametrize("output,reason", [
    ("", "remote_unreadable"),
    ("   \n", "remote_unreadable"),
    ("Traceback (most recent call last):\n  boom", "remote_unreadable"),
    ('{"ok": true}\n{"ok": true}', "remote_unreadable"),
    ("[1, 2]", "remote_unreadable"),
    (json.dumps(_server("stop", server_id="otherserver1")), "machine_id_mismatch"),
    (json.dumps(_server("stop", database="ch2_other")), "database_mismatch"),
    (json.dumps({k: v for k, v in _server("stop").items() if k != "server_id"}), "machine_id_mismatch"),
    (json.dumps(_server("stop", user_id=8)), "remote_mismatch"),
])
def test_unreadable_or_foreign_output_is_refused(box, output, reason):
    box.ready(approve=False)
    code, body = box.run("stop-preview", runner=Fake(box.ledger, output))
    assert code == 2 and body["reason"] == reason
    assert box.records("막힘")[-1]["detail"] == f"stop {reason}"


def test_a_refusal_before_the_database_is_passed_through(box):
    box.ready(approve=False)
    code, body = box.run("stop-preview", runner=Fake(box.ledger,
                                                    {"ok": False, "committed": False, "reason": "bad_arguments"}))
    assert code == 2 and body["reason"] == "bad_arguments"
    assert box.records("막힘")[-1]["detail"] == "stop bad_arguments"


# ---------------------------------------------------------------- 2. stop

def test_stop_runs_before_approval_but_not_before_identity_or_after_withdrawal(box):
    code, body = box.run("stop-preview")
    assert body["reason"] == "identity_missing"
    code, body = box.run("stop", "--confirm", PHRASE)
    assert body["reason"] == "identity_missing"
    box.ready(approve=False)
    fake = Fake(box.ledger, _server("stop", confirm=PHRASE),
                _server("stop", committed=True, reason="stopped", confirm=None,
                        results=[{"sub": 12, "result": "removed", "key_fp": "34349e6113b8"}]))
    code, body = box.run("stop-preview", runner=fake)
    assert code == 0 and body["confirm"] == PHRASE and body["received"] == "2026-12-10" and body["due"] == "2026-12-20"
    code, body = box.run("stop", "--confirm", PHRASE, runner=fake)
    assert code == 0 and body["copied"] is True
    applied = _parts(fake.remotes[1])
    assert applied[-3:] == ["--apply", "--confirm", PHRASE]
    assert "--apply" not in _parts(fake.remotes[0])
    assert box.records("청구중단")[-1]["detail"] == "stopped 12:removed:34349e6113b8"
    assert box.records("청구중단")[-1]["committed"] == "true"
    assert box.run("withdraw")[0] == 0
    assert box.run("stop-preview")[1]["reason"] == "withdrawn"
    assert box.run("stop", "--confirm", PHRASE)[1]["reason"] == "withdrawn"


def test_stop_needs_the_confirm_phrase(box):
    box.ready(approve=False)
    assert box.run("stop")[1]["reason"] == "confirm_required"
    assert box.run("stop", "--confirm", "  ")[1]["reason"] == "confirm_required"
    assert box.run("stop-preview", "--confirm", PHRASE)[1]["reason"] == "bad_arguments"


def test_stop_writes_mixed_results_as_they_came(box):
    box.ready(approve=False)
    results = [
        {"sub": 11, "result": "removed", "key_fp": "0123456789ab"},
        {"sub": 12, "result": "none"},
        {"sub": 13, "result": "failed", "status": 400, "code": "INVALID"},
        {"sub": 14, "result": "unknown", "type": "ReadTimeout"},
        {"sub": 15, "result": "clear_failed"},
    ]
    fake = Fake(box.ledger, _server("stop", ok=False, committed=True, reason="key_not_removed", results=results,
                                    canceled=2, toss_calls=4))
    code, body = box.run("stop", "--confirm", PHRASE, runner=fake)
    assert code == 2 and body["reason"] == "key_not_removed" and body["results"] == results
    row = box.records("청구중단")[-1]
    assert row["detail"] == "key_not_removed 11:removed:0123456789ab,12:none,13:failed,14:unknown,15:clear_failed"
    assert row["committed"] == "true"
    assert W.removed_keys(box.ledger, "R1", 7) == {11: "0123456789ab"}


def test_stop_output_unreadable_is_recorded(box):
    box.ready(approve=False)
    code, body = box.run("stop", "--confirm", PHRASE, runner=Fake(box.ledger, ""))
    assert code == 2 and body["reason"] == "remote_unreadable"
    row = box.records("청구중단")[-1]
    assert row["detail"] == "remote_unreadable" and row["committed"] == "false"
    assert W.copy_matches(box.ledger, box.marker)


def test_stop_refused_before_toss_is_a_block_not_a_stop(box):
    box.ready(approve=False)
    fake = Fake(box.ledger, {"ok": False, "command": "stop", "committed": False, "reason": "confirm_mismatch"})
    code, body = box.run("stop", "--confirm", PHRASE, runner=fake)
    assert body["reason"] == "confirm_mismatch"
    assert box.records("청구중단") == []
    assert box.records("막힘")[-1]["detail"] == "stop confirm_mismatch 미확인"


def test_release_records_and_does_not_send_operator_or_reason(box):
    box.ready(approve=False)
    confirm = "예약풀기 R1 7 prod ch2_platform 요청e94f5240aa24"
    fake = Fake(box.ledger, _server("release-stuck", count=1, confirm=confirm),
                _server("release-stuck", committed=True, reason="released", released=1, count=1, confirm=None))
    assert box.run("release-preview", runner=fake)[1]["confirm"] == confirm
    code, body = box.run("release", "--confirm", confirm, runner=fake)
    assert code == 0 and body["released"] == 1
    for remote in fake.remotes:
        parts = _parts(remote)
        assert "--operator" not in parts and "--reason" not in parts
    assert _parts(fake.remotes[1])[-3:] == ["--apply", "--confirm", confirm]
    assert box.records("예약풀기")[-1]["detail"] == "released 1"


# ---------------------------------------------------------------- 3. 기록 줄이 끼어도 같다

def _write(path, rows):
    path.write_text("".join("\t".join(row) + "\n" for row in rows), encoding="utf-8")


def test_record_lines_do_not_change_stage_logic(tmp_path):
    stages = [
        ("R1", "7", "2026-12-01T00:00:00Z", "본인확인완료", "false", "접수일=2026-12-01"),
        ("R1", "7", "2026-12-01T00:00:01Z", "삭제승인", "false", ""),
        ("R2", "8", "2026-12-01T00:00:02Z", "본인확인완료", "false"),  # 옛 다섯 칸 줄
        ("R1", "7", "2026-12-01T00:00:03Z", "실행시작", "false", ""),
        ("R1", "7", "2026-12-01T00:00:04Z", "완료", "true", "deleted"),
        ("R2", "8", "2026-12-01T00:00:05Z", "철회", "false", ""),
        ("R3", "9", "2026-12-01T00:00:06Z", "본인확인완료", "false", ""),
        ("R3", "9", "2026-12-01T00:00:07Z", "삭제승인", "false", ""),
        ("R3", "9", "2026-12-01T00:00:08Z", "실행시작", "false", ""),
    ]
    records = [
        ("R1", "7", "x", "청구중단", "true", "stopped 1:removed:0123456789ab"),
        ("R2", "8", "x", "막힘", "false", "delete payment_open"),
        ("R3", "9", "x", "예약풀기", "true", "released 1"),
        ("R1", "7", "x", "막힘", "false", "delete key_left"),
    ]
    plain = tmp_path / "plain.txt"
    mixed = tmp_path / "mixed.txt"
    _write(plain, stages)
    merged = []
    for i, row in enumerate(stages):
        merged.append(row)
        merged.append(records[i % len(records)])
    merged.append(records[0])  # 맨 끝도 기록 줄
    _write(mixed, merged)
    for receipt, user in (("R1", 7), ("R2", 8), ("R3", 9)):
        assert W.stages_for(plain, receipt, user) == W.stages_for(mixed, receipt, user)
        assert W.approval_block(W.stages_for(plain, receipt, user)) == W.approval_block(
            W.stages_for(mixed, receipt, user))
    assert W.last_stage(plain) == W.last_stage(mixed) == "실행시작"
    assert W.open_entries(plain) == W.open_entries(mixed) == [("R3", "9")]
    assert W.reapply_targets(plain) == W.reapply_targets(mixed)
    assert {t["user_id"] for t in W.reapply_targets(mixed)} == {7, 9}
    with pytest.raises(ValueError):
        W.append_stage(mixed, "R2", 8, "실행시작", False)
    W.append_stage(mixed, "R3", 9, "실패", False, "busy")
    W.append_record(mixed, "R3", 9, "막힘", False, "delete busy")
    W.append_stage(mixed, "R3", 9, "실행시작", False)  # 실패 → 실행시작(기록 줄이 끼어도)
    assert W.open_entries(mixed) == [("R3", "9")]


def test_ledger_open_counts_any_open_entry_not_just_the_last_line(box):
    box.ready(receipt="R1", user=7)
    W.append_stage(box.ledger, "R1", 7, "실행시작", False)
    box.ready(approve=False, receipt="R2", user=8)  # 뒤에 다른 접수의 줄이 와도
    W.append_record(box.ledger, "R2", 8, "막힘", False, "stop busy")
    box.marker.write_text(W.ledger_digest(box.ledger), encoding="utf-8")
    for argv in (("stop-preview",), ("stop", "--confirm", PHRASE), ("release-preview",),
                 ("release", "--confirm", "x"), ("dry-run",)):
        assert box.run(*argv, receipt="R2", user=8)[1]["reason"] == "ledger_open"
    code, body = box.run("execute", "--confirm", "x", "--post-fp", FP_A, "--comment-fp", FP_B,
                         receipt="R2", user=8)
    assert body["reason"] == "ledger_open"


def test_detail_never_carries_tabs_newlines_or_odd_characters(tmp_path):
    ledger = tmp_path / "l.txt"
    W.append_stage(ledger, "R1", 7, "본인확인완료", False, "a\tb\nc\r\nd;e|f\"g'h<i>")
    row = W.parse_line(ledger.read_text(encoding="utf-8").splitlines()[0])
    assert row["detail"] == "a b c d_e_f_g_h_i_"
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1
    with pytest.raises(ValueError):
        W.append_stage(ledger, "R\t1", 7, "본인확인완료", False)
    assert W.clean_detail("stopped 1:removed:0123456789ab 원장남김 접수일=2026-12-01") == \
        "stopped 1:removed:0123456789ab 원장남김 접수일=2026-12-01"


def test_bad_receipt_or_user_is_refused_by_the_wrapper(box):
    assert box.run("confirm-identity", receipt="R 1")[1]["reason"] == "bad_arguments"
    assert box.run("confirm-identity", receipt="R1\tx")[1]["reason"] == "bad_arguments"
    assert box.run("confirm-identity", user=0)[1]["reason"] == "bad_arguments"
    assert box.run("confirm-identity", "--received", "2026-02-30")[1]["reason"] == "bad_arguments"
    assert box.run("dry-run", "--post-fp", "short", "--comment-fp", FP_B)[1]["reason"] == "bad_arguments"
    assert not box.ledger.exists()


# ---------------------------------------------------------------- 4. execute

def _delete_preview(**extra):
    body = {"confirm": NASTY, "post_fp": FP_A, "comment_fp": FP_B, "blocks": [],
            "refund_hint": {"refund_from": "2026-12-18", "hint_krw": 4000}}
    body.update(extra)
    return _server("delete", **body)


def test_execute_passes_confirm_fingerprints_and_options_unchanged(box):
    box.ready()
    fake = Fake(box.ledger, _delete_preview(), _delete_preview(committed=True, reason="deleted", confirm=None))
    code, body = box.run("execute", "--confirm", NASTY, "--post-fp", FP_A, "--comment-fp", FP_B,
                         "--refund-from", "2026-12-18", "--leave-open-ledger", runner=fake)
    assert code == 0 and body["stage"] == "완료" and body["copied"] is True
    preview_parts, apply_parts = _parts(fake.remotes[0]), _parts(fake.remotes[1])
    assert "--apply" not in preview_parts
    for parts in (preview_parts, apply_parts):
        assert parts[parts.index("--post-fp") + 1] == FP_A
        assert parts[parts.index("--comment-fp") + 1] == FP_B
        assert parts[parts.index("--refund-from") + 1] == "2026-12-18"
        assert "--leave-open-ledger" in parts
    assert apply_parts[-3:] == ["--apply", "--confirm", NASTY]
    # 실행시작은 반영 호출보다 먼저, 미리보기 때는 없다
    assert "실행시작" not in fake.ledger_at_call[0]
    assert fake.ledger_at_call[1].rstrip("\n").split("\n")[-1].split("\t")[3] == "실행시작"
    done = box.lines()[-1]
    assert done["stage"] == "완료" and done["committed"] == "true" and done["detail"] == "deleted 원장남김"
    assert NASTY not in box.ledger.read_text(encoding="utf-8")
    assert W.copy_matches(box.ledger, box.marker)


def test_execute_with_a_phrase_other_than_the_preview_does_not_start(box):
    box.ready()
    fake = Fake(box.ledger, _delete_preview())
    code, body = box.run("execute", "--confirm", "삭제 다른 문구", "--post-fp", FP_A, "--comment-fp", FP_B,
                         runner=fake)
    assert body["reason"] == "confirm_mismatch" and len(fake.remotes) == 1
    assert "실행시작" not in [row["stage"] for row in box.lines()]


def test_execute_needs_confirm_and_fingerprints(box):
    box.ready()
    assert box.run("execute", "--post-fp", FP_A, "--comment-fp", FP_B)[1]["reason"] == "confirm_required"
    assert box.run("execute", "--confirm", NASTY)[1]["reason"] == "fp_required"


def test_execute_refused_remotely_is_a_failure_and_can_run_again(box):
    box.ready()
    fake = Fake(box.ledger, _delete_preview(),
                {"ok": False, "command": "delete", "committed": False, "reason": "state_changed"},
                _delete_preview(), _delete_preview(committed=True, reason="deleted", confirm=None))
    args = ("execute", "--confirm", NASTY, "--post-fp", FP_A, "--comment-fp", FP_B)
    code, body = box.run(*args, runner=fake)
    assert code == 2 and body["reason"] == "state_changed" and body["stage"] == "실패"
    assert box.lines()[-1]["detail"] == "state_changed" and box.lines()[-1]["committed"] == "false"
    code, body = box.run(*args, runner=fake)
    assert code == 0 and body["stage"] == "완료"
    assert W.stages_for(box.ledger, "R1", 7)[-4:] == ["실행시작", "실패", "실행시작", "완료"]


def test_execute_blocked_by_the_preview_records_a_block_and_does_not_start(box):
    box.ready()
    fake = Fake(box.ledger, _server("delete", ok=False, reason="payment_open", blocks=["payment_open"],
                                    confirm="삭제 X", post_fp=FP_A, comment_fp=FP_B))
    code, body = box.run("execute", "--confirm", "삭제 X", "--post-fp", FP_A, "--comment-fp", FP_B, runner=fake)
    assert body["reason"] == "payment_open" and body["called"] is False and body["copied"] is True
    assert "실행시작" not in W.stages_for(box.ledger, "R1", 7)
    assert box.records("막힘")[-1]["detail"] == "delete payment_open"


_NO_ID = {"ok": False, "command": "delete"}


@pytest.mark.parametrize("output,reason", [
    ("", "remote_unreadable"),
    ("not json", "remote_unreadable"),
    ("Traceback (most recent call last):", "remote_unreadable"),
    (json.dumps(_server("delete", committed=True, reason="deleted", server_id="otherserver1")), "machine_id_mismatch"),
    (json.dumps(_server("delete", committed=True, reason="deleted", database="ch2_other")), "database_mismatch"),
    # 식별 없는 성공 / 커밋됐다는 거절 / 커밋 여부를 안 적은 거절(서버가 커밋 중에 죽은 꼴)
    (json.dumps({"ok": True, "committed": True, "reason": "deleted"}), "machine_id_mismatch"),
    (json.dumps({**_NO_ID, "committed": True, "reason": "internal_error"}), "internal_error"),
    (json.dumps({**_NO_ID, "reason": "internal_error type=OperationalError"}), "internal_error type=OperationalError"),
])
def test_execute_unreadable_leaves_the_ledger_open(box, output, reason):
    box.ready()
    fake = Fake(box.ledger, _delete_preview(), output)
    code, body = box.run("execute", "--confirm", NASTY, "--post-fp", FP_A, "--comment-fp", FP_B, runner=fake)
    assert code == 2 and body["reason"] == reason and body["stage"] == "실행시작"
    assert body["committed"] is None and "완료" not in W.stages_for(box.ledger, "R1", 7) and body["copied"] is True
    assert W.stages_for(box.ledger, "R1", 7)[-1] == "실행시작"
    assert W.copy_matches(box.ledger, box.marker)
    assert box.run("dry-run")[1]["reason"] == "ledger_open"
    assert box.run("stop-preview", receipt="R1")[1]["reason"] == "ledger_open"
    box.ready(approve=False, receipt="R2", user=8)
    assert box.run("stop-preview", receipt="R2", user=8)[1]["reason"] == "ledger_open"


def test_execute_function_keeps_the_old_order_with_a_given_script(box):
    """옛 execute_delete(script=...) 꼴: 실행시작 → script → 완료, 사본은 끝에 한 번."""
    box.ready()
    seen = {}

    def script():
        seen["stages"] = W.stages_for(box.ledger, "R1", 7)
        return {"ok": True, "committed": True, "reason": "deleted"}

    config = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    done = W.execute_delete(
        config, "prod", receipt="R1", user_id=7, ledger=box.ledger, marker=box.marker,
        known_hosts=box.ledger.parent / "known_hosts_prod", runner=Fake(box.ledger, _delete_preview()),
        encrypt=_save, script=script, gpg_path=box.gpg,
    )
    assert seen["stages"][-1] == "실행시작"
    assert done["stage"] == "완료" and done["copied"] is True


# ---------------------------------------------------------------- 5. reapply

def _reapply(box, *responses, encrypt=_save):
    fake = Fake(box.ledger, *responses)
    code, body = box.run("reapply", runner=fake, encrypt=encrypt, receipt=None, user=None)
    report = sorted(box.ledger.parent.glob("reapply_*.txt"))
    return code, body, fake, (report[-1].read_text(encoding="utf-8") if report else "")


def _done(ledger, receipt, user, *records):
    for stage in ("본인확인완료", "삭제승인"):
        W.append_stage(ledger, receipt, user, stage, False)
    for kind, committed, detail in records:
        W.append_record(ledger, receipt, user, kind, committed, detail)
    W.append_stage(ledger, receipt, user, "실행시작", False)
    W.append_stage(ledger, receipt, user, "완료", True, "deleted")


def _reapply_server(user, receipt, **extra):
    return _server("delete", user_id=user, receipt=receipt, **extra)


def test_reapply_collects_only_removed_fingerprints_last_wins(box):
    _done(box.ledger, "R1", 7,
          ("청구중단", True, "key_not_removed 11:removed:aaaaaaaaaaaa,12:failed"),
          ("청구중단", True, "stopped 12:removed:bbbbbbbbbbbb,13:none"),
          ("청구중단", False, "stopped 11:none,12:none"),
          ("청구중단", False, "remote_unreadable"),
          ("청구중단", True, "stopped 11:removed:cccccccccccc"),
          ("청구중단", True, "key_not_removed 13:failed:ffffffffffff,14:unknown:999999999999"))  # removed만 쓴다
    W.append_stage(box.ledger, "R2", 8, "본인확인완료", False)
    W.append_record(box.ledger, "R2", 8, "청구중단", True, "stopped 14:removed:dddddddddddd")
    W.append_record(box.ledger, "R9", 7, "청구중단", True, "stopped 15:removed:eeeeeeeeeeee")  # 다른 접수
    assert W.removed_keys(box.ledger, "R1", 7) == {11: "cccccccccccc", 12: "bbbbbbbbbbbb"}
    ready = _reapply_server(7, "R1", confirm="삭제 R1 7 prod ch2_platform 결제x 재적용", post_fp=FP_A, comment_fp=FP_B)
    code, body, fake, report = _reapply(box, ready, _reapply_server(7, "R1", committed=True, reason="deleted"))
    assert code == 0 and body["open_service"] is True and body["rows"][0]["class"] == "커밋 확인"
    for remote in fake.remotes:
        parts = _parts(remote)
        assert parts[2] == "delete" and "--reapply" in parts and "--leave-open-ledger" not in parts
        at = parts.index("--expect")
        assert parts[at + 1:at + 3] == ["11:cccccccccccc", "12:bbbbbbbbbbbb"]
    applied = _parts(fake.remotes[1])
    assert applied[-3:] == ["--apply", "--confirm", "삭제 R1 7 prod ch2_platform 결제x 재적용"]
    assert applied[applied.index("--post-fp") + 1] == FP_A and applied[applied.index("--comment-fp") + 1] == FP_B
    assert "R1\t7\t커밋 확인\ttrue\tdeleted" in report


def test_reapply_without_stop_records_sends_no_expect(box):
    _done(box.ledger, "R1", 7)
    code, body, fake, report = _reapply(box, _reapply_server(7, "R1", ok=False, reason="absent"))
    assert code == 0 and body["rows"][0]["class"] == "재적용 불필요(삭제 유지)"
    assert "--expect" not in _parts(fake.remotes[0]) and len(fake.remotes) == 1
    assert "R1\t7\t재적용 불필요(삭제 유지)\tfalse\tabsent" in report


@pytest.mark.parametrize("reason", ["reapply_mismatch", "billing_not_paused", "payment_open"])
def test_reapply_refusals_block_and_keep_the_service_closed(box, reason):
    _done(box.ledger, "R1", 7, ("청구중단", True, "stopped 11:removed:aaaaaaaaaaaa"))
    code, body, fake, report = _reapply(box, _reapply_server(7, "R1", ok=False, reason=reason, blocks=[reason]))
    assert code == 2 and body["open_service"] is False
    assert body["rows"][0]["class"] == "막힘" and body["rows"][0]["reason"] == reason
    assert len(fake.remotes) == 1 and f"R1\t7\t막힘\tfalse\t{reason}" in report


def test_reapply_mismatched_server_output_blocks(box):
    _done(box.ledger, "R1", 7)
    code, body, fake, report = _reapply(box, _reapply_server(7, "R1", server_id="otherserver1"))
    assert body["open_service"] is False and body["rows"][0]["reason"] == "machine_id_mismatch"


def test_reapply_open_start_and_mixed_users(box):
    _done(box.ledger, "R1", 7)
    for stage in ("본인확인완료", "삭제승인", "실행시작"):
        W.append_stage(box.ledger, "R3", 9, stage, False)
    W.append_record(box.ledger, "R3", 9, "막힘", False, "delete busy")
    W.append_stage(box.ledger, "R8", 8, "본인확인완료", False)
    W.append_stage(box.ledger, "R8", 8, "철회", False)
    before = box.ledger.read_bytes()
    code, body, fake, report = _reapply(box, _reapply_server(7, "R1", ok=False, reason="absent"))
    classes = {row["user_id"]: row["class"] for row in body["rows"]}
    assert classes == {7: "재적용 불필요(삭제 유지)", 9: "운영자 확인 필요"}
    assert body["open_service"] is False and code == 2 and len(fake.remotes) == 1
    assert box.ledger.read_bytes() == before
    assert "R8" not in report


def test_reapply_report_copy_failure_keeps_the_service_closed(box):
    _done(box.ledger, "R1", 7)
    code, body, fake, report = _reapply(box, _reapply_server(7, "R1", ok=False, reason="absent"), encrypt=_refuse)
    assert body["copied"] is False and body["open_service"] is False


# ---------------------------------------------------------------- 6. 접수일·기한·막힘·사본

@pytest.mark.parametrize("received,due", [
    ("2026-01-25", "2026-02-04"),
    ("2026-12-25", "2027-01-04"),
    ("2026-12-31", "2027-01-10"),
    ("2028-02-25", "2028-03-06"),
    ("2027-02-25", "2027-03-07"),
])
def test_received_and_due_dates(box, received, due):
    code, body = box.run("confirm-identity", "--received", received)
    assert code == 0 and body["received"] == received and body["due"] == due
    assert box.lines()[-1]["detail"] == f"접수일={received}"
    status = box.run("status")[1]
    assert status["received"] == received and status["due"] == due


def test_received_defaults_to_today_in_kst(box):
    late = datetime(2026, 12, 31, 15, 30, tzinfo=timezone.utc)  # KST 2027-01-01 00:30
    code, body = box.run("confirm-identity", now=late)
    assert body["received"] == "2027-01-01" and body["due"] == "2027-01-11"
    kst = timezone(timedelta(hours=9))
    assert box.run("status", now=datetime(2027, 1, 12, 0, 0, tzinfo=kst))[1]["overdue"] is True
    assert box.run("status", now=datetime(2027, 1, 11, 23, 59, tzinfo=kst))[1]["overdue"] is False


def test_status_summarises_without_remote(box):
    box.ready(approve=False)
    fake = Fake(box.ledger,
                _server("stop", committed=True, reason="stopped", confirm=None,
                        results=[{"sub": 12, "result": "removed", "key_fp": "34349e6113b8"}]),
                _server("delete", ok=False, reason="payment_open", blocks=["payment_open"]))
    box.run("stop", "--confirm", PHRASE, runner=fake)
    box.run("approve")
    box.run("dry-run", runner=fake)
    code, body = box.run("status")
    assert code == 0
    assert body["stage"] == "삭제승인" and body["received"] == "2026-12-10" and body["due"] == "2026-12-20"
    assert body["stop"]["detail"] == "stopped 12:removed:34349e6113b8" and body["removed_keys"] == 1
    assert body["blocked"]["detail"] == "delete payment_open"
    nobody = box.run("status", receipt="R5", user=5)[1]
    assert nobody["stage"] is None and nobody["received"] is None and nobody["due"] is None


def test_same_block_is_not_written_twice(box):
    box.ready()
    blocked = _server("delete", ok=False, reason="payment_open", blocks=["payment_open"])
    other = _server("delete", ok=False, reason="in_progress", blocks=["in_progress"])
    fake = Fake(box.ledger, blocked, blocked, other, blocked, blocked)
    for _ in range(5):
        box.run("dry-run", runner=fake)
    assert [r["detail"] for r in box.records("막힘")] == [
        "delete payment_open", "delete in_progress", "delete payment_open"]
    assert W.copy_matches(box.ledger, box.marker)
    W.append_record(box.ledger, "R2", 8, "막힘", False, "delete payment_open")  # 다른 접수는 따로
    assert [r["receipt"] for r in box.records("막힘")][-1] == "R2"


def test_every_ledger_write_refreshes_the_copy_and_marker(box):
    for argv in (("confirm-identity", "--received", "2026-12-10"), ("approve",)):
        code, body = box.run(*argv)
        assert code == 0 and body["copied"] is True
        assert W.copy_matches(box.ledger, box.marker)
        assert box.gpg.read_bytes() == box.ledger.read_bytes()
    # 옛 래퍼는 여기서 copy_mismatch였다(표식을 execute만 썼다)
    fake = Fake(box.ledger, _delete_preview(), _server("delete", ok=False, reason="key_left", blocks=["key_left"]))
    code, body = box.run("dry-run", runner=fake)
    assert code == 0 and body["reason"] == "ready" and "copied" not in body
    code, body = box.run("dry-run", runner=fake)
    assert body["reason"] == "key_left" and body["copied"] is True
    assert box.gpg.read_bytes() == box.ledger.read_bytes()
    code, body = box.run("withdraw")
    assert body["copied"] is True and W.copy_matches(box.ledger, box.marker)


def test_a_failed_copy_stops_the_next_remote_command(box):
    code, body = box.run("confirm-identity", "--received", "2026-12-10", encrypt=_refuse)
    assert code == 2 and body["reason"] == "copy_failed" and body["copied"] is False
    assert W.stages_for(box.ledger, "R1", 7) == ["본인확인완료"]
    assert box.run("stop-preview")[1]["reason"] == "copy_mismatch"
    # 다음 장부 쓰기가 성공하면 사본이 다시 맞는다
    assert box.run("approve")[1]["copied"] is True
    fake = Fake(box.ledger, _server("stop", reason="nothing_to_stop", confirm=None, targets=[]))
    assert box.run("stop-preview", runner=fake)[1]["reason"] == "nothing_to_stop"


def test_preview_output_is_the_script_output_plus_dates(box):
    box.ready()
    preview = _delete_preview()
    code, body = box.run("dry-run", runner=Fake(box.ledger, preview))
    assert {k: v for k, v in body.items() if k not in ("received", "due")} == preview
    assert body["received"] == "2026-12-10" and body["due"] == "2026-12-20"


# ---------------------------------------------------------------- FIX1. 서버 식별 없는 출력·recopy

def _only_server(**body):
    return {**body, "server_id": SERVER}  # database가 없다 → 대조를 통과하지 못한다


@pytest.mark.parametrize("shape", [dict, _only_server])
def test_stop_without_server_identity_is_never_a_result(box, shape):
    """검수 재현 1: 식별 없는 removed를 청구중단으로 적고 지문을 재적용에 썼다."""
    box.ready(approve=False)
    output = shape(ok=False, reason="key_not_removed", committed=True,
                   results=[{"sub": 11, "result": "removed", "key_fp": "0123456789ab"}])
    code, body = box.run("stop", "--confirm", PHRASE, runner=Fake(box.ledger, output))
    assert code == 2 and body["reason"] == "key_not_removed" and body["copied"] is True
    assert box.records("청구중단") == []
    assert box.records("막힘")[-1]["detail"] == "stop key_not_removed 미확인"
    assert W.removed_keys(box.ledger, "R1", 7) == {}
    assert "0123456789ab" not in box.ledger.read_text(encoding="utf-8")


@pytest.mark.parametrize("output,reason", [
    (_server("stop", server_id="otherserver1", committed=True, reason="stopped",
             results=[{"sub": 11, "result": "removed", "key_fp": "0123456789ab"}]), "machine_id_mismatch"),
    ({"ok": True, "committed": True, "reason": "stopped",
      "results": [{"sub": 11, "result": "removed", "key_fp": "0123456789ab"}]}, "machine_id_mismatch"),
    (_only_server(ok=True, committed=True, reason="stopped"), "database_mismatch"),
])
def test_stop_from_a_foreign_server_is_a_block(box, output, reason):
    box.ready(approve=False)
    assert box.run("stop", "--confirm", PHRASE, runner=Fake(box.ledger, output))[1]["reason"] == reason
    assert box.records("청구중단") == [] and W.removed_keys(box.ledger, "R1", 7) == {}
    assert box.records("막힘")[-1]["detail"] == f"stop {reason} 미확인"


@pytest.mark.parametrize("output,shown", [
    ({"ok": True, "committed": True, "released": 1, "reason": "released"}, "machine_id_mismatch"),
    ({"ok": False, "committed": True, "released": 1, "reason": "state_changed"}, "state_changed"),
    (_only_server(ok=False, committed=True, released=1, reason="state_changed"), "state_changed"),
])
def test_release_without_server_identity_is_a_block(box, output, shown):
    box.ready(approve=False)
    code, body = box.run("release", "--confirm", "x", runner=Fake(box.ledger, output))
    assert code == 2 and body["reason"] == shown
    assert box.records("예약풀기") == []
    assert box.records("막힘")[-1]["detail"] == f"release-stuck {shown} 미확인"


def test_release_unverified_ok_without_a_reason_is_unreadable(box):
    """지시서의 꼴 그대로(reason 없음): 결과로 읽지 않는다."""
    box.ready(approve=False)
    code, body = box.run("release", "--confirm", "x",
                         runner=Fake(box.ledger, {"ok": True, "committed": True, "released": 1}))
    assert code == 2 and body["reason"] == "remote_unreadable"
    row = box.records("예약풀기")[-1]
    assert row["detail"] == "remote_unreadable" and row["committed"] == "false"


@pytest.mark.parametrize("output,reason", [
    ({"ok": False, "reason": "absent", "committed": False}, "absent 미확인"),  # 검수 재현 2
    (_only_server(ok=False, reason="absent", committed=False), "absent 미확인"),
    ({"ok": False, "reason": "ready", "committed": True}, "ready 미확인"),
    ({"ok": True, "reason": "ready", "confirm": "x", "post_fp": FP_A, "comment_fp": FP_B}, "machine_id_mismatch"),
])
def test_reapply_preview_without_server_identity_never_opens_the_service(box, output, reason):
    _done(box.ledger, "R1", 7)
    code, body, fake, report = _reapply(box, output)
    assert code == 2 and body["open_service"] is False and len(fake.remotes) == 1  # 반영 호출 없음
    assert body["rows"][0]["class"] == "막힘" and body["rows"][0]["reason"] == reason
    assert f"R1\t7\t막힘\tfalse\t{reason}" in report


@pytest.mark.parametrize("output,reason", [
    ({"ok": True, "reason": "deleted", "committed": True}, "machine_id_mismatch"),
    (_only_server(ok=True, reason="deleted", committed=True), "database_mismatch"),
    ({"ok": False, "reason": "internal_error", "committed": True}, "internal_error 미확인"),
])
def test_reapply_apply_without_server_identity_is_a_block(box, output, reason):
    _done(box.ledger, "R1", 7)
    ready = _reapply_server(7, "R1", confirm="문구", post_fp=FP_A, comment_fp=FP_B)
    code, body, fake, report = _reapply(box, ready, output)
    assert code == 2 and body["open_service"] is False and len(fake.remotes) == 2
    row = body["rows"][0]
    assert row["class"] == "막힘" and row["committed"] is False and row["reason"] == reason


def test_execute_unverified_ok_preview_stops_before_the_start_line(box):
    box.ready()
    for output in ({"ok": True, "reason": "ready", "confirm": NASTY}, _only_server(ok=True, reason="ready", confirm=NASTY)):
        fake = Fake(box.ledger, output)
        code, body = box.run("execute", "--confirm", NASTY, "--post-fp", FP_A, "--comment-fp", FP_B, runner=fake)
        assert code == 2 and body["called"] is False and len(fake.remotes) == 1
        assert "실행시작" not in W.stages_for(box.ledger, "R1", 7)


def test_verified_flag_is_not_taken_from_the_remote_or_shown(box):
    """원격이 verified: true를 스스로 적어도 믿지 않는다. 화면 출력에 래퍼 안의 값이 새지 않는다."""
    box.ready(approve=False)
    output = {"ok": False, "reason": "stopped", "committed": True, "verified": True,
              "results": [{"sub": 11, "result": "removed", "key_fp": "0123456789ab"}]}
    box.run("stop", "--confirm", PHRASE, runner=Fake(box.ledger, output))
    assert box.records("청구중단") == []
    box.run("approve")
    body = box.run("dry-run", runner=Fake(box.ledger, _delete_preview()))[1]
    assert "verified" not in body and "gate" not in body


def test_recopy_repairs_a_failed_copy_without_touching_the_ledger(box):
    assert box.run("recopy", receipt=None, user=None)[1]["reason"] == "nothing_to_copy"
    assert not box.ledger.exists() and not box.marker.exists()
    box.ready(approve=False)
    old_marker = box.marker.read_bytes()
    assert box.run("approve", encrypt=_refuse)[1]["reason"] == "copy_failed"
    assert box.run("dry-run")[1]["reason"] == "copy_mismatch"
    before = box.ledger.read_bytes()
    code, body = box.run("recopy", receipt=None, user=None, encrypt=_refuse)
    assert code == 2 and body == {"ok": False, "reason": "copy_failed"}
    assert box.marker.read_bytes() == old_marker
    code, body = box.run("recopy", receipt=None, user=None)
    assert code == 0 and body == {"ok": True, "reason": "recopied"}
    assert box.ledger.read_bytes() == before == box.gpg.read_bytes()
    assert box.run("dry-run", runner=Fake(box.ledger, _delete_preview()))[0] == 0


def test_recopy_works_while_the_ledger_is_open_and_keeps_it_open(box):
    box.ready()
    W.append_stage(box.ledger, "R1", 7, "실행시작", False)
    before = box.ledger.read_bytes()
    assert box.run("recopy", receipt=None, user=None)[0] == 0
    assert box.ledger.read_bytes() == before and W.copy_matches(box.ledger, box.marker)
    assert box.run("dry-run")[1]["reason"] == "ledger_open"


# ---------------------------------------------------------------- 7. 끝에서 끝까지(격리 PostgreSQL)

try:  # 격리 DB 픽스처를 P6A 시험에서 그대로 가져온다(같은 마이그레이션, 같은 토스 대역)
    import test_pay_p6a_delete as p6a  # noqa: E402
    from test_pay_p6a_delete import engine, machine, platform, toss  # noqa: E402,F401
except Exception:  # noqa: BLE001
    p6a = None

_RESTORE_TABLES = (("users", "id"), ("subscriptions", "user_id"), ("payment_ledger", "user_id"),
                   ("entitlements", "user_id"))


def _snapshot(eng, uid):
    """복원용 백업: 그 회원의 행을 JSON으로 들고 있는다."""
    saved = {}
    with eng.connect() as conn:
        for table, column in _RESTORE_TABLES:
            saved[table] = [row[0] for row in conn.execute(
                text(f"SELECT row_to_json(t)::text FROM {table} t WHERE {column} = :u"), {"u": uid})]
    return saved


def _restore(eng, saved):
    """백업의 행을 되살린다. 원장은 삭제가 손대지 않으므로 이미 있는 행은 그대로 둔다."""
    with eng.begin() as conn:
        for table, _column in _RESTORE_TABLES:
            for row in saved[table]:
                conn.execute(text(f"INSERT INTO {table} SELECT * FROM json_populate_record(NULL::{table}, "
                                  "CAST(:row AS json)) ON CONFLICT DO NOTHING"), {"row": row})


@pytest.mark.skipif(p6a is None, reason="P6A 시험 모듈 없음")
def test_end_to_end_paid_member_stop_delete_and_reapply(engine, toss, machine, box, monkeypatch):
    from app.platform.free_delete import machine_hash12

    uid = 501
    p6a._user(engine, uid, customer=True)
    end = p6a.NOW + timedelta(days=18)
    sid = p6a._sub(engine, uid, key=p6a.KEY, end=end, due=end)
    order = p6a._paid(engine, uid, sid)
    p6a._ent(engine, uid, sid)
    with engine.connect() as conn:
        database = str(conn.execute(text("SELECT current_database()")).scalar())
    config = {"labels": {"TEST": {
        "ip": IP, "host_key_fingerprint": "SHA256:example", "ssh_user": "ubuntu",
        "machine_id_hash12": machine_hash12(str(machine)), "database_name": database,
    }}}
    (box.ledger.parent / "wrapper.json").write_text(json.dumps(config), encoding="utf-8")
    (box.ledger.parent / "known_hosts_TEST").write_text(f"{IP} ssh-ed25519 AAAA\n", encoding="utf-8")
    remotes = []

    def ssh(args):
        # 가짜 ssh: 원격 문자열을 셸처럼 나눠 실제 스크립트를 부른다. /etc/machine-id만 시험 파일로 바꾼다.
        assert args[-2] == f"ubuntu@{IP}" and "StrictHostKeyChecking=yes" in args
        remotes.append(args[-1])
        parts = _parts(args[-1])
        assert parts[:2] == [".venv/bin/python", "scripts/platform_paid_delete.py"]
        argv = [str(machine) if part == "/etc/machine-id" else part for part in parts[2:]]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            p6a.script.main(argv)
        return {"stdout": out.getvalue()}

    outputs = []

    def step(*argv):
        code, body = box.run(*argv, runner=ssh, label="TEST", receipt="D-0001", user=uid)
        outputs.append((argv, code, body))
        return code, body

    refund_from = p6a.TODAY.isoformat()
    assert step("confirm-identity", "--received", "2026-12-18")[0] == 0
    assert step("dry-run", "--refund-from", refund_from)[1]["reason"] == "approval_missing"
    code, preview = step("stop-preview")
    assert code == 0 and preview["reason"] == "ready" and preview["toss_calls"] == 1
    assert preview["due"] == "2026-12-28"
    backup = _snapshot(engine, uid)  # 복원용 백업(키가 살아 있던 때)
    code, body = step("stop", "--confirm", preview["confirm"])
    assert code == 0 and body["reason"] == "stopped" and body["results"][0]["result"] == "removed"
    fp = body["results"][0]["key_fp"]
    assert box.records("청구중단")[-1]["detail"] == f"stopped {sid}:removed:{fp}"
    assert step("approve")[0] == 0
    code, preview = step("dry-run", "--refund-from", refund_from)
    assert code == 0 and preview["reason"] == "ready" and preview["refund_hint"] is not None
    assert preview["received"] == "2026-12-18"
    code, body = step("execute", "--confirm", preview["confirm"], "--post-fp", preview["post_fp"],
                      "--comment-fp", preview["comment_fp"], "--refund-from", refund_from)
    assert code == 0 and body["stage"] == "완료" and body["committed"] is True
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users WHERE id=:u"), {"u": uid}).scalar() == 0
    assert toss.deleted == [p6a.KEY]
    ledger_text = box.ledger.read_text(encoding="utf-8")
    for secret in (p6a.KEY, p6a.EMAIL, order, preview["confirm"], p6a.CUSTOMER):
        assert secret not in ledger_text

    # 복원: 삭제 전(키가 있던) 상태로 되돌린다. 결제가 열려 있으면 재적용이 막힌다.
    _restore(engine, backup)
    code, body = step("reapply")
    assert code == 2 and body["open_service"] is False
    assert body["rows"][0]["class"] == "막힘" and body["rows"][0]["reason"] == "billing_not_paused"
    assert f"--expect {sid}:{fp}" in remotes[-1]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users WHERE id=:u"), {"u": uid}).scalar() == 1
    p6a._billing(monkeypatch, "paused")
    code, body = step("reapply")
    assert code == 0 and body["open_service"] is True
    assert body["rows"][0]["class"] == "커밋 확인" and body["rows"][0]["committed"] is True
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users WHERE id=:u"), {"u": uid}).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM subscriptions WHERE user_id=:u"), {"u": uid}).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM payment_ledger WHERE user_id=:u"), {"u": uid}).scalar() == 1
    assert toss.deleted == [p6a.KEY]  # 재적용은 토스를 부르지 않는다
    assert all("u5_free_delete" not in remote for remote in remotes)
    dump = os.environ.get("P6B_DEMO_OUT", "").strip()
    if dump:
        Path(dump).write_text("\n".join(
            json.dumps({"argv": list(argv), "exit": code, "out": body}, ensure_ascii=False)
            for argv, code, body in outputs
        ) + "\n", encoding="utf-8")
        Path(dump + ".ledger").write_bytes(box.ledger.read_bytes())
