"""화면 금액의 면적 환산.

회귀 적합·계수·구간 계산은 하지 않는다. 나눗셈은 Fraction으로 하고
소수 1자리 반올림은 마지막에 한 번만 한다. 0.5는 양수 방향(floor(x+0.5))이다.
표현할 수 없는 결과는 그 면적만 non_representable로 두고 예측 응답은 유지한다.
"""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

PYEONG_M2 = Fraction(400, 121)

_STATS = ("estimate", "pi_lower", "pi_upper", "ci_lower", "ci_upper")
_UNITS = {"m2": "만원/㎡", "pyeong": "만원/평"}


def screen_round_manwon(value: Any) -> int | None:
    """화면 Math.round 와 같은 만원 정수. 유한한 수가 아니면 None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return int(math.floor(float(value) + 0.5))


def _round_tenth(value: Fraction) -> Fraction:
    """floor(value*10 + 1/2) / 10. 음수도 화면 만원 정수와 같은 방향이다."""
    shifted = value * 10 + Fraction(1, 2)
    return Fraction(shifted.numerator // shifted.denominator, 10)


def _as_float(value: Fraction) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise OverflowError
    return number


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


def _area_fraction(area: float) -> Fraction:
    return Fraction(Decimal(str(area)))


def _unit_values(screen: dict[str, int | None], area: float) -> list[dict]:
    area_frac = _area_fraction(area)
    if area_frac <= 0:
        raise OverflowError
    rows: list[dict] = []
    for stat in _STATS:
        amount = screen[stat]
        if amount is None:
            continue
        for per, unit in _UNITS.items():
            raw = Fraction(amount, 1) / area_frac
            if per == "pyeong":
                raw *= PYEONG_M2
            rows.append({
                "per": per,
                "stat": stat,
                "value": _as_float(_round_tenth(raw)),
                "unit": unit,
                "area_m2": area,
            })
    return rows


def build_unit_estimates(
    *,
    hidden: bool,
    amounts: dict[str, Any],
    land_area: Any,
    gross_area: Any,
    nonpositive_estimate: bool,
    negative_lower_bound: bool,
) -> dict | None:
    """숨김이면 필드 전체가 없다. 한 면적의 계산 실패는 그 면적만 비운다."""
    if hidden:
        return None
    try:
        screen = {stat: screen_round_manwon(amounts.get(stat)) for stat in _STATS}
    except (ArithmeticError, ValueError, OverflowError, InvalidOperation):
        screen = {stat: None for stat in _STATS}
    areas: list[dict] = []
    values: list[dict] = []
    for basis, raw_area in (("land_area", land_area), ("gross_area", gross_area)):
        try:
            status, area_m2 = _area_status(raw_area)
        except (ArithmeticError, ValueError, OverflowError, InvalidOperation):
            areas.append({"basis": basis, "status": "non_representable", "area_m2": None})
            continue
        areas.append({"basis": basis, "status": status, "area_m2": area_m2})
        if status != "ok" or area_m2 is None:
            continue
        try:
            rows = _unit_values(screen, area_m2)
        except Exception:
            areas[-1]["status"] = "non_representable"
            continue
        for row in rows:
            row["basis"] = basis
            values.append(row)
    return {
        "nonpositive_estimate": bool(nonpositive_estimate),
        "negative_lower_bound": bool(negative_lower_bound),
        "areas": areas,
        "values": values,
    }
