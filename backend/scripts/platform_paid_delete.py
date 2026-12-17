#!/usr/bin/env python3
"""결제 개시 뒤의 계정 삭제(PAY-P6A). 무료·유료 회원 모두 이 스크립트 한 길로 지운다.

운영 반영은 실행마다 T의 승인이 필요하다. 한 번에 한 회원.

    python scripts/platform_paid_delete.py stop   --user <회원번호> --receipt <접수번호> --label <라벨>
        --machine-id-file /etc/machine-id
    python scripts/platform_paid_delete.py delete --user <회원번호> --receipt <접수번호> --label <라벨>
        --machine-id-file /etc/machine-id [--post-fp <지문> --comment-fp <지문>] [--refund-from YYYY-MM-DD]
        [--leave-open-ledger] [--reapply [--expect <구독번호>:<key_fp> ...]]
    python scripts/platform_paid_delete.py release-stuck --user <회원번호> --receipt <접수번호> --label <라벨>
        --machine-id-file /etc/machine-id [--service-started-at <시각>] [--operator <이름>] [--reason <이유>]

기본은 미리보기다. 반영은 --apply --confirm "<미리보기가 준 문구>"를 붙인다.
접속은 서버 설정의 회원 DB다. 접속 인자(--database-url, --database)는 받지 않는다.
시험은 환경 변수 U5_TEST_DATABASE_URL만 쓰고 확인 문구가 "TEST "로 시작한다. 서버 트리에서는 그 변수를 거절한다.
출력은 한 줄 JSON, 정상 0, 거절·실패 2. 결제가 열려 있어도, 일시정지여도 돈다(--reapply만 일시정지 중에 돈다).

stop: 해지 예약을 켜고 커밋한 뒤, 키가 든 구독마다 토스 키 삭제를 한 번 부른다. 성공한 구독만 DB의 키를 비운다.
    구독별 결과 removed / none / failed / unknown / clear_failed. 하나라도 removed·none이 아니면 key_not_removed(종료 2).
    한 실행 안에서 다시 부르지 않는다. 다시 돌리면 키가 남은 구독만 다시 부른다.
    removed에는 키 지문(key_fp)이 붙는다. 삭제 장부에 적어 복원 뒤 재적용(--reapply --expect)에 쓴다.
delete: 토스를 부르지 않는다. 키가 남았거나(key_left) 해지 예약이 안 된 살아 있는 구독이 있으면(subscription_live) 거절한다.
    원장에 미확정·확인 표시가 있으면 payment_open. --leave-open-ledger는 그것만 통과시킨다.
    원장(payment_ledger)은 한 행도 바꾸지 않는다. refund_hint는 참고값이다. 이 스크립트는 환불하지 않는다.
    --leave-open-ledger라도 열린 시도가 10분 안에 손대진 것이면 open_too_recent(10분 뒤 다시).
release-stuck: 서버 재시작으로 멈춘 AI 예약(서비스 시작 전에 만들어졌고 30분이 지난 reserved)을 푼다.
    결제가 열려 있어도 돈다(옛 u5_free_delete.py --release-stuck은 결제가 열리면 billing_not_paused).
    서비스 시작 시각은 --service-started-at, 없으면 systemctl(옛 스크립트의 read_service_start 그대로).
    운영자는 그 시각 뒤로 그 회원의 작업이 살아 있지 않음을 확인한다. 결제 쪽은 읽지도 쓰지도 않는다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path[:0] = [str(ROOT)]

_DESTINATION_FLAGS = ("--database-url", "--database")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,40}")
_EXPECT = re.compile(r"([0-9]{1,10}):([0-9a-f]{12})")


class _BadArguments(Exception):
    pass


class _QuietParser(argparse.ArgumentParser):
    """인자 오류를 stderr에 찍지 않는다(인자 값이 새지 않게)."""

    def error(self, message: str):  # noqa: ARG002
        raise _BadArguments()


def _user_id(raw: str) -> int:
    if not re.fullmatch(r"[0-9]{1,18}", raw) or int(raw) <= 0:
        raise argparse.ArgumentTypeError("user")
    return int(raw)


def _token(raw: str) -> str:
    if not _TOKEN.fullmatch(raw):
        raise argparse.ArgumentTypeError("token")
    return raw


def _fp(raw: str) -> str:
    if raw and not re.fullmatch(r"[0-9a-f]{64}", raw):
        raise argparse.ArgumentTypeError("fp")
    return raw


def _day(raw: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise argparse.ArgumentTypeError("date")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date") from exc


def _expect(raw: str) -> tuple[int, str]:
    match = _EXPECT.fullmatch(raw)
    if not match or not 0 < int(match.group(1)) < 2**31:
        raise argparse.ArgumentTypeError("expect")
    return int(match.group(1)), match.group(2)


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = _QuietParser(add_help=False, allow_abbrev=False)
    parser.add_argument("command")
    parser.add_argument("--user", type=_user_id, required=True)
    parser.add_argument("--receipt", type=_token, required=True)
    parser.add_argument("--label", type=_token, required=True)
    parser.add_argument("--machine-id-file", required=True)
    parser.add_argument("--post-fp", type=_fp, default="")
    parser.add_argument("--comment-fp", type=_fp, default="")
    parser.add_argument("--refund-from", type=_day, default=None)
    parser.add_argument("--leave-open-ledger", action="store_true")
    parser.add_argument("--reapply", action="store_true")
    parser.add_argument("--expect", type=_expect, nargs="+", default=None)
    parser.add_argument("--service-started-at", default=None)
    parser.add_argument("--operator", type=_token, default=None)
    parser.add_argument("--reason", default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default=None)
    return parser.parse_args(argv)


def _execute(argv: list[str]) -> dict:
    if any(arg.split("=", 1)[0] in _DESTINATION_FLAGS for arg in argv):
        return {"ok": False, "committed": False, "reason": "destination_argument"}
    try:
        args = _parse(argv)
    except _BadArguments:
        return {"ok": False, "committed": False, "reason": "bad_arguments"}
    expect: dict[int, str] = {}
    for sid, fp in args.expect or []:
        if sid in expect:
            return {"ok": False, "committed": False, "reason": "bad_arguments"}
        expect[sid] = fp
    try:
        from app.platform import paid_delete  # 설정 해석 실패도 아래에서 같은 꼴로 끝낸다
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "committed": False, "reason": f"internal_error type={type(exc).__name__}"}
    if args.command not in paid_delete.COMMANDS:
        return {"ok": False, "committed": False, "reason": "bad_arguments"}
    release = None
    if args.command == "release-stuck":
        if args.reason is not None and not re.fullmatch(r"[A-Za-z0-9 _.-]{1,80}", args.reason):
            return {"ok": False, "committed": False, "reason": "bad_arguments"}
        try:
            started = _service_start(args.service_started_at or "")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "committed": False, "reason": f"internal_error type={type(exc).__name__}"}
        release = {
            "started_at": started,
            "operator": args.operator or "operator",
            "reason": args.reason or "backend restarted",
        }
    elif args.service_started_at is not None or args.operator is not None or args.reason is not None:
        return {"ok": False, "committed": False, "reason": "bad_arguments"}
    return paid_delete.run(
        args.command, user=args.user, receipt=args.receipt, label=args.label,
        machine_id_file=args.machine_id_file, apply=args.apply, confirm=args.confirm,
        post_fp=args.post_fp, comment_fp=args.comment_fp, leave_open=args.leave_open_ledger,
        reapply=args.reapply, expect=expect or None, refund_from=args.refund_from, release=release,
    )


def _service_start(explicit: str):
    """서비스 시작 시각. 옛 스크립트(u5_free_delete.py)의 read_service_start를 고치지 않고 파일에서 가져다 쓴다."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("u5_free_delete_for_p6a", ROOT / "scripts" / "u5_free_delete.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.read_service_start(explicit)


def _emit(line: str) -> bool:
    """한 줄을 쓴다. 출력이 닫혔거나 쓰기가 실패하면 조용히 False."""
    if sys.stdout is None:
        return False
    try:
        print(line, flush=True)
        return True
    except Exception:  # noqa: BLE001 - 반영은 이미 끝났을 수 있다. traceback 대신 종료 코드로 알린다
        pass
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except Exception:  # noqa: BLE001
        pass
    return False


def main(argv: list[str] | None = None) -> int:
    result = _execute(list(sys.argv[1:] if argv is None else argv))
    return 0 if _emit(json.dumps(result, ensure_ascii=False)) and result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
