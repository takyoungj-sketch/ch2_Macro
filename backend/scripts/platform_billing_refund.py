#!/usr/bin/env python3
"""구독 해지 예약 걸기·남은 빌링키 지우기·환불 대기 걸기·환불 반영·확인 표시 끄기·멈춘 결제 시도 닫기.

운영 반영은 실행마다 T의 승인이 필요하다.

    python scripts/platform_billing_refund.py block --sub <구독ID>
    python scripts/platform_billing_refund.py block-all
    python scripts/platform_billing_refund.py leftover-keys
    python scripts/platform_billing_refund.py drop-key --sub <구독ID>
    python scripts/platform_billing_refund.py refund-hold --order <주문번호>
    python scripts/platform_billing_refund.py refund-apply --order <주문번호> [--revoke | --keep-access]
    python scripts/platform_billing_refund.py review-off --order <주문번호> --why <no-refund | late-signal>
    python scripts/platform_billing_refund.py attempt-settle --order <주문번호>

기본은 미리보기다. 반영은 --apply --confirm "<미리보기가 준 문구>"를 붙인다(leftover-keys는 읽기만 한다).
접속은 서버 설정의 회원 DB다. 접속 인자는 받지 않는다. 출력은 한 줄 JSON, 정상 0, 거절·실패 2(출력 실패 포함).

종료 2에 아무 출력이 없으면 반영됐을 수도 있다. 미리보기를 다시 돌려 확인한다.
반영 명령(--apply)은 한 번에 하나만 돌린다. busy가 나오면 아무것도 바뀌지 않았으니 잠시 뒤 미리보기부터 다시 한다.

block-all은 결제 일시정지 중에만 쓴다. 일시정지를 적용한 백엔드 재시작이 끝난 뒤에 돌린다.
재시작 전에 접수된 신청이 뒤늦게 카드 키를 저장할 수 있기 때문이다.
결제를 다시 열기 직전에 미리보기가 n=0인지 확인한다. 이 확인도 그 재시작 뒤에 한 것이어야 한다.

수동 환불 순서: ① refund-hold → ② 현황 스크립트로 진행 중 결제 없음 확인 → ③ T가 토스 상점관리자에서 환불
→ ④ refund-apply(미리보기 → 반영) → ⑤ 현황 스크립트로 확인.
refund-apply는 토스가 취소라고 답한 만큼만 원장에 적는다. 환불 자체는 T가 상점관리자에서 한다.
이미 적은 금액과 같으면 already_applied이고 아무것도 바꾸지 않는다. 켜져 있는 확인 표시도 끄지 않는다.
그 표시는 review-off로 끈다.
이번 기간의 전액 환불은 --revoke(이용 종료·구독 종료·카드 키 삭제)와 --keep-access(이용 유지, 중복 출금 환급 등)
중 하나를 적어야 반영된다.
환불 명령은 회원의 해지 예약을 바꾸지 않는다(--revoke로 구독을 끝낼 때만 예외).
refund-apply의 금액 칸(amounts): increase_krw가 방금 한 환불 금액과 맞는지 보고 반영한다. remaining_krw는 더 환불할 수
있는 금액, recorded_cancel_krw는 전에 적은 누적 취소액이다.
환불 대기는 그 회원의 다음 결제일 전에 끝낸다. 결제 예정 시각에서 48시간이 지나면 구독이 청구 없이 끝난다.

review-off는 토스와 원장이 이미 맞는 주문의 확인 표시만 끈다. 환불이 덜 반영됐으면 거절하니 refund-apply를 먼저 한다.
구독·이용권·해지 예약은 바꾸지 않는다. --why는 환불을 안 하기로 했으면 no-refund, 반영 뒤 남은 표시면 late-signal이다.
표시를 꺼도 같은 회원의 다른 주문에 표시가 남아 있으면 그 회원은 계속 잠겨 있다(other_locks).
끝난 구독은 표시를 꺼도 되살아나지 않는다.

attempt-settle은 저절로 풀리지 않는 미확정 결제 한 건을 토스 조회 결과대로 닫는다. 구독·이용권은 바꾸지 않고 이용권을 주지 않는다.
토스에 결제가 있으면 "승인됐지만 이용권을 못 준 결제"로 적힌다(확인 표시 켜짐). T가 상점관리자에서 전액 환불한 뒤
refund-apply로 닫는다. 이미 전액 취소돼 있으면 바로 refund-apply를 한다. 부분 환불로는 닫히지 않는다.
refund-hold는 다시 걸지 않아도 된다.
갱신 작업이 처리할 주문은 거절한다(renewal_will_handle). 기다리면 갱신이 처리한다.
토스에 거래가 없다는 답으로 닫는 것은 시도한 지 24시간이 지난 것만 된다(too_recent).
닫은 직후 같은 신청이 같은 주문번호를 다시 쓰면 구독이 멈추기 때문이다.
확인 표시가 켜진 주문을 토스가 거래 없음·실패라고 답하면 거절한다(flagged_needs_check). 상점관리자에서 직접 확인한다.

charge_warning은 이 실행으로 그 회원의 잠금이 풀려 다음 갱신 작업에서 10,000원이 청구될 수 있다는 뜻이다.
같은 회원의 다른 구독도 본다. charge_subs의 구독이 청구되면 안 되면 반영 전에 그 구독을 block한다.
other_locks가 true여도 경고가 뜰 수 있다. 남은 잠금이 그 구독 자신의 이번 회차 미확정뿐이면 갱신은 막히지 않는다.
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


def _order_id(raw: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", raw):
        raise argparse.ArgumentTypeError("order")
    return raw


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = _QuietParser(add_help=False, allow_abbrev=False)
    parser.add_argument("command")
    parser.add_argument("--sub", type=_sub_id, default=None)
    parser.add_argument("--order", type=_order_id, default=None)
    access = parser.add_mutually_exclusive_group()
    access.add_argument("--revoke", dest="access", action="store_const", const="revoke", default=None)
    access.add_argument("--keep-access", dest="access", action="store_const", const="keep", default=None)
    parser.add_argument("--why", default=None)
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
    return billing_refund.run(
        args.command, sub=args.sub, apply=args.apply, confirm=args.confirm, order=args.order, access=args.access,
        why=args.why,
    )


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
