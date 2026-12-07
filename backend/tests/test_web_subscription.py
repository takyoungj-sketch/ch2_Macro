"""웹 구독 빌링 헬퍼."""

from datetime import datetime, timedelta, timezone

import pytest

from app.platform.billing_period import KST, anchor, next_period_end
from app.platform.web_subscription import period_end_monthly, WEB_MONTH_PLAN_IDS


def test_web_month_plan_ids():
    assert "macro_monthly" in WEB_MONTH_PLAN_IDS
    assert "bundle_monthly" in WEB_MONTH_PLAN_IDS
    assert "macro_yearly" not in WEB_MONTH_PLAN_IDS


def test_period_end_monthly():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = period_end_monthly(start)
    assert (end - start).days == 31


def _ends(created_at: datetime, count: int) -> list[datetime]:
    """_grant와 같은 계산: 고정 기준일에서 직전 만료일의 다음 달을 구한다."""
    start = anchor({"created_at": created_at}, created_at)
    ends, old_end = [], start
    for _ in range(count):
        old_end = next_period_end(start, old_end)
        ends.append(old_end)
    return ends


@pytest.mark.parametrize(
    ("year", "february"),
    [(2027, 28), (2028, 29)],
)
def test_month_end_anchor_does_not_settle_on_a_short_month(year, february):
    ends = _ends(datetime(year, 1, 31, 10, 0, tzinfo=KST), 4)
    assert [(end.month, end.day) for end in ends] == [(2, february), (3, 31), (4, 30), (5, 31)]
    assert {(end.hour, end.minute) for end in ends} == {(10, 0)}


@pytest.mark.parametrize(
    ("created_utc", "expected"),
    [
        # 2027-01-30 15:00 UTC = 01-31 00:00 KST
        (datetime(2027, 1, 30, 15, 0, tzinfo=timezone.utc), [(2, 28, 0), (3, 31, 0)]),
        # 1초 전은 KST로 아직 01-30
        (datetime(2027, 1, 30, 15, 0, tzinfo=timezone.utc) - timedelta(seconds=1), [(2, 28, 23), (3, 30, 23)]),
    ],
)
def test_anchor_day_follows_the_kst_calendar_around_midnight(created_utc, expected):
    ends = _ends(created_utc, 2)
    assert [(end.month, end.day, end.hour) for end in ends] == expected
    assert all(end.utcoffset() == timedelta(hours=9) for end in ends)
