"""화면 금액의 면적 환산.

회귀 적합·계수·구간 계산은 하지 않는다. 제품 엔진이 AI 모듈을 부르지 않도록
화면 만원 정수 반올림을 여기 둔다. 식은 Math.round 와 같다. 0.5는 양수 방향으로 올린다.
"""

from __future__ import annotations

import math
from typing import Any

PYEONG_M2 = 400 / 121

_STATS = ("estimate", "pi_lower", "pi_upper", "ci_lower", "ci_upper")
_UNITS = {"m2": "만원/㎡", "pyeong": "만원/평"}


def screen_round_manwon(value: Any) -> int | None:
    """화면 Math.round 와 같은 만원 정수. 유한한 수가 아니면 None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return int(math.floor(float(value) + 0.5))


def round_unit_price(value: float) -> float:
    """화면 금액을 면적으로 나눈 뒤 한 번만 소수 1자리로 올린다."""
    return math.floor(float(value) * 10.0 + 0.5) / 10.0


def _area_status(value: Any) -> tuple[str, float | None]:
    if value is None:
        return "missing", None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "non_finite", None
    number = float(value)
    if not math.isfinite(number):
        return "non_finite", None
    if number <= 0:
        return "non_positive", number
    return "ok", number


def build_unit_estimates(
    *,
    hidden: bool,
    amounts: dict[str, Any],
    land_area: Any,
    gross_area: Any,
    nonpositive_estimate: bool,
    negative_lower_bound: bool,
) -> dict | None:
    """숨김이면 필드 전체가 없다. 면적 사유는 missing·non_positive·non_finite 를 나누어 둔다."""
    if hidden:
        return None
    screen = {stat: screen_round_manwon(amounts.get(stat)) for stat in _STATS}
    areas: list[dict] = []
    values: list[dict] = []
    for basis, raw_area in (("land_area", land_area), ("gross_area", gross_area)):
        status, area_m2 = _area_status(raw_area)
        areas.append({"basis": basis, "status": status, "area_m2": area_m2})
        if status != "ok" or area_m2 is None:
            continue
        for stat in _STATS:
            amount = screen[stat]
            if amount is None:
                continue
            for per, unit in _UNITS.items():
                raw = amount / area_m2 if per == "m2" else amount * PYEONG_M2 / area_m2
                values.append({
                    "basis": basis,
                    "per": per,
                    "stat": stat,
                    "value": round_unit_price(raw),
                    "unit": unit,
                    "area_m2": area_m2,
                })
    return {
        "nonpositive_estimate": bool(nonpositive_estimate),
        "negative_lower_bound": bool(negative_lower_bound),
        "areas": areas,
        "values": values,
    }
