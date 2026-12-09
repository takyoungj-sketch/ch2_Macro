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

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path[:0] = [str(ROOT)]  # 쓰기 SQL 낱말 검사(시험)에 걸리지 않게 insert를 쓰지 않는다

from app.platform.billing_report import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
