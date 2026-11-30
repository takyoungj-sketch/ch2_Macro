"""PC에서만 도는 무료 삭제 래퍼. 목적지는 라벨 매핑으로만 고른다."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

STAGES = ("본인확인완료", "삭제승인", "철회", "실행시작", "완료", "실패")


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _entry(config: dict, label: str) -> dict:
    labels = config.get("labels") or {}
    if label not in labels:
        raise ValueError("unknown_label")
    entry = labels[label]
    for key in ("ip", "host_key_fingerprint", "machine_id_hash12"):
        if not str(entry.get(key) or "").strip():
            raise ValueError("incomplete_label")
    if label != "prod":
        prod = labels.get("prod")
        if prod and prod.get("ip") == entry.get("ip"):
            raise ValueError("restore_ip_same")
    return entry


def ssh_args(entry: dict, known_hosts: Path) -> list[str]:
    known_hosts.write_text(
        f"{entry['ip']} {entry['host_key_fingerprint']}\n", encoding="utf-8"
    )
    return [
        "ssh",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts}",
        f"{entry.get('ssh_user', 'ubuntu')}@{entry['ip']}",
    ]


def _lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def last_stage(path: Path) -> str | None:
    lines = _lines(path)
    if not lines:
        return None
    parts = lines[-1].split("\t")
    return parts[3] if len(parts) > 3 else None


def append_stage(path: Path, receipt: str, user_id: int, stage: str, committed: bool) -> None:
    if stage not in STAGES:
        raise ValueError("bad_stage")
    from datetime import datetime, timezone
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


def write_copy(ledger: Path, marker: Path, encrypt) -> bool:
    try:
        encrypt(ledger.read_bytes())
    except Exception:
        return False
    marker.write_text(ledger_digest(ledger), encoding="utf-8")
    return True


def prepare_delete(config: dict, label: str, *, ledger: Path, marker: Path, known_hosts: Path,
                   runner, encrypt) -> dict:
    if "destination" in config:
        return {"ok": False, "reason": "operator_destination"}
    try:
        entry = _entry(config, label)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    if last_stage(ledger) == "실행시작":
        return {"ok": False, "reason": "ledger_open"}
    if ledger.exists() and not copy_matches(ledger, marker):
        return {"ok": False, "reason": "copy_mismatch"}
    args = ssh_args(entry, known_hosts)
    if "StrictHostKeyChecking=yes" not in args:
        return {"ok": False, "reason": "ssh_not_strict"}
    observed = runner(ip=entry["ip"], fingerprint=entry["host_key_fingerprint"], args=args)
    if observed.get("ip") != entry["ip"] or observed.get("fingerprint") != entry["host_key_fingerprint"]:
        return {"ok": False, "reason": "destination_mismatch"}
    if observed.get("machine_id_hash12") != entry["machine_id_hash12"]:
        return {"ok": False, "reason": "machine_id_mismatch"}
    return {"ok": True, "reason": "ready", "entry": {"ip": entry["ip"]}}


def execute_delete(config: dict, label: str, *, receipt: str, user_id: int, ledger: Path,
                   marker: Path, known_hosts: Path, runner, encrypt, script) -> dict:
    prepared = prepare_delete(
        config, label, ledger=ledger, marker=marker, known_hosts=known_hosts,
        runner=runner, encrypt=encrypt,
    )
    if not prepared.get("ok"):
        return {**prepared, "called": False, "committed": False}
    try:
        append_stage(ledger, receipt, user_id, "실행시작", False)
    except OSError:
        return {"ok": False, "reason": "ledger_write_failed", "called": False, "committed": False}
    result = script()
    committed = bool(result.get("committed"))
    stage = "완료" if result.get("ok") and committed else "실패"
    append_stage(ledger, receipt, user_id, stage, committed)
    copied = write_copy(ledger, marker, encrypt)
    return {
        "ok": bool(result.get("ok")),
        "reason": result.get("reason"),
        "called": True,
        "committed": committed,
        "copied": copied,
    }


def reapply(ledger: Path, *, user_exists, run_delete) -> dict:
    blocked = []
    finished = []
    for item in reapply_targets(ledger):
        if not user_exists(item["user_id"]):
            finished.append({**item, "reason": "already_gone"})
            continue
        result = run_delete(item)
        if result.get("unclear") or not result.get("ok"):
            blocked.append({**item, "reason": result.get("reason") or "refused"})
        else:
            finished.append({**item, "reason": "reapplied"})
    return {"open_service": not blocked, "blocked": blocked, "finished": finished}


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
