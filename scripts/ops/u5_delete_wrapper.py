"""PC에서만 도는 무료 삭제 래퍼. 목적지는 라벨 매핑으로만 고른다.

python scripts/ops/u5_delete_wrapper.py <confirm-identity|approve|withdraw|pin-host|dry-run|execute|recover|reapply> --label <라벨> --receipt <접수번호> --user <번호>

IP, 호스트, DB URL을 받는 인자는 없다. 서버에서 S1을 래퍼 없이 실행하는 것은 런북에서 금지한다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

STAGES = ("본인확인완료", "삭제승인", "철회", "실행시작", "완료", "실패")
TRANSITIONS = {
    None: {"본인확인완료"},
    "본인확인완료": {"삭제승인", "철회"},
    "삭제승인": {"실행시작", "철회"},
    "실행시작": {"완료", "실패"},
    "실패": {"실행시작"},
}
REMOTE_ROOT = "/opt/ch2_Macro/backend"
LEDGER_DIR = Path(r"D:\CH2_backup\deletion_ledger")
COPY_DIR = Path(r"G:\CH2_backup\deletion_ledger")
KST = timezone(timedelta(hours=9))
OPEN_OK = {"재적용 불필요(삭제 유지)", "커밋 확인"}
_DESTINATION_FLAGS = ("--database-url", "--database", "--ip", "--host", "--destination")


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


def ssh_args(entry: dict, known_hosts: Path) -> list[str]:
    return [
        "ssh",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts}",
        f"{entry.get('ssh_user', 'ubuntu')}@{entry['ip']}",
    ]


def remote_command(entry: dict, label: str, *, receipt: str, user_id: int, execute: bool,
                   release: bool, post_fp: str = "", comment_fp: str = "",
                   service_started_at: str = "") -> str:
    phrase = f"삭제 {receipt} {user_id} {label} {entry['database_name']}"
    cmd = [
        "python", "-m", "scripts.u5_free_delete",
        "--user", str(user_id),
        "--receipt", receipt,
        "--label", label,
        "--phrase", phrase,
        "--machine-id-file", "/etc/machine-id",
        "--post-fp", post_fp,
        "--comment-fp", comment_fp,
    ]
    if release:
        cmd.append("--release-stuck")
        if service_started_at:
            cmd.extend(["--service-started-at", service_started_at])
    if execute:
        cmd.append("--execute")
    quoted = " ".join(shlex.quote(part) for part in cmd)
    return f"cd {REMOTE_ROOT} && {quoted}"


def _lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def stages_for(path: Path, receipt: str, user_id: int) -> list[str]:
    found = []
    for line in _lines(path):
        parts = line.split("\t")
        if len(parts) > 3 and parts[0] == receipt and parts[1] == str(user_id):
            found.append(parts[3])
    return found


def last_stage(path: Path) -> str | None:
    lines = _lines(path)
    if not lines:
        return None
    parts = lines[-1].split("\t")
    return parts[3] if len(parts) > 3 else None


def approval_block(stages: list[str]) -> str | None:
    if "철회" in stages:
        return "withdrawn"
    if "본인확인완료" not in stages:
        return "identity_missing"
    if "삭제승인" not in stages or stages.index("삭제승인") < stages.index("본인확인완료"):
        return "approval_missing"
    return None


def append_stage(path: Path, receipt: str, user_id: int, stage: str, committed: bool) -> None:
    if stage not in STAGES:
        raise ValueError("bad_stage")
    prior = stages_for(path, receipt, user_id)
    current = prior[-1] if prior else None
    if stage not in TRANSITIONS.get(current, set()):
        raise ValueError("bad_transition")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{receipt}\t{user_id}\t{stamp}\t{stage}\t{str(committed).lower()}\n")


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


def _payload(raw: dict, entry: dict) -> dict:
    if raw.get("ip") and raw.get("ip") != entry["ip"]:
        return {"ok": False, "reason": "destination_mismatch"}
    payload = {}
    if raw.get("stdout"):
        try:
            payload = json.loads(raw["stdout"])
        except json.JSONDecodeError:
            return {"ok": False, "reason": "remote_unreadable"}
    server = payload.get("server_id", raw.get("machine_id_hash12"))
    database = payload.get("database", raw.get("database"))
    if server != entry["machine_id_hash12"]:
        return {"ok": False, "reason": "machine_id_mismatch"}
    if database != entry["database_name"]:
        return {"ok": False, "reason": "database_mismatch"}
    return {"ok": True, "reason": "ready", "payload": payload}


def prepare_delete(config: dict, label: str, *, receipt: str, user_id: int, ledger: Path,
                   marker: Path, known_hosts: Path, runner, encrypt=None) -> dict:
    if "destination" in config:
        return {"ok": False, "reason": "operator_destination"}
    try:
        entry = _entry(config, label)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    if last_stage(ledger) == "실행시작":
        return {"ok": False, "reason": "ledger_open"}
    blocked = approval_block(stages_for(ledger, receipt, user_id))
    if blocked:
        return {"ok": False, "reason": blocked}
    if ledger.exists() and not copy_matches(ledger, marker):
        return {"ok": False, "reason": "copy_mismatch"}
    if not known_hosts.is_file():
        return {"ok": False, "reason": "host_unpinned"}
    args = ssh_args(entry, known_hosts)
    host = args[-1].split("@", 1)[-1]
    if host != entry["ip"] or "StrictHostKeyChecking=yes" not in args:
        return {"ok": False, "reason": "destination_mismatch"}
    remote = remote_command(entry, label, receipt=receipt, user_id=user_id, execute=False, release=False)
    if "--database-url" in remote or "--database " in remote:
        return {"ok": False, "reason": "destination_argument"}
    observed = runner(args + [remote])
    checked = _payload(observed, entry)
    if not checked.get("ok"):
        return checked
    return {"ok": True, "reason": "ready", "entry": {"ip": entry["ip"]}, "payload": checked.get("payload")}


def execute_delete(config: dict, label: str, *, receipt: str, user_id: int, ledger: Path,
                   marker: Path, known_hosts: Path, runner, encrypt, script,
                   gpg_path: Path | None = None) -> dict:
    prepared = prepare_delete(
        config, label, receipt=receipt, user_id=user_id, ledger=ledger, marker=marker,
        known_hosts=known_hosts, runner=runner, encrypt=encrypt,
    )
    if not prepared.get("ok"):
        return {**prepared, "called": False, "committed": False}
    try:
        append_stage(ledger, receipt, user_id, "실행시작", False)
    except OSError:
        return {"ok": False, "reason": "ledger_write_failed", "called": False, "committed": False}
    except ValueError:
        return {"ok": False, "reason": "bad_transition", "called": False, "committed": False}
    result = script()
    committed = bool(result.get("committed"))
    stage = "완료" if result.get("ok") and committed else "실패"
    append_stage(ledger, receipt, user_id, stage, committed)
    copied = write_copy(ledger, marker, encrypt, gpg_path or (COPY_DIR / "ledger.txt.gpg"))
    return {
        "ok": bool(result.get("ok")),
        "reason": result.get("reason"),
        "called": True,
        "committed": committed,
        "copied": copied,
    }


def _payload_dict(observed) -> dict | None:
    if not isinstance(observed, dict):
        return None
    raw = observed.get("stdout")
    if raw is None and ("ok" in observed or "reason" in observed or "committed" in observed):
        return observed
    if raw is None or not str(raw).strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def reapply_accounts(ledger: Path, *, invoke, write_report) -> dict:
    """복원 재적용. 장부 단계는 바꾸지 않는다."""
    rows = []
    for item in reapply_targets(ledger):
        if item["stage"] == "실행시작":
            rows.append({**item, "class": "운영자 확인 필요", "committed": False})
            continue
        dry = _payload_dict(invoke(item, False))
        if dry is None:
            rows.append({**item, "class": "막힘", "committed": False})
            continue
        if dry.get("reason") == "absent":
            rows.append({**item, "class": "재적용 불필요(삭제 유지)", "committed": False})
            continue
        if not (dry.get("ok") and dry.get("reason") == "ready"):
            rows.append({**item, "class": "막힘", "committed": False})
            continue
        done = _payload_dict(invoke(item, True))
        committed = bool(done and done.get("committed") is True)
        if done and done.get("ok") and committed:
            rows.append({**item, "class": "커밋 확인", "committed": True})
        else:
            rows.append({**item, "class": "막힘", "committed": committed})
    try:
        copied = bool(write_report(rows))
    except Exception:
        copied = False
    open_service = copied and all(row["class"] in OPEN_OK for row in rows)
    return {"open_service": open_service, "rows": rows, "copied": copied, "ok": open_service}


def reapply_targets(ledger: Path) -> list[dict]:
    latest: dict[str, dict] = {}
    for line in _lines(ledger):
        receipt, user_id, _stamp, stage, _committed = line.split("\t")
        latest[user_id] = {"receipt": receipt, "user_id": int(user_id), "stage": stage}
    chosen = []
    for item in latest.values():
        if item["stage"] == "철회":
            continue
        if item["stage"] in {"실행시작", "완료"}:
            chosen.append(item)
    return chosen


def _refuse_destination(argv: list[str]) -> bool:
    for arg in argv:
        if arg.split("=", 1)[0] in _DESTINATION_FLAGS:
            return True
    return False


def _print(result: dict) -> int:
    print(json.dumps({k: v for k, v in result.items() if k != "entry"}, ensure_ascii=False))
    return 0 if result.get("ok") else 2


def main(argv: list[str] | None = None, *, runner=None, keyscan=None, encrypt=None,
         copy_root: Path | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if _refuse_destination(raw):
        return _print({"ok": False, "reason": "destination_argument", "committed": False})
    parser = argparse.ArgumentParser(description="무료 삭제 PC 래퍼")
    parser.add_argument("command", choices=(
        "confirm-identity", "approve", "withdraw", "pin-host", "dry-run", "execute", "recover", "reapply",
    ))
    parser.add_argument("--label", required=True)
    parser.add_argument("--receipt", default="")
    parser.add_argument("--user", type=int, default=0)
    parser.add_argument("--post-fp", default="")
    parser.add_argument("--comment-fp", default="")
    parser.add_argument("--service-started-at", default="")
    args = parser.parse_args(raw)
    root = ledger_dir()
    copies = Path(copy_root) if copy_root is not None else COPY_DIR
    config_path = Path(os.environ.get("U5_WRAPPER_CONFIG", "").strip() or (root / "wrapper.json"))
    ledger = root / "ledger.txt"
    marker = root / "ledger.sha"
    known = root / f"known_hosts_{args.label}"
    config = load_config(config_path)
    try:
        if args.command == "pin-host":
            return _print(pin_host(_entry(config, args.label), known, keyscan=keyscan or _keyscan))
        if args.command == "confirm-identity":
            append_stage(ledger, args.receipt, args.user, "본인확인완료", False)
            return _print({"ok": True, "reason": "본인확인완료"})
        if args.command == "approve":
            append_stage(ledger, args.receipt, args.user, "삭제승인", False)
            return _print({"ok": True, "reason": "삭제승인"})
        if args.command == "withdraw":
            append_stage(ledger, args.receipt, args.user, "철회", False)
            return _print({"ok": True, "reason": "철회"})
    except ValueError:
        return _print({"ok": False, "reason": "bad_transition"})
    if args.command == "reapply":
        entry = _entry(config, args.label)

        def invoke(item, execute):
            remote = remote_command(
                entry, args.label, receipt=item["receipt"], user_id=item["user_id"],
                execute=execute, release=False, post_fp=args.post_fp, comment_fp=args.comment_fp,
            )
            return (runner or _ssh)(ssh_args(entry, known) + [remote])

        def write_report(rows):
            stamp = datetime.now(KST).strftime("%Y%m%dT%H%M%S")
            report = root / f"reapply_{stamp}.txt"
            suffix = 0
            while report.exists():
                suffix += 1
                report = root / f"reapply_{stamp}_{suffix}.txt"
            lines = [
                f"{row['receipt']}\t{row['user_id']}\t{row['class']}\t{str(bool(row['committed'])).lower()}"
                for row in rows
            ]
            report.write_bytes(("\n".join(lines) + ("\n" if lines else "")).encode("utf-8"))
            return write_copy(
                report, report.with_name(report.name + ".sha"), encrypt or _encrypt,
                copies / f"{report.name}.gpg", ledger_gpg=copies / "ledger.txt.gpg",
            )

        return _print(reapply_accounts(ledger, invoke=invoke, write_report=write_report))
    if args.command == "dry-run":
        return _print(prepare_delete(
            config, args.label, receipt=args.receipt, user_id=args.user, ledger=ledger,
            marker=marker, known_hosts=known, runner=runner or _ssh,
        ))
    if args.command == "recover":
        prepared = prepare_delete(
            config, args.label, receipt=args.receipt, user_id=args.user, ledger=ledger,
            marker=marker, known_hosts=known, runner=runner or _ssh,
        )
        if not prepared.get("ok"):
            return _print(prepared)
        entry = _entry(config, args.label)
        remote = remote_command(
            entry, args.label, receipt=args.receipt, user_id=args.user, execute=True,
            release=True, service_started_at=args.service_started_at,
        )
        observed = (runner or _ssh)(ssh_args(entry, known) + [remote])
        payload = json.loads(observed["stdout"]) if observed.get("stdout") else observed
        return _print(payload)
    if args.command == "execute":
        entry = _entry(config, args.label)
        remote = remote_command(
            entry, args.label, receipt=args.receipt, user_id=args.user, execute=True, release=False,
            post_fp=args.post_fp, comment_fp=args.comment_fp,
        )

        def script():
            observed = (runner or _ssh)(ssh_args(entry, known) + [remote])
            if observed.get("stdout"):
                return json.loads(observed["stdout"])
            return observed

        return _print(execute_delete(
            config, args.label, receipt=args.receipt, user_id=args.user, ledger=ledger,
            marker=marker, known_hosts=known, runner=runner or _ssh,
            encrypt=encrypt or _encrypt, script=script, gpg_path=copies / "ledger.txt.gpg",
        ))
    return _print({"ok": False, "reason": "unknown_command"})


def _ssh(args: list[str]) -> dict:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=120, check=False)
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


def _encrypt(raw: bytes, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["gpg", "--batch", "--yes", "-e", "-r", "ch2-platform-backup-2026", "--output", _gpg_path(dest)],
        input=raw, check=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
