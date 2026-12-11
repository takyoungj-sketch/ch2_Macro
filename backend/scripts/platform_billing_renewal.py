#!/usr/bin/env python3
"""ch2_platform 웹 구독 자동 갱신. 주기는 운영 crontab을 따르며 이 스크립트는 설치하지 않는다.

구독 하나의 오류는 다른 구독을 막지 않는다. 오류가 1건 이상이면 ERRORS: n 을 찍고 1로 끝난다.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings
from app.platform.db import get_platform_session_factory
from app.platform.web_subscription import billing_gate, renew_due_subscriptions


def main() -> int:
    if settings.ch2_billing_paused:
        print("PAUSED")
        return 0
    gate = billing_gate()
    if gate != "open":
        print(f"BLOCKED: {gate}")
        return 1
    factory = get_platform_session_factory()
    if factory is None:
        print("DATABASE_URL_PLATFORM not configured", file=sys.stderr)
        return 1
    db = factory()
    errors = 0
    try:
        try:
            n = renew_due_subscriptions(db)
        except Exception as exc:  # noqa: BLE001 - 구독별 오류는 이미 로그에 남았다
            n = int(getattr(exc, "renewal_granted", 0))
            errors = int(getattr(exc, "renewal_errors", 1))
            print(f"ERROR type={type(exc).__name__}", file=sys.stderr)
        print(f"OK: renewed {n}")
        if errors:
            print(f"ERRORS: {errors}")
    finally:
        db.close()
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
