"""무료 계정 삭제 스크립트. 기본은 dry-run이다.

예: python -m scripts.u5_free_delete --user 1 --receipt R1 --label lab --database ch2_platform_u5test --phrase "..." --machine-id-file id.txt
실행은 --execute 를 더한다. 정리는 --release-stuck --service-started-at 시각 이다.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine

from app.platform.free_delete import delete_account, release_stuck

_ZONES = {"UTC": timezone.utc, "KST": timezone(timedelta(hours=9))}


def parse_started(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("ActiveEnterTimestamp"):
        text = text.split("=", 1)[1].strip()
    if not text or text.lower() == "n/a":
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
    if parsed is not None:
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    parts = text.rsplit(" ", 1)
    zone = _ZONES.get(parts[-1]) if len(parts) == 2 else None
    body = parts[0] if zone else text
    try:
        parsed = datetime.strptime(body, "%a %Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return parsed.replace(tzinfo=zone or timezone.utc)


def read_service_start(explicit: str, unit: str = "ch2-macro-backend") -> datetime | None:
    if explicit:
        return parse_started(explicit)
    try:
        proc = subprocess.run(
            ["systemctl", "show", "-p", "ActiveEnterTimestamp", unit],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_started(proc.stdout or "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="무료 계정 한 건 삭제")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--phrase", required=True)
    parser.add_argument("--machine-id-file", required=True)
    parser.add_argument("--post-fp", default="")
    parser.add_argument("--comment-fp", default="")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--release-stuck", action="store_true")
    parser.add_argument("--service-started-at", default="")
    parser.add_argument("--operator", default="operator")
    parser.add_argument("--reason", default="backend restarted")
    args = parser.parse_args(argv)
    engine = create_engine(args.database_url)
    if args.release_stuck:
        started = read_service_start(args.service_started_at)
        result = release_stuck(
            engine, args.user, started, execute=args.execute, operator=args.operator,
            reason=args.reason, phrase=args.phrase, receipt=args.receipt, label=args.label,
            database_name=args.database, machine_id_file=args.machine_id_file,
        )
    else:
        result = delete_account(
            engine, user_id=args.user, receipt=args.receipt, label=args.label,
            database_name=args.database, phrase=args.phrase, execute=args.execute,
            post_fp=args.post_fp, comment_fp=args.comment_fp, machine_id_file=args.machine_id_file,
        )
    print(json.dumps({k: v for k, v in result.items() if k != "user_email"}, ensure_ascii=False))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
