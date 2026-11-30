"""무료 계정 삭제 스크립트. 기본은 dry-run이다.

접속은 서버 설정의 회원 DB다. --database-url 과 --database 는 받지 않는다.
시험은 환경 변수 U5_TEST_DATABASE_URL 만 허용하고, 확인 문구에 TEST 가 있어야 한다.
서버 트리(/opt/ch2_Macro)에서는 그 변수를 거부한다.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, text

from app.platform.free_delete import delete_account, release_stuck, test_url_block

_DESTINATION_FLAGS = ("--database-url", "--database")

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


def _refuses_destination_flag(argv: list[str]) -> bool:
    for arg in argv:
        name = arg.split("=", 1)[0]
        if name in _DESTINATION_FLAGS:
            return True
    return False


def connection_url(phrase: str) -> tuple[str | None, str | None]:
    blocked = test_url_block(phrase)
    if blocked:
        return None, blocked
    test_url = os.environ.get("U5_TEST_DATABASE_URL", "").strip()
    if test_url:
        return test_url, None
    from app.config import settings
    url = (settings.platform_database_url or "").strip()
    if not url:
        return None, "database_unconfigured"
    return url, None


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if _refuses_destination_flag(raw):
        print(json.dumps({"ok": False, "reason": "destination_argument", "committed": False}, ensure_ascii=False))
        return 2
    parser = argparse.ArgumentParser(description="무료 계정 한 건 삭제")
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--phrase", required=True)
    parser.add_argument("--machine-id-file", required=True)
    parser.add_argument("--post-fp", default="")
    parser.add_argument("--comment-fp", default="")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--release-stuck", action="store_true")
    parser.add_argument("--service-started-at", default="")
    parser.add_argument("--operator", default="operator")
    parser.add_argument("--reason", default="backend restarted")
    args = parser.parse_args(raw)
    url, blocked = connection_url(args.phrase)
    if blocked or not url:
        print(json.dumps({"ok": False, "reason": blocked or "database_unconfigured", "committed": False}, ensure_ascii=False))
        return 2
    engine = create_engine(url)
    with engine.connect() as conn:
        database_name = str(conn.execute(text("SELECT current_database()")).scalar())
    if args.release_stuck:
        started = read_service_start(args.service_started_at)
        result = release_stuck(
            engine, args.user, started, execute=args.execute, operator=args.operator,
            reason=args.reason, phrase=args.phrase, receipt=args.receipt, label=args.label,
            database_name=database_name, machine_id_file=args.machine_id_file,
        )
    else:
        result = delete_account(
            engine, user_id=args.user, receipt=args.receipt, label=args.label,
            database_name=database_name, phrase=args.phrase, execute=args.execute,
            post_fp=args.post_fp, comment_fp=args.comment_fp, machine_id_file=args.machine_id_file,
        )
    print(json.dumps({k: v for k, v in result.items() if k != "user_email"}, ensure_ascii=False))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
