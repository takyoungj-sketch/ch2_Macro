#!/usr/bin/env python3
"""구독 해지 예약 걸기·남은 빌링키 지우기. 운영 반영은 실행마다 T의 승인이 필요하다.

    python scripts/platform_billing_refund.py block --sub <구독ID>
    python scripts/platform_billing_refund.py block-all
    python scripts/platform_billing_refund.py leftover-keys
    python scripts/platform_billing_refund.py drop-key --sub <구독ID>

기본은 미리보기다. 반영은 --apply --confirm "<미리보기가 준 문구>"를 붙인다(leftover-keys는 읽기만 한다).
접속은 서버 설정의 회원 DB다. 접속 인자는 받지 않는다. 출력은 한 줄 JSON, 정상 0, 거절·실패 2(출력 실패 포함).

종료 2에 아무 출력이 없으면 반영됐을 수도 있다. 미리보기를 다시 돌려 확인한다.
반영 명령(--apply)은 한 번에 하나만 돌린다. busy가 나오면 아무것도 바뀌지 않았으니 잠시 뒤 미리보기부터 다시 한다.

block-all은 결제 일시정지 중에만 쓴다. 일시정지를 적용한 백엔드 재시작이 끝난 뒤에 돌린다.
재시작 전에 접수된 신청이 뒤늦게 카드 키를 저장할 수 있기 때문이다.
결제를 다시 열기 직전에 미리보기가 n=0인지 확인한다. 이 확인도 그 재시작 뒤에 한 것이어야 한다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path[:0] = [str(ROOT)]

_DESTINATION_FLAGS = ("--database-url", "--database")


class _BadArguments(Exception):
    pass


class _QuietParser(argparse.ArgumentParser):
    """인자 오류를 stderr에 찍지 않는다(인자 값이 새지 않게)."""

    def error(self, message: str):  # noqa: ARG002
        raise _BadArguments()


def _sub_id(raw: str) -> int:
    # 구독 잠금이 integer라 그 범위만 받는다.
    if not re.fullmatch(r"[0-9]{1,10}", raw) or not 0 < int(raw) < 2**31:
        raise argparse.ArgumentTypeError("sub")
    return int(raw)


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = _QuietParser(add_help=False, allow_abbrev=False)
    parser.add_argument("command")
    parser.add_argument("--sub", type=_sub_id, default=None)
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
    try:
        from app.platform import billing_refund  # 설정 해석 실패도 아래에서 같은 꼴로 끝낸다
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "committed": False, "reason": f"internal_error type={type(exc).__name__}"}
    if args.command not in billing_refund.COMMANDS:
        return {"ok": False, "committed": False, "reason": "bad_arguments"}
    return billing_refund.run(args.command, sub=args.sub, apply=args.apply, confirm=args.confirm)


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
        # 끝날 때 남은 버퍼를 다시 flush하다 실패하지 않게 stdout을 버린다.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except Exception:  # noqa: BLE001
        pass
    return False


def main(argv: list[str] | None = None) -> int:
    result = _execute(list(sys.argv[1:] if argv is None else argv))
    return 0 if _emit(json.dumps(result)) and result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
