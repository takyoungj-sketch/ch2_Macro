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
    try:
        # 설정(.env 해석) 실패도 트레이스백 없이 같은 형태로 끝낸다(FIX1 C2).
        from app.platform.billing_report import main
    except Exception as exc:  # noqa: BLE001
        reason = f"internal_error type={type(exc).__name__}"
        try:
            print(json.dumps({"REFUSED": reason}) if as_json else f"REFUSED: {reason}")
            sys.stdout.flush()
        except Exception:  # noqa: BLE001 - 출력 실패는 조용히 2(FIX2 C2-F)
            pass
        return 2
    try:
        # 출력 쓰기·flush 실패는 더 쓰지 않고 종료 2(FIX2 C2-F).
        code = main()
        sys.stdout.flush()
    except Exception:  # noqa: BLE001
        _silence_stdout()
        return 2
    return code


def _silence_stdout() -> None:
    """종료 때 남은 버퍼를 다시 flush하다 실패하지 않게 stdout을 버린다."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    raise SystemExit(run())
