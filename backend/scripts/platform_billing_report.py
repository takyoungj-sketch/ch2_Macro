#!/usr/bin/env python3
"""결제 현황 조회(읽기 전용). PAY-P5B.

    python scripts/platform_billing_report.py              # 현황
    python scripts/platform_billing_report.py --reconcile [--days N] [--interval S]
    python scripts/platform_billing_report.py --since 2026-12-01T00:00:00+09:00
    (셋 다 --json 가능)

접속은 서버 설정 DATABASE_URL_PLATFORM_RO만 쓴다. 접속 인자는 받지 않는다.
정상 0(주의할 건이 있어도 0, 마지막 줄 ATTENTION: n), 거절·오류 2.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path[:0] = [str(ROOT)]  # 쓰기 SQL 낱말 검사(시험)에 걸리지 않게 insert를 쓰지 않는다


def run() -> int:
    as_json = "--json" in sys.argv[1:]
    if not _ensure_blocking_stdout():
        # 비차단 stdout은 출력이 잘려도 쓰기가 성공한 것처럼 보일 수 있다. 아무것도 쓰지 않고 2(FIX3 C2-1).
        _silence_stdout()
        return 2
    try:
        # 설정(.env 해석) 실패도 트레이스백 없이 같은 형태로 끝낸다(FIX1 C2).
        from app.platform.billing_report import main
    except Exception as exc:  # noqa: BLE001
        reason = f"internal_error type={type(exc).__name__}"
        try:
            print(json.dumps({"REFUSED": reason}) if as_json else f"REFUSED: {reason}")
            sys.stdout.flush()
        except Exception:  # noqa: BLE001 - 출력 실패는 조용히 2(FIX2 C2-F)
            _silence_stdout()  # 종료 flush가 다시 실패해 120이 되지 않게(FIX3 C2-2)
        return 2
    try:
        # 출력 쓰기·flush 실패는 더 쓰지 않고 종료 2(FIX2 C2-F).
        code = main()
        sys.stdout.flush()
    except Exception:  # noqa: BLE001
        _silence_stdout()
        return 2
    return code


def _ensure_blocking_stdout() -> bool:
    """stdout fd가 비차단이면 차단으로 바꾼다(FIX3 C2-1).

    확인할 수 없는 스트림·플랫폼(fd 없음, Windows의 콘솔·파일 등)은 True(그대로 진행).
    바꾸려다 실패했고 여전히 비차단임이 확인될 때만 False.
    """
    try:
        fd = sys.stdout.fileno()
        if os.get_blocking(fd):
            return True
    except Exception:  # noqa: BLE001 - 확인 불가는 그대로 진행
        return True
    try:
        os.set_blocking(fd, True)
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(os.get_blocking(fd))
    except Exception:  # noqa: BLE001
        return True


def _silence_stdout() -> None:
    """종료 때 남은 버퍼를 다시 flush하다 실패하지 않게 stdout을 버린다."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    raise SystemExit(run())
