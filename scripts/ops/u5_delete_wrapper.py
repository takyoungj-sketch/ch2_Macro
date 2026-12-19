"""PC에서만 도는 계정 삭제 래퍼(PAY-P6B). 목적지는 라벨 매핑으로만 고른다.

python scripts/ops/u5_delete_wrapper.py <명령> --label <라벨> --receipt <접수번호> --user <번호> [...]

명령
  confirm-identity [--received YYYY-MM-DD]   본인 확인 + 접수일(생략하면 오늘, KST)
  approve | withdraw | pin-host              삭제 승인 / 철회 / 호스트 키 고정
  status                                     원격 없음. 접수일·기한·마지막 단계·청구중단·마지막 막힘
  stop-preview | stop --confirm <문구>        청구 끊기(platform_paid_delete.py stop)
  release-preview | release --confirm <문구> [--service-started-at <시각>]   멈춘 AI 예약 풀기
  dry-run [--refund-from D] [--leave-open-ledger] [--post-fp F --comment-fp F]   삭제 미리보기
  execute --confirm <문구> --post-fp F --comment-fp F [--refund-from D] [--leave-open-ledger]
  settle-open                                실행시작에 남은 이 접수를 서버 미리보기(읽기)로 확인해 완료·실패로 닫는다
  reapply                                    복원 뒤 재적용(delete --reapply --expect)
  recopy                                     원격 없음. 지금 장부로 암호화 사본과 ledger.sha만 다시 만든다

서버에서는 backend/scripts/platform_paid_delete.py만 부른다. 확인 문구는 래퍼가 만들지 않는다:
미리보기 출력의 confirm을 운영자가 --confirm으로 그대로 넘기고, 래퍼는 고치지 않고 --apply --confirm으로 전달한다.
접속 키(labels.<라벨>.identity_file)와 gpg 실행 파일(gpg_path)·키링 폴더(gnupg_home)는 wrapper.json의 선택 칸으로만
받는다(절대 경로).
IP, 호스트, DB URL을 받는 인자는 없다. 서버에서 스크립트를 래퍼 없이 실행하는 것은 런북에서 금지한다.

삭제 장부 한 줄: 접수 \\t 회원 \\t 시각 \\t 단계 \\t committed \\t detail
  단계 줄(전이 규칙 대상): 본인확인완료·삭제승인·철회·실행시작·완료·실패
  기록 줄(전이 규칙 밖, 단계 판정에서 건너뛴다): 청구중단·예약풀기·막힘
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

STAGES = ("본인확인완료", "삭제승인", "철회", "실행시작", "완료", "실패")
RECORDS = ("청구중단", "예약풀기", "막힘")
TRANSITIONS = {
    None: {"본인확인완료"},
    "본인확인완료": {"삭제승인", "철회"},
    "삭제승인": {"실행시작", "철회"},
    "실행시작": {"완료", "실패"},
    "실패": {"실행시작"},
}
REMOTE_ROOT = "/opt/ch2_Macro/backend"
# 병합 요청서(PAY-P6A) §5의 서버 확인 명령과 같은 인터프리터. 옛 래퍼의 `python -m`은 서버 PATH의 python에 기대었다.
REMOTE_PYTHON = ".venv/bin/python"
REMOTE_SCRIPT = "scripts/platform_paid_delete.py"
REMOTE_MACHINE_ID = "/etc/machine-id"
SSH_TIMEOUT = 300  # stop은 토스를 부른다. 옛 값 120초 이상.
LEDGER_DIR = Path(r"D:\CH2_backup\deletion_ledger")
COPY_DIR = Path(r"G:\CH2_backup\deletion_ledger")
KST = timezone(timedelta(hours=9))
DUE_DAYS = 10
UNVERIFIED = "미확인"  # 서버 식별(server_id·database) 대조를 통과하지 못한 출력의 막힘 사유에 붙인다
SETTLE_WAIT = timedelta(minutes=10)  # 실행시작 뒤 이만큼 지나야 "회원이 있다"를 실패로 닫는다(SSH_TIMEOUT의 두 배)
OPEN_OK = {"재적용 불필요(삭제 유지)", "커밋 확인"}
_DESTINATION_FLAGS = ("--database-url", "--database", "--ip", "--host", "--destination")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,40}")
_DETAIL_BAD = re.compile(r"[^A-Za-z0-9 _:.,=\-가-힣]")
_FP64 = re.compile(r"[0-9a-f]{64}")
_KEY_FP = re.compile(r"[0-9a-f]{12}")


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def ledger_dir() -> Path:
    override = os.environ.get("U5_LEDGER_DIR", "").strip()
    return Path(override) if override else LEDGER_DIR


def _entry(config: dict, label: str) -> dict:
    labels = config.get("labels") or {}
    if label not in labels:
        raise ValueError("unknown_label")
    entry = labels[label]
    for key in ("ip", "host_key_fingerprint", "machine_id_hash12", "database_name"):
        if not str(entry.get(key) or "").strip():
            raise ValueError("incomplete_label")
    if label != "prod":
        prod = labels.get("prod")
        if prod and prod.get("ip") == entry.get("ip"):
            raise ValueError("restore_ip_same")
    return entry


def identity_file_block(entry: dict) -> str | None:
    """설정에 접속 키 파일이 적혀 있는데 쓸 수 없으면 거절. 있는지만 본다(읽지 않고, 경로를 출력하지 않는다)."""
    raw = entry.get("identity_file")
    if raw is None:
        return None
    if not isinstance(raw, str) or not Path(raw).is_absolute() or not Path(raw).is_file():
        return "identity_missing_file"
    return None


def ssh_args(entry: dict, known_hosts: Path) -> list[str]:
    identity = entry.get("identity_file")
    return [
        "ssh",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts}",
        *(["-i", identity, "-o", "IdentitiesOnly=yes"] if identity is not None else []),
        f"{entry.get('ssh_user', 'ubuntu')}@{entry['ip']}",
    ]


def remote_command(label: str, command: str, *, receipt: str, user_id: int, extra: list[str] | None = None) -> str:
    """서버에서 돌 한 줄. 인자는 하나씩 shlex.quote. 접속 인자는 넣지 않는다."""
    if command not in ("stop", "delete", "release-stuck"):
        raise ValueError("bad_command")
    extra = [str(part) for part in (extra or [])]
    if any(part.split("=", 1)[0] in _DESTINATION_FLAGS for part in extra):
        raise ValueError("destination_argument")
    cmd = [
        REMOTE_PYTHON, REMOTE_SCRIPT, command,
        "--user", str(user_id),
        "--receipt", receipt,
        "--label", label,
        "--machine-id-file", REMOTE_MACHINE_ID,
        *extra,
    ]
    quoted = " ".join(shlex.quote(part) for part in cmd)
    return f"cd {REMOTE_ROOT} && {quoted}"


# ---------------------------------------------------------------- 장부

def _lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def parse_line(line: str) -> dict | None:
    """장부 한 줄. 다섯 칸(옛 줄)이면 detail은 빈 값."""
    parts = line.split("\t")
    if len(parts) < 5:
        return None
    return {
        "receipt": parts[0], "user_id": parts[1], "stamp": parts[2], "stage": parts[3],
        "committed": parts[4], "detail": parts[5] if len(parts) > 5 else "",
    }


def _rows(path: Path) -> list[dict]:
    return [row for row in (parse_line(line) for line in _lines(path)) if row is not None]


def _mine(path: Path, receipt: str, user_id: int) -> list[dict]:
    return [r for r in _rows(path) if r["receipt"] == receipt and r["user_id"] == str(user_id)]


def stages_for(path: Path, receipt: str, user_id: int) -> list[str]:
    """그 접수·회원의 단계 줄만(기록 줄은 건너뛴다)."""
    return [r["stage"] for r in _mine(path, receipt, user_id) if r["stage"] in STAGES]


def last_stage(path: Path) -> str | None:
    """장부 전체에서 마지막 단계 줄(기록 줄은 건너뛴다)."""
    stages = [r["stage"] for r in _rows(path) if r["stage"] in STAGES]
    return stages[-1] if stages else None


def open_entries(path: Path) -> list[tuple[str, str]]:
    """마지막 단계 줄이 실행시작인 (접수, 회원). 하나라도 있으면 원격을 부르지 않는다."""
    latest: dict[tuple[str, str], str] = {}
    for row in _rows(path):
        if row["stage"] in STAGES:
            latest[(row["receipt"], row["user_id"])] = row["stage"]
    return [key for key, stage in latest.items() if stage == "실행시작"]


def approval_block(stages: list[str]) -> str | None:
    if "철회" in stages:
        return "withdrawn"
    if "본인확인완료" not in stages:
        return "identity_missing"
    if "삭제승인" not in stages or stages.index("삭제승인") < stages.index("본인확인완료"):
        return "approval_missing"
    return None


def identity_block(stages: list[str]) -> str | None:
    """stop·release의 조건: 본인확인완료가 있고 철회가 없다(삭제승인은 요구하지 않는다)."""
    if "철회" in stages:
        return "withdrawn"
    if "본인확인완료" not in stages:
        return "identity_missing"
    return None


def clean_detail(raw: str) -> str:
    """탭·줄바꿈 없이, 정한 글자(영숫자, 한글, 공백 _ : . , = -)만. 그 밖은 _로."""
    return _DETAIL_BAD.sub("_", " ".join(str(raw or "").split()))[:300]


def _write_line(path: Path, receipt: str, user_id: int, stage: str, committed, detail: str) -> None:
    if not _TOKEN.fullmatch(str(receipt)) or int(user_id) <= 0:
        raise ValueError("bad_arguments")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    flag = committed if isinstance(committed, str) else str(bool(committed)).lower()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{receipt}\t{user_id}\t{stamp}\t{stage}\t{flag}\t{clean_detail(detail)}\n")


def append_stage(path: Path, receipt: str, user_id: int, stage: str, committed: bool, detail: str = "") -> None:
    if stage not in STAGES:
        raise ValueError("bad_stage")
    prior = stages_for(path, receipt, user_id)
    current = prior[-1] if prior else None
    if stage not in TRANSITIONS.get(current, set()):
        raise ValueError("bad_transition")
    _write_line(path, receipt, user_id, stage, committed, detail)


def append_record(path: Path, receipt: str, user_id: int, kind: str, committed, detail: str) -> bool:
    """기록 줄. 막힘은 같은 접수·회원의 직전 막힘과 내용이 같으면 쓰지 않는다(False)."""
    if kind not in RECORDS:
        raise ValueError("bad_record")
    if kind == "막힘":
        prior = [r for r in _mine(path, receipt, user_id) if r["stage"] == "막힘"]
        if prior and prior[-1]["detail"] == clean_detail(detail):
            return False
    _write_line(path, receipt, user_id, kind, committed, detail)
    return True


def ledger_digest(path: Path) -> str:
    raw = path.read_bytes() if path.exists() else b""
    return hashlib.sha256(raw).hexdigest()


def copy_matches(ledger: Path, marker: Path) -> bool:
    if not ledger.exists():
        return True
    if not marker.exists():
        return False
    return marker.read_text(encoding="utf-8").strip() == ledger_digest(ledger)


def _stamp(path: Path):
    if not path.exists():
        return None
    info = path.stat()
    return (info.st_size, info.st_mtime_ns)


def write_copy(source: Path, marker: Path, encrypt, dest: Path, *, ledger_gpg: Path | None = None) -> bool:
    watch = None
    if ledger_gpg is not None and ledger_gpg.resolve() != dest.resolve():
        watch = _stamp(ledger_gpg)
    try:
        encrypt(source.read_bytes(), dest)
    except Exception:
        return False
    if not dest.is_file() or dest.stat().st_size <= 0:
        return False
    if watch is not None and _stamp(ledger_gpg) != watch:
        return False
    marker.write_text(ledger_digest(source), encoding="utf-8")
    return True


# ---------------------------------------------------------------- 접수일·기한

def received_for(path: Path, receipt: str, user_id: int) -> date | None:
    found = None
    for row in _mine(path, receipt, user_id):
        if row["stage"] != "본인확인완료":
            continue
        match = re.fullmatch(r"접수일=([0-9]{4}-[0-9]{2}-[0-9]{2})", row["detail"])
        if match:
            try:
                found = date.fromisoformat(match.group(1))
            except ValueError:
                pass
    return found


def due_date(received: date | None) -> date | None:
    return received + timedelta(days=DUE_DAYS) if received else None


def _dates(path: Path, receipt: str, user_id: int) -> dict:
    received = received_for(path, receipt, user_id)
    due = due_date(received)
    return {"received": received.isoformat() if received else None, "due": due.isoformat() if due else None}


def today_kst(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(KST).date()


# ---------------------------------------------------------------- 호스트

def fingerprint_sha256(key_b64: str) -> str:
    digest = hashlib.sha256(base64.b64decode(key_b64)).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def pin_host(entry: dict, known_hosts: Path, *, keyscan) -> dict:
    text = keyscan(entry["ip"]) or ""
    matched = None
    for line in text.splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("|"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        hosts = parts[0].split(",")
        if entry["ip"] not in hosts:
            continue
        try:
            found = fingerprint_sha256(parts[2])
        except Exception:
            continue
        if found == entry["host_key_fingerprint"]:
            matched = f"{entry['ip']} {parts[1]} {parts[2]}\n"
            break
    if matched is None:
        return {"ok": False, "reason": "fingerprint_mismatch"}
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    known_hosts.write_text(matched, encoding="utf-8")
    return {"ok": True, "reason": "pinned"}


# ---------------------------------------------------------------- 원격 출력

def _payload(raw, entry: dict, *, user_id: int | None = None, receipt: str | None = None) -> dict:
    """원격 출력 한 줄 JSON을 읽고 서버 식별·DB 이름을 대조한다.

    출력이 비었거나 JSON 한 줄(객체)이 아니면 remote_unreadable.
    서버가 DB에 닿기 전에 거절하면(ok: false) server_id·database가 없다: 그 거절은 그대로 넘기되 verified: false.
    verified가 아닌 출력은 사유를 보여 주는 데까지만 쓴다. 장부의 결과 기록·재적용 분류에는 쓰지 않는다.
    성공(ok: true) 출력은 반드시 server_id·database가 맞아야 한다.
    """
    if not isinstance(raw, dict):
        return {"ok": False, "reason": "remote_unreadable"}
    if raw.get("ip") and raw.get("ip") != entry["ip"]:
        return {"ok": False, "reason": "destination_mismatch"}
    text = raw.get("stdout")
    if text is None or not str(text).strip():
        return {"ok": False, "reason": "remote_unreadable"}
    lines = str(text).strip().splitlines()
    if len(lines) != 1:
        return {"ok": False, "reason": "remote_unreadable"}
    try:
        payload = json.loads(lines[0])
    except (json.JSONDecodeError, ValueError):
        return {"ok": False, "reason": "remote_unreadable"}
    if not isinstance(payload, dict) or "ok" not in payload or "reason" not in payload:
        return {"ok": False, "reason": "remote_unreadable"}
    has_server = "server_id" in payload
    has_database = "database" in payload
    if has_server and payload["server_id"] != entry["machine_id_hash12"]:
        return {"ok": False, "reason": "machine_id_mismatch"}
    if has_database and payload["database"] != entry["database_name"]:
        return {"ok": False, "reason": "database_mismatch"}
    if payload.get("ok") and not (has_server and has_database):
        return {"ok": False, "reason": "machine_id_mismatch" if not has_server else "database_mismatch"}
    if user_id is not None and "user_id" in payload and payload["user_id"] != user_id:
        return {"ok": False, "reason": "remote_mismatch"}
    if receipt is not None and "receipt" in payload and payload["receipt"] != receipt:
        return {"ok": False, "reason": "remote_mismatch"}
    return {"ok": True, "reason": "ready", "payload": payload, "verified": has_server and has_database}


def _gate(config: dict, label: str, *, ledger: Path, marker: Path, known_hosts: Path,
          block: str | None, settling: bool = False) -> dict:
    """원격을 부르기 전 공통 조건. 통과하면 {"ok": True, "entry": ..., "args": ...}.

    settling은 settle-open만 켠다: ledger_open과 copy_mismatch를 보지 않는다(나머지 조건은 같다).
    """
    if "destination" in config:
        return {"ok": False, "reason": "operator_destination"}
    try:
        entry = _entry(config, label)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    if not settling and open_entries(ledger):
        return {"ok": False, "reason": "ledger_open"}
    if block:
        return {"ok": False, "reason": block}
    if not settling and ledger.exists() and not copy_matches(ledger, marker):
        return {"ok": False, "reason": "copy_mismatch"}
    if not known_hosts.is_file():
        return {"ok": False, "reason": "host_unpinned"}
    missing = identity_file_block(entry)
    if missing:
        return {"ok": False, "reason": missing}
    args = ssh_args(entry, known_hosts)
    host = args[-1].split("@", 1)[-1]
    if host != entry["ip"] or "StrictHostKeyChecking=yes" not in args:
        return {"ok": False, "reason": "destination_mismatch"}
    return {"ok": True, "entry": entry, "args": args}


def call_remote(gate: dict, label: str, command: str, *, receipt: str, user_id: int, extra: list[str],
                runner) -> dict:
    """원격 한 번. {"ok": True, "payload": ...} 또는 래퍼의 거절({"ok": False, "reason": ...})."""
    try:
        remote = remote_command(label, command, receipt=receipt, user_id=user_id, extra=extra)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    try:
        observed = runner(gate["args"] + [remote])
    except Exception:  # noqa: BLE001 - ssh 시간 초과 등. traceback 대신 사유 코드
        return {"ok": False, "reason": "remote_unreadable"}
    return _payload(observed, gate["entry"], user_id=user_id, receipt=receipt)


def _public(payload: dict, extra: dict | None = None) -> dict:
    body = {k: v for k, v in payload.items() if k != "entry"}
    body.update(extra or {})
    return body


# ---------------------------------------------------------------- 미리보기·반영

def _block_record(ledger: Path, receipt: str, user_id: int, command: str, reason: str) -> bool:
    return append_record(ledger, receipt, user_id, "막힘", False, f"{command} {reason}")


def preview(config: dict, label: str, command: str, *, receipt: str, user_id: int, ledger: Path, marker: Path,
            known_hosts: Path, runner, extra: list[str], block: str | None) -> dict:
    """미리보기 한 번. 원격이 거절하면 막힘 기록(written: 장부에 줄을 썼는가)."""
    gate = _gate(config, label, ledger=ledger, marker=marker, known_hosts=known_hosts, block=block)
    if not gate.get("ok"):
        return {**gate, "written": False}
    checked = call_remote(gate, label, command, receipt=receipt, user_id=user_id, extra=extra, runner=runner)
    if not checked.get("ok"):
        written = _block_record(ledger, receipt, user_id, command, checked["reason"])
        return {**checked, "written": written}
    payload = checked["payload"]
    written = False
    if not payload.get("ok"):
        written = _block_record(ledger, receipt, user_id, command, str(payload.get("reason")))
    return {"ok": bool(payload.get("ok")), "reason": payload.get("reason"), "payload": payload,
            "verified": checked["verified"], "written": written, "gate": gate}


def prepare_delete(config: dict, label: str, *, receipt: str, user_id: int, ledger: Path,
                   marker: Path, known_hosts: Path, runner, encrypt=None, extra: list[str] | None = None) -> dict:
    """delete 미리보기(dry-run). 조건은 승인·사본·호스트 고정."""
    result = preview(
        config, label, "delete", receipt=receipt, user_id=user_id, ledger=ledger, marker=marker,
        known_hosts=known_hosts, runner=runner, extra=list(extra or []),
        block=approval_block(stages_for(ledger, receipt, user_id)),
    )
    if result.get("payload") is not None:
        return {**_public(result["payload"]), "verified": result["verified"], "written": result["written"],
                "gate": result.get("gate")}
    return result


def stop_detail(payload: dict) -> str:
    """청구중단 detail: <reason> <구독>:<result>[:<key_fp>],..."""
    parts = []
    for row in payload.get("results") or []:
        try:
            sub = int(row.get("sub"))
        except (TypeError, ValueError, AttributeError):
            continue
        result = clean_detail(str(row.get("result"))).replace(" ", "_").replace(",", "_").replace(":", "_")
        item = f"{sub}:{result}"
        fp = str(row.get("key_fp") or "")
        if row.get("result") == "removed" and _KEY_FP.fullmatch(fp):
            item += f":{fp}"
        parts.append(item)
    reason = str(payload.get("reason") or "")
    return f"{reason} {','.join(parts)}" if parts else reason


def apply_stop(config: dict, label: str, *, receipt: str, user_id: int, confirm: str, ledger: Path, marker: Path,
               known_hosts: Path, runner) -> dict:
    block = identity_block(stages_for(ledger, receipt, user_id))
    gate = _gate(config, label, ledger=ledger, marker=marker, known_hosts=known_hosts, block=block)
    if not gate.get("ok"):
        return {**gate, "written": False, "called": False}
    checked = call_remote(gate, label, "stop", receipt=receipt, user_id=user_id,
                          extra=["--apply", "--confirm", confirm], runner=runner)
    if not checked.get("ok"):
        if checked["reason"] == "remote_unreadable":
            # 토스를 불렀는지 모른다. 결과를 못 읽었다는 것만 남긴다(키 지문 없음 → 재적용 때 막힘).
            append_record(ledger, receipt, user_id, "청구중단", False, checked["reason"])
            return {**checked, "written": True, "called": True}
        written = _block_record(ledger, receipt, user_id, "stop", f"{checked['reason']} {UNVERIFIED}")
        return {**checked, "written": written, "called": True}
    payload = checked["payload"]
    if not checked["verified"]:
        # 서버 식별이 없는 출력의 results·committed·key_fp는 장부에 옮기지 않는다.
        written = _block_record(ledger, receipt, user_id, "stop", f"{payload.get('reason')} {UNVERIFIED}")
    elif payload.get("ok") or payload.get("results") or payload.get("committed"):
        append_record(ledger, receipt, user_id, "청구중단", bool(payload.get("committed")), stop_detail(payload))
        written = True
    else:
        written = _block_record(ledger, receipt, user_id, "stop", str(payload.get("reason")))
    return {"ok": bool(payload.get("ok")), "reason": payload.get("reason"), "payload": payload,
            "written": written, "called": True}


def apply_release(config: dict, label: str, *, receipt: str, user_id: int, confirm: str, ledger: Path,
                  marker: Path, known_hosts: Path, runner, extra: list[str]) -> dict:
    block = identity_block(stages_for(ledger, receipt, user_id))
    gate = _gate(config, label, ledger=ledger, marker=marker, known_hosts=known_hosts, block=block)
    if not gate.get("ok"):
        return {**gate, "written": False, "called": False}
    checked = call_remote(gate, label, "release-stuck", receipt=receipt, user_id=user_id,
                          extra=[*extra, "--apply", "--confirm", confirm], runner=runner)
    if not checked.get("ok"):
        if checked["reason"] == "remote_unreadable":
            append_record(ledger, receipt, user_id, "예약풀기", False, checked["reason"])
            return {**checked, "written": True, "called": True}
        written = _block_record(ledger, receipt, user_id, "release-stuck", f"{checked['reason']} {UNVERIFIED}")
        return {**checked, "written": written, "called": True}
    payload = checked["payload"]
    released = payload.get("released")
    if not checked["verified"]:
        written = _block_record(ledger, receipt, user_id, "release-stuck", f"{payload.get('reason')} {UNVERIFIED}")
    elif payload.get("ok") or payload.get("committed") or released:
        count = int(released) if isinstance(released, int) else 0
        append_record(ledger, receipt, user_id, "예약풀기", bool(payload.get("committed")),
                      f"{payload.get('reason')} {count}")
        written = True
    else:
        written = _block_record(ledger, receipt, user_id, "release-stuck", str(payload.get("reason")))
    return {"ok": bool(payload.get("ok")), "reason": payload.get("reason"), "payload": payload,
            "written": written, "called": True}


def execute_delete(config: dict, label: str, *, receipt: str, user_id: int, ledger: Path,
                   marker: Path, known_hosts: Path, runner, encrypt, script=None,
                   gpg_path: Path | None = None, confirm: str = "", options: list[str] | None = None,
                   leave_open: bool = False) -> dict:
    """미리보기(목적지·문구 확인) → 실행시작 → delete --apply → 완료/실패 → 사본.

    script()는 읽은 출력(dict) 또는 None(커밋됐는지 모름)을 돌려준다. 모르면 장부를 실행시작에 둔다.
    """
    options = list(options or [])
    prepared = prepare_delete(
        config, label, receipt=receipt, user_id=user_id, ledger=ledger, marker=marker,
        known_hosts=known_hosts, runner=runner, encrypt=encrypt, extra=options,
    )
    if not prepared.get("ok"):
        return {"ok": False, "reason": prepared.get("reason"), "called": False, "committed": False,
                "written": bool(prepared.get("written"))}
    if prepared.get("verified") is not True:  # _payload가 ok: true에는 식별을 요구한다. 시작 줄 앞에서 한 번 더 본다
        return {"ok": False, "reason": "preview_unverified", "called": False, "committed": False}
    unknown = {"reason": "remote_unreadable"}
    if script is None:
        if prepared.get("confirm") != confirm:
            return {"ok": False, "reason": "confirm_mismatch", "called": False, "committed": False}
        gate = prepared["gate"]

        def script():
            checked = call_remote(gate, label, "delete", receipt=receipt, user_id=user_id,
                                  extra=[*options, "--apply", "--confirm", confirm], runner=runner)
            if not checked.get("ok"):
                # 못 읽었거나 서버·DB 대조가 틀린 반영 출력: 커밋됐는지 모른다 → 실행시작에 둔다(운영자 확인).
                unknown["reason"] = checked["reason"]
                return None
            payload = checked["payload"]
            if not checked["verified"] and payload.get("committed") is not False:
                # 식별 없는 출력은 "커밋 안 함"이라고 분명히 적힌 거절만 실패로 적는다. 그 밖은 모르는 것이다.
                unknown["reason"] = str(payload.get("reason"))
                return None
            return payload

    try:
        append_stage(ledger, receipt, user_id, "실행시작", False)
    except OSError:
        return {"ok": False, "reason": "ledger_write_failed", "called": False, "committed": False}
    except ValueError:
        return {"ok": False, "reason": "bad_transition", "called": False, "committed": False}
    result = script()
    if result is None:
        copied = write_copy(ledger, marker, encrypt, gpg_path or (COPY_DIR / "ledger.txt.gpg"))
        return {"ok": False, "reason": unknown["reason"], "called": True, "committed": None,
                "copied": copied, "stage": "실행시작"}
    committed = bool(result.get("committed"))
    stage = "완료" if result.get("ok") and committed else "실패"
    detail = str(result.get("reason") or "")
    if stage == "완료" and leave_open:
        detail += " 원장남김"
    append_stage(ledger, receipt, user_id, stage, committed, detail)
    copied = write_copy(ledger, marker, encrypt, gpg_path or (COPY_DIR / "ledger.txt.gpg"))
    return {
        "ok": bool(result.get("ok")),
        "reason": result.get("reason"),
        "called": True,
        "committed": committed,
        "copied": copied,
        "stage": stage,
    }


# ---------------------------------------------------------------- 실행시작 닫기

def _started_at(ledger: Path, receipt: str, user_id: int) -> datetime | None:
    """그 접수·회원의 마지막 실행시작 줄의 시각(UTC)."""
    stamps = [r["stamp"] for r in _mine(ledger, receipt, user_id) if r["stage"] == "실행시작"]
    try:
        return datetime.strptime(stamps[-1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (IndexError, ValueError):
        return None


def settle_open(config: dict, label: str, *, receipt: str, user_id: int, ledger: Path, marker: Path,
                known_hosts: Path, runner, now: datetime | None = None) -> dict:
    """실행시작에 남은 접수 하나를 서버 미리보기(읽기만)로 확인해 완료·실패로 닫는다.

    삭제는 한 트랜잭션이라 회원이 없으면(absent) 커밋된 것이고 있으면 안 된 것이다. verified인 출력만 쓴다.
    미리보기는 잠금 없이 읽는다. ssh만 끊기고 서버의 삭제가 커밋 전이면 회원이 아직 보이므로,
    "있다"는 실행시작에서 SETTLE_WAIT가 지난 뒤에만 실패로 적는다. absent는 되돌아오지 않으니 바로 적는다.
    """
    stages = stages_for(ledger, receipt, user_id)
    block = None if stages and stages[-1] == "실행시작" else "not_open"
    gate = _gate(config, label, ledger=ledger, marker=marker, known_hosts=known_hosts, block=block, settling=True)
    if not gate.get("ok"):
        return {"ok": False, "reason": gate["reason"], "written": False}
    started = _started_at(ledger, receipt, user_id)
    asked = now or datetime.now(timezone.utc)
    payload, reason = _verified_payload(
        call_remote(gate, label, "delete", receipt=receipt, user_id=user_id, extra=[], runner=runner))
    if payload is None:
        return {"ok": False, "reason": reason, "stage": "실행시작", "written": False}
    gone = reason == "absent"
    if not gone and (started is None or asked - started < SETTLE_WAIT):
        return {"ok": False, "reason": "settle_too_early", "stage": "실행시작", "written": False,
                "retry_at": (started + SETTLE_WAIT).astimezone(KST).isoformat() if started else None}
    stage = "완료" if gone else "실패"
    detail = "settled absent" if gone else f"settled present {reason}"
    try:
        append_stage(ledger, receipt, user_id, stage, gone, detail)
    except OSError:
        return {"ok": False, "reason": "ledger_write_failed", "stage": "실행시작", "written": False}
    except ValueError:  # 묻는 사이에 다른 창이 이 접수를 닫았다
        return {"ok": False, "reason": "not_open", "written": False}
    return {"ok": True, "reason": detail, "stage": stage, "committed": gone, "written": True}


# ---------------------------------------------------------------- 재적용

def _verified_payload(checked) -> tuple[dict | None, str]:
    """call_remote의 결과에서 믿어도 되는 출력과 사유. 서버 식별 대조를 통과하지 못했으면 출력은 None."""
    if not isinstance(checked, dict):
        return None, "remote_unreadable"
    payload = checked.get("payload")
    if not checked.get("ok") or not isinstance(payload, dict):
        return None, str(checked.get("reason") or "remote_unreadable")
    reason = str(payload.get("reason"))
    if checked.get("verified") is not True:
        return None, f"{reason} {UNVERIFIED}"
    return payload, reason


def removed_keys(ledger: Path, receipt: str, user_id: int) -> dict[int, str]:
    """그 접수·회원의 청구중단 기록에서 removed로 적힌 구독:key_fp. 같은 구독은 마지막 removed가 이긴다."""
    found: dict[int, str] = {}
    for row in _mine(ledger, receipt, user_id):
        if row["stage"] != "청구중단":
            continue
        tokens = row["detail"].split(" ", 1)
        if len(tokens) < 2:
            continue
        for item in tokens[1].split(","):
            bits = item.split(":")
            if len(bits) == 3 and bits[1] == "removed" and bits[0].isdigit() and _KEY_FP.fullmatch(bits[2]):
                found[int(bits[0])] = bits[2]
    return found


def reapply_targets(ledger: Path) -> list[dict]:
    """마지막 단계 줄(기록 줄은 건너뛴다)이 완료·실행시작인 회원. 철회는 뺀다."""
    latest: dict[str, dict] = {}
    for row in _rows(ledger):
        if row["stage"] not in STAGES:
            continue
        latest[row["user_id"]] = {"receipt": row["receipt"], "user_id": int(row["user_id"]), "stage": row["stage"]}
    chosen = []
    for item in latest.values():
        if item["stage"] == "철회":
            continue
        if item["stage"] in {"실행시작", "완료"}:
            chosen.append(item)
    return chosen


def reapply_accounts(ledger: Path, *, invoke, write_report) -> dict:
    """복원 재적용. 장부 단계는 바꾸지 않는다.

    invoke(item, None) = 미리보기, invoke(item, 미리보기 출력) = 반영. 각각 call_remote의 결과.
    absent·ready·committed는 서버 식별 대조를 통과한 출력에서만 믿는다. 그 밖은 막힘.
    """
    rows = []
    for item in reapply_targets(ledger):
        if item["stage"] == "실행시작":
            rows.append({**item, "class": "운영자 확인 필요", "committed": False, "reason": "ledger_open"})
            continue
        item = {**item, "expect": removed_keys(ledger, item["receipt"], item["user_id"])}
        dry, reason = _verified_payload(invoke(item, None))
        if dry is None:
            rows.append({**item, "class": "막힘", "committed": False, "reason": reason})
            continue
        if dry.get("reason") == "absent":
            rows.append({**item, "class": "재적용 불필요(삭제 유지)", "committed": False, "reason": "absent"})
            continue
        if not (dry.get("ok") and dry.get("reason") == "ready"):
            rows.append({**item, "class": "막힘", "committed": False, "reason": reason})
            continue
        done, reason = _verified_payload(invoke(item, dry))
        committed = bool(done and done.get("committed") is True)
        if done and done.get("ok") and committed:
            rows.append({**item, "class": "커밋 확인", "committed": True, "reason": reason})
        else:
            rows.append({**item, "class": "막힘", "committed": committed, "reason": reason})
    try:
        copied = bool(write_report(rows))
    except Exception:
        copied = False
    open_service = copied and all(row["class"] in OPEN_OK for row in rows)
    public = [{k: v for k, v in row.items() if k != "expect"} for row in rows]
    return {"open_service": open_service, "rows": public, "copied": copied, "ok": open_service}


def reapply_extra(item: dict, dry: dict | None) -> list[str]:
    """delete --reapply 인자. --leave-open-ledger는 붙이지 않는다(원장이 열려 있으면 막힘 → 사람이 본다)."""
    extra = ["--reapply"]
    expect = item.get("expect") or {}
    if expect:
        extra.append("--expect")
        extra.extend(f"{sid}:{fp}" for sid, fp in sorted(expect.items()))
    if dry is not None:
        extra.extend(["--post-fp", str(dry.get("post_fp") or ""), "--comment-fp", str(dry.get("comment_fp") or ""),
                      "--apply", "--confirm", str(dry.get("confirm") or "")])
    return extra


# ---------------------------------------------------------------- status

def status_of(ledger: Path, receipt: str, user_id: int, *, now: datetime | None = None) -> dict:
    mine = _mine(ledger, receipt, user_id)
    stages = [r["stage"] for r in mine if r["stage"] in STAGES]
    stops = [r for r in mine if r["stage"] == "청구중단"]
    blocks = [r for r in mine if r["stage"] == "막힘"]
    dates = _dates(ledger, receipt, user_id)
    due = date.fromisoformat(dates["due"]) if dates["due"] else None
    return {
        "ok": True, "reason": "status", "receipt": receipt, "user_id": user_id, **dates,
        "overdue": bool(due and today_kst(now) > due),
        "stage": stages[-1] if stages else None,
        "open": bool(stages and stages[-1] == "실행시작"),
        "stop": ({"detail": stops[-1]["detail"], "committed": stops[-1]["committed"], "at": stops[-1]["stamp"]}
                 if stops else None),
        "removed_keys": len(removed_keys(ledger, receipt, user_id)),
        "blocked": {"detail": blocks[-1]["detail"], "at": blocks[-1]["stamp"]} if blocks else None,
    }


# ---------------------------------------------------------------- CLI

def _refuse_destination(argv: list[str]) -> bool:
    for arg in argv:
        if arg.split("=", 1)[0] in _DESTINATION_FLAGS:
            return True
    return False


def _print(result: dict) -> int:
    print(json.dumps({k: v for k, v in result.items() if k not in ("entry", "gate", "args")}, ensure_ascii=False))
    return 0 if result.get("ok") else 2


class _BadArguments(Exception):
    pass


class _QuietParser(argparse.ArgumentParser):
    def error(self, message: str):  # noqa: ARG002
        raise _BadArguments()


COMMANDS = (
    "confirm-identity", "approve", "withdraw", "pin-host", "status",
    "stop-preview", "stop", "release-preview", "release", "dry-run", "execute", "reapply",
    "recopy", "settle-open",
)


def _parse(raw: list[str]) -> argparse.Namespace:
    parser = _QuietParser(description="계정 삭제 PC 래퍼", add_help=False, allow_abbrev=False)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--label", required=True)
    parser.add_argument("--receipt", default="")
    parser.add_argument("--user", type=int, default=0)
    parser.add_argument("--received", default=None)
    parser.add_argument("--confirm", default=None)
    parser.add_argument("--post-fp", default="")
    parser.add_argument("--comment-fp", default="")
    parser.add_argument("--refund-from", default=None)
    parser.add_argument("--leave-open-ledger", action="store_true")
    parser.add_argument("--service-started-at", default=None)
    return parser.parse_args(raw)


def _valid_day(raw: str) -> bool:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw or ""):
        return False
    try:
        date.fromisoformat(raw)
    except ValueError:
        return False
    return True


def _check_args(args: argparse.Namespace) -> str | None:
    """원격에 넘기기 전에 래퍼가 거절할 인자. 서버도 같은 것을 거절한다."""
    if args.command in ("pin-host", "reapply", "recopy"):
        return None
    if not _TOKEN.fullmatch(args.receipt or "") or args.user <= 0:
        return "bad_arguments"
    if args.received is not None and (args.command != "confirm-identity" or not _valid_day(args.received)):
        return "bad_arguments"
    if args.refund_from is not None and (args.command not in ("dry-run", "execute") or not _valid_day(args.refund_from)):
        return "bad_arguments"
    if args.leave_open_ledger and args.command not in ("dry-run", "execute"):
        return "bad_arguments"
    if (args.post_fp or args.comment_fp) and (
        args.command not in ("dry-run", "execute")
        or not (_FP64.fullmatch(args.post_fp) and _FP64.fullmatch(args.comment_fp))
    ):
        return "bad_arguments"
    if args.service_started_at is not None and (
        args.command not in ("release-preview", "release") or not args.service_started_at.strip()
    ):
        return "bad_arguments"
    needs_confirm = args.command in ("stop", "release", "execute")
    if needs_confirm and not (args.confirm or "").strip():
        return "confirm_required"
    if not needs_confirm and args.confirm is not None:
        return "bad_arguments"
    if args.command == "execute" and not (args.post_fp and args.comment_fp):
        return "fp_required"
    return None


def _delete_options(args: argparse.Namespace) -> list[str]:
    extra = []
    if args.refund_from:
        extra += ["--refund-from", args.refund_from]
    if args.post_fp:
        extra += ["--post-fp", args.post_fp, "--comment-fp", args.comment_fp]
    if args.leave_open_ledger:
        extra.append("--leave-open-ledger")
    return extra


def main(argv: list[str] | None = None, *, runner=None, keyscan=None, encrypt=None,
         copy_root: Path | None = None, now: datetime | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if _refuse_destination(raw):
        return _print({"ok": False, "reason": "destination_argument", "committed": False})
    try:
        args = _parse(raw)
    except _BadArguments:
        return _print({"ok": False, "reason": "bad_arguments", "committed": False})
    refused = _check_args(args)
    if refused:
        return _print({"ok": False, "reason": refused, "committed": False})
    root = ledger_dir()
    copies = Path(copy_root) if copy_root is not None else COPY_DIR
    config_path = Path(os.environ.get("U5_WRAPPER_CONFIG", "").strip() or (root / "wrapper.json"))
    ledger = root / "ledger.txt"
    marker = root / "ledger.sha"
    known = root / f"known_hosts_{args.label}"
    gpg = copies / "ledger.txt.gpg"
    run = runner or _ssh
    config = load_config(config_path)
    enc = encrypt or _encryptor(config)

    def copied_after_write(written: bool) -> dict:
        # 장부에 줄을 쓴 뒤에는 언제나 암호화 사본과 지문 표식을 갱신한다.
        if not written:
            return {}
        return {"copied": write_copy(ledger, marker, enc, gpg)}

    if args.command == "pin-host":
        try:
            return _print(pin_host(_entry(config, args.label), known, keyscan=keyscan or _keyscan))
        except ValueError as exc:
            return _print({"ok": False, "reason": str(exc)})
    if args.command == "recopy":
        if not ledger.is_file() or ledger.stat().st_size == 0:
            return _print({"ok": False, "reason": "nothing_to_copy"})
        done = write_copy(ledger, marker, enc, gpg)
        return _print({"ok": done, "reason": "recopied" if done else "copy_failed"})
    if args.command == "status":
        return _print(status_of(ledger, args.receipt, args.user, now=now))
    local = {"confirm-identity": "본인확인완료", "approve": "삭제승인", "withdraw": "철회"}
    if args.command in local:
        stage = local[args.command]
        detail = ""
        if stage == "본인확인완료":
            detail = f"접수일={args.received or today_kst(now).isoformat()}"
        try:
            append_stage(ledger, args.receipt, args.user, stage, False, detail)
        except ValueError:
            return _print({"ok": False, "reason": "bad_transition"})
        copied = copied_after_write(True)
        body = {"ok": copied["copied"], "reason": stage if copied["copied"] else "copy_failed", "stage": stage,
                **copied, **_dates(ledger, args.receipt, args.user)}
        return _print(body)

    if args.command == "reapply":
        if "destination" in config:
            return _print({"ok": False, "reason": "operator_destination"})
        try:
            entry = _entry(config, args.label)
        except ValueError as exc:
            return _print({"ok": False, "reason": str(exc)})
        missing = identity_file_block(entry)
        if missing:
            return _print({"ok": False, "reason": missing})
        # 호스트 키가 고정되지 않았으면 ssh(StrictHostKeyChecking=yes)가 실패한다 → 건마다 remote_unreadable → 막힘.
        gate = {"entry": entry, "args": ssh_args(entry, known)}

        def invoke(item, dry):
            return call_remote(gate, args.label, "delete", receipt=item["receipt"], user_id=item["user_id"],
                               extra=reapply_extra(item, dry), runner=run)

        def write_report(rows):
            stamp = datetime.now(KST).strftime("%Y%m%dT%H%M%S")
            report = root / f"reapply_{stamp}.txt"
            suffix = 0
            while report.exists():
                suffix += 1
                report = root / f"reapply_{stamp}_{suffix}.txt"
            lines = [
                f"{row['receipt']}\t{row['user_id']}\t{row['class']}\t{str(bool(row['committed'])).lower()}"
                f"\t{clean_detail(row.get('reason', ''))}"
                for row in rows
            ]
            report.write_bytes(("\n".join(lines) + ("\n" if lines else "")).encode("utf-8"))
            return write_copy(
                report, report.with_name(report.name + ".sha"), enc,
                copies / f"{report.name}.gpg", ledger_gpg=gpg,
            )

        return _print(reapply_accounts(ledger, invoke=invoke, write_report=write_report))

    common = dict(receipt=args.receipt, user_id=args.user, ledger=ledger, marker=marker, known_hosts=known,
                  runner=run)
    if args.command == "settle-open":
        result = settle_open(config, args.label, now=now, **common)
        result.update(copied_after_write(result.pop("written")))
        if result.get("copied") is False:
            result.update(ok=False, reason="copy_failed")  # 줄은 남는다. recopy로 맞춘다
        return _print(result)
    if args.command == "stop-preview":
        result = preview(config, args.label, "stop", extra=[],
                         block=identity_block(stages_for(ledger, args.receipt, args.user)), **common)
        return _print(_preview_body(result, ledger, args, copied_after_write))
    if args.command == "release-preview":
        extra = ["--service-started-at", args.service_started_at] if args.service_started_at else []
        result = preview(config, args.label, "release-stuck", extra=extra,
                         block=identity_block(stages_for(ledger, args.receipt, args.user)), **common)
        return _print(_preview_body(result, ledger, args, copied_after_write, dated=False))
    if args.command == "dry-run":
        result = prepare_delete(config, args.label, extra=_delete_options(args), **common)
        return _print(_preview_body(result, ledger, args, copied_after_write))
    if args.command == "stop":
        result = apply_stop(config, args.label, confirm=args.confirm, **common)
        return _print(_apply_body(result, copied_after_write))
    if args.command == "release":
        extra = ["--service-started-at", args.service_started_at] if args.service_started_at else []
        result = apply_release(config, args.label, confirm=args.confirm, extra=extra, **common)
        return _print(_apply_body(result, copied_after_write))
    if args.command == "execute":
        result = execute_delete(
            config, args.label, encrypt=enc, gpg_path=gpg, confirm=args.confirm,
            options=_delete_options(args), leave_open=args.leave_open_ledger, **common,
        )
        if result.pop("written", False) and "copied" not in result:
            result.update(copied_after_write(True))
        return _print(result)
    return _print({"ok": False, "reason": "unknown_command"})


def _preview_body(result: dict, ledger: Path, args, copied_after_write, *, dated: bool = True) -> dict:
    if result.get("payload") is not None:
        body = _public(result["payload"])
    else:
        body = {k: v for k, v in result.items() if k not in ("written", "gate", "verified")}
    if dated:
        body.update(_dates(ledger, args.receipt, args.user))
    body.update(copied_after_write(bool(result.get("written"))))
    return body


def _apply_body(result: dict, copied_after_write) -> dict:
    if result.get("payload") is not None:
        body = _public(result["payload"])
    else:
        body = {k: v for k, v in result.items() if k not in ("written", "gate", "called")}
    body.update(copied_after_write(bool(result.get("written"))))
    return body


def _ssh(args: list[str]) -> dict:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=SSH_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return {"stdout": "", "returncode": None}
    return {"stdout": proc.stdout, "returncode": proc.returncode}


def _keyscan(ip: str) -> str:
    proc = subprocess.run(["ssh-keyscan", "-T", "5", ip], capture_output=True, text=True, timeout=20, check=False)
    return proc.stdout


def _gpg_path(path: Path) -> str:
    resolved = path.resolve()
    drive = resolved.drive.rstrip(":").lower()
    if not drive:
        return resolved.as_posix()
    rest = resolved.as_posix().split(":", 1)[1]
    return f"/{drive}{rest}"


def _encryptor(config: dict):
    """gpg_path·gnupg_home이 없으면 _encrypt 그대로(PATH의 gpg, 그 gpg의 기본 키링).

    있으면 그 실행 파일·그 키링 폴더로. 적혀 있는데 못 쓰는 값이면 암호화 실패(copy_failed).
    """
    program = config.get("gpg_path")
    home = config.get("gnupg_home")
    if program is None and home is None:
        return _encrypt

    def encrypt(raw: bytes, dest: Path) -> None:
        if program is not None and (
                not isinstance(program, str) or not Path(program).is_absolute() or not Path(program).is_file()):
            raise OSError("gpg_path")
        if home is not None and (
                not isinstance(home, str) or not Path(home).is_absolute() or not Path(home).is_dir()):
            raise OSError("gnupg_home")
        _encrypt(raw, dest, "gpg" if program is None else program, None if home is None else Path(home))

    return encrypt


def _encrypt(raw: bytes, dest: Path, program: str = "gpg", home: Path | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    # --homedir는 바깥 GNUPGHOME보다 앞선다. Git의 gpg는 `D:\…`를 상대 경로로 읽으므로 출력 경로와 같은 꼴로 바꾼다.
    args = [program, *([] if home is None else ["--homedir", _gpg_path(home)]),
            "--batch", "--yes", "-e", "-r", "ch2-platform-backup-2026", "--output", _gpg_path(dest)]
    if home is None:
        subprocess.run(args, input=raw, check=True)
        return
    try:
        done = subprocess.run(args, input=raw, check=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        _show_gpg_messages(exc.stderr)
        raise
    _show_gpg_messages(done.stderr)


def _show_gpg_messages(raw: bytes | None) -> None:
    """gpg의 오류 문장은 키링 경로를 담을 수 있다. 경로가 든 줄(구분자가 있는 줄)은 빼고 나머지만 stderr로 보인다."""
    for line in (raw or b"").decode("utf-8", "replace").splitlines():
        if "/" not in line and "\\" not in line:
            print(line, file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
