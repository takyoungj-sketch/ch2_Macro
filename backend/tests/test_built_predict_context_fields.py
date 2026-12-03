"""예측 응답에 덧붙인 설명변수 범위·설계열·환산단가. 기존 추정 계산은 바꾸지 않는다."""

from __future__ import annotations

import math
from fractions import Fraction

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException

from app.ai.prediction_narrative import screen_round_manwon as ai_screen_round
from app.built.regression import engine as eng
from app.built.regression.extrapolation import should_suppress_y_hat
from app.built.regression.unit_price import PYEONG_M2, build_unit_estimates, screen_round_manwon
from app.built.schemas import RegressionPredictRequest, RegressionVariableSpec


def test_screen_round_matches_the_ai_helper_without_the_engine_importing_it():
    for value in (0.5, -0.5, 0.49, 1000, 0.04, -1.2):
        assert screen_round_manwon(value) == ai_screen_round(value)


def _amounts(**overrides):
    base = {"estimate": 1000.0, "pi_lower": 800.0, "pi_upper": 1200.0, "ci_lower": 900.0, "ci_upper": 1100.0}
    base.update(overrides)
    return base


def _value(result, basis, per, stat):
    return next(item.value for item in result.values if item.basis == basis and item.per == per and item.stat == stat)


def test_unit_price_example_and_sign_flags():
    assert PYEONG_M2 == Fraction(400, 121)
    result = build_unit_estimates(
        hidden=False, amounts=_amounts(), land_area=20.0, gross_area=None,
        nonpositive_estimate=False, negative_lower_bound=False,
    )
    assert result is not None
    parsed = eng.RegressionPredictResponse.model_validate({
        "admin_level": "sigungu", "n": 10, "y_hat": 1, "pi_lower": 1, "pi_upper": 1,
        "ci_lower": 1, "ci_upper": 1, "unit_estimates": result,
    }).unit_estimates
    assert parsed is not None
    assert _value(parsed, "land_area", "m2", "estimate") == 50.0
    assert _value(parsed, "land_area", "pyeong", "estimate") == 165.3
    assert parsed.areas[1].basis == "gross_area" and parsed.areas[1].status == "missing"
    assert all(item.basis == "land_area" for item in parsed.values)


def test_unit_price_keeps_negative_lower_and_zero_display_without_changing_flags():
    negative = build_unit_estimates(
        hidden=False, amounts=_amounts(pi_lower=-10.0), land_area=20.0, gross_area=20.0,
        nonpositive_estimate=False, negative_lower_bound=True,
    )
    assert negative["negative_lower_bound"] is True
    assert negative["nonpositive_estimate"] is False
    pi = next(item["value"] for item in negative["values"] if item["stat"] == "pi_lower" and item["per"] == "m2" and item["basis"] == "land_area")
    assert pi == -0.5
    assert pi < 0

    rounded = build_unit_estimates(
        hidden=False, amounts=_amounts(estimate=0.04), land_area=20.0, gross_area=20.0,
        nonpositive_estimate=False, negative_lower_bound=False,
    )
    estimate = next(item["value"] for item in rounded["values"] if item["stat"] == "estimate" and item["per"] == "m2")
    assert screen_round_manwon(0.04) == 0
    assert estimate == 0.0
    assert rounded["nonpositive_estimate"] is False


def test_unit_price_area_reasons_stay_separate_and_hidden_drops_the_field():
    result = build_unit_estimates(
        hidden=False, amounts=_amounts(), land_area=0.0, gross_area=float("nan"),
        nonpositive_estimate=True, negative_lower_bound=False,
    )
    assert [item["status"] for item in result["areas"]] == ["non_positive", "non_finite"]
    assert result["values"] == []
    assert result["nonpositive_estimate"] is True
    missing = build_unit_estimates(
        hidden=False, amounts=_amounts(), land_area=None, gross_area=-4.0,
        nonpositive_estimate=False, negative_lower_bound=False,
    )
    assert [item["status"] for item in missing["areas"]] == ["missing", "non_positive"]
    assert build_unit_estimates(
        hidden=True, amounts=_amounts(), land_area=20.0, gross_area=20.0,
        nonpositive_estimate=False, negative_lower_bound=False,
    ) is None


def _patch(monkeypatch, frame):
    def _prepare(_conn, req):
        return frame, req, False, "single", 0

    monkeypatch.setattr(eng, "_prepare_regression_scope", _prepare)
    monkeypatch.setattr(eng, "_scope_for_level", lambda wide_df, *a, **k: wide_df)


def _frame(zones: bool = False, assessed: bool = False) -> pd.DataFrame:
    rng = np.random.default_rng(7)
    n = 120
    gross = np.linspace(40.0, 400.0, n)
    age = np.tile(np.arange(1, 21), n // 20)[:n].astype(float)
    zone = (["일반"] * 80 + ["상업"] * 40)[:n] if zones else ["일반"] * n
    price = 1000 + 4 * gross - 8 * age + rng.normal(0, 20, n)
    data = {
        "price": price, "gross_area": gross, "land_area": gross * 0.6, "building_age": age,
        "zone_type": zone, "road_width_label": "8m", "building_use": "근린", "asset_type": "commercial",
        "contract_year": np.tile([2021, 2022, 2023, 2024, 2025], n // 5)[:n],
        "addr1": "서울특별시", "addr2": "강남구", "addr3": "역삼동",
    }
    if assessed:
        data["assessed_land_price"] = gross * 1000
    return pd.DataFrame(data)


def _variables(**flags) -> RegressionVariableSpec:
    base = dict(
        gross_area=True, land_area=True, building_age=True, road_width_dummy=False,
        zone_type_dummy=False, building_use_dummy=False, structure_dummy=False, asset_type_dummy=False,
    )
    base.update(flags)
    return RegressionVariableSpec(**base)


def _request(scale="linear", **kwargs) -> RegressionPredictRequest:
    body = dict(
        admin_level="sigungu", addr1="서울특별시", addr2="강남구", response_scale=scale,
        variables=_variables(), gross_area=200.0, land_area=120.0, building_age=10.0,
    )
    body.update(kwargs)
    return RegressionPredictRequest(**body)


def test_input_ranges_keep_level_zero_and_exclude_amounts(monkeypatch):
    _patch(monkeypatch, _frame())
    out = eng.predict_regression(None, _request())
    names = [item.name for item in out.input_ranges]
    assert names == ["gross_area", "land_area", "building_age"]
    assert all(item.level == 0 and item.inside for item in out.input_ranges)
    assert out.continuous_assessments == []
    assert "price" not in names and "y_hat" not in names
    assert out.unit_estimates is not None
    assert out.verified_model_signature is None


def test_hidden_log_extrapolation_omits_unit_estimates(monkeypatch):
    _patch(monkeypatch, _frame())
    out = eng.predict_regression(None, _request("log", gross_area=20000.0, land_area=120.0))
    assert should_suppress_y_hat(out.extrapolation_level, "log") is True
    assert out.y_hat_suppressed is True
    assert out.unit_estimates is None
    gross = next(item for item in out.input_ranges if item.name == "gross_area")
    age = next(item for item in out.input_ranges if item.name == "building_age")
    assert gross.level >= 4 and gross.inside is False
    assert age.level == 0 and age.inside is True
    assert any(item.level >= 1 for item in out.continuous_assessments)
    shown = eng.predict_regression(None, _request("linear", gross_area=20000.0, land_area=120.0))
    assert shown.y_hat_suppressed is False
    assert shown.unit_estimates is not None


def test_design_map_links_log_columns_selected_dummies_and_reference(monkeypatch):
    _patch(monkeypatch, _frame(zones=True, assessed=True))
    variables = _variables(zone_type_dummy=True, assessed_land_price=True)
    linear = eng.predict_regression(None, _request(variables=variables, assessed_land_price=50000.0, zone_type="상업"))
    design = linear.input_design_map
    assert design is not None and design.intercept == "const"
    logs = {item.input_name: item.log_transformed for item in design.continuous_columns}
    assert logs["assessed_land_price"] is True
    assert logs["gross_area"] is False and logs["land_area"] is False and logs["building_age"] is False
    zone = next(item for item in design.categories if item.kind == "zone_type")
    assert zone.entered is True and zone.column == "zone_상업" and zone.coefficient_row is True

    reference = eng.predict_regression(None, _request(variables=variables, assessed_land_price=50000.0, zone_type="일반"))
    zone = next(item for item in reference.input_design_map.categories if item.kind == "zone_type")
    assert zone.entered is True and zone.reference == "일반" and zone.coefficient_row is False and zone.column is None

    omitted = eng.predict_regression(None, _request(variables=variables, assessed_land_price=50000.0))
    zone = next(item for item in omitted.input_design_map.categories if item.kind == "zone_type")
    assert zone.entered is False and zone.selected_value == "일반" and zone.coefficient_row is False

    loglog = eng.predict_regression(None, _request("loglog", variables=variables, assessed_land_price=50000.0, zone_type="상업"))
    logs = {item.column: item.log_transformed for item in loglog.input_design_map.continuous_columns}
    assert logs["gross_area"] is True and logs["land_area"] is True
    assert logs["building_age"] is False and logs["assessed_land_price"] is True


def test_verified_signature_is_set_only_when_the_check_passes(monkeypatch):
    frame = _frame()
    _patch(monkeypatch, frame)
    variables = _variables()
    fit = eng._fit_ols(frame, variables, "sigungu", response_scale="linear")
    req = _request(variables=variables)
    req.expected_model_signature = fit.analysis.model_signature
    out = eng.predict_regression(None, req)
    assert out.verified_model_signature == fit.analysis.model_signature
    req.expected_model_signature = "other-model"
    with pytest.raises(HTTPException) as exc:
        eng.predict_regression(None, req)
    assert exc.value.status_code == 409


def test_one_decimal_uses_a_single_rounding_after_the_division():
    screen = 1000
    area = 20
    raw = Fraction(screen) * Fraction(400, 121) / area
    assert math.floor(float(raw * 10 + Fraction(1, 2))) / 10 == 165.3
    assert screen / area == 50.0


def _dict_value(result, basis, per, stat):
    return next(item["value"] for item in result["values"] if item["basis"] == basis and item["per"] == per and item["stat"] == stat)


def test_exact_half_tenths_round_toward_positive_on_both_units():
    # 7/1.12 = 6.25 → 6.3. -7/1.12 = -6.25.
    # floor(x*10+0.5)/10 이라 -62.5+0.5=-62, 결과는 -6.2이다.
    # 21/1.12 = 18.75 → 18.8. -21/1.12 = -18.75 → -18.7. 35/1.12 = 31.25 → 31.3.
    square = build_unit_estimates(
        hidden=False,
        amounts={"estimate": 7, "pi_lower": -7, "pi_upper": 21, "ci_lower": -21, "ci_upper": 35},
        land_area=1.12, gross_area=None,
        nonpositive_estimate=False, negative_lower_bound=True,
    )
    assert _dict_value(square, "land_area", "m2", "estimate") == 6.3
    assert _dict_value(square, "land_area", "m2", "pi_lower") == -6.2
    assert _dict_value(square, "land_area", "m2", "pi_upper") == 18.8
    assert _dict_value(square, "land_area", "m2", "ci_lower") == -18.7
    assert _dict_value(square, "land_area", "m2", "ci_upper") == 31.3

    # 121*(400/121)/64 = 6.25 → 6.3. -121 → -6.2. 363 → 18.75 → 18.8. -363 → -18.7. 605 → 31.25 → 31.3.
    pyeong = build_unit_estimates(
        hidden=False,
        amounts={"estimate": 121, "pi_lower": -121, "pi_upper": 363, "ci_lower": -363, "ci_upper": 605},
        land_area=64, gross_area=None,
        nonpositive_estimate=False, negative_lower_bound=True,
    )
    assert _dict_value(pyeong, "land_area", "pyeong", "estimate") == 6.3
    assert _dict_value(pyeong, "land_area", "pyeong", "pi_lower") == -6.2
    assert _dict_value(pyeong, "land_area", "pyeong", "pi_upper") == 18.8
    assert _dict_value(pyeong, "land_area", "pyeong", "ci_lower") == -18.7
    assert _dict_value(pyeong, "land_area", "pyeong", "ci_upper") == 31.3


def test_unrepresentable_area_does_not_drop_the_other_area_or_raise():
    huge = 87654321.49
    result = build_unit_estimates(
        hidden=False, amounts=_amounts(estimate=huge, pi_lower=huge, pi_upper=huge, ci_lower=huge, ci_upper=huge),
        land_area=1e-300, gross_area=1e-309,
        nonpositive_estimate=False, negative_lower_bound=False,
    )
    assert [item["status"] for item in result["areas"]] == ["non_representable", "non_representable"]
    assert result["values"] == []
    kept = build_unit_estimates(
        hidden=False, amounts=_amounts(estimate=huge, pi_lower=huge, pi_upper=huge, ci_lower=huge, ci_upper=huge),
        land_area=1e-300, gross_area=20,
        nonpositive_estimate=False, negative_lower_bound=False,
    )
    assert kept["areas"][0]["status"] == "non_representable"
    assert kept["areas"][1]["status"] == "ok"
    assert _dict_value(kept, "gross_area", "m2", "estimate") == 4382716.1
    assert all(item["basis"] == "gross_area" for item in kept["values"])


def test_tiny_gross_area_keeps_the_prediction_response(monkeypatch):
    _patch(monkeypatch, _frame())
    out = eng.predict_regression(None, _request("linear", gross_area=1e-309, land_area=120.0))
    assert math.isfinite(out.y_hat)
    assert out.unit_estimates is not None
    gross = next(item for item in out.unit_estimates.areas if item.basis == "gross_area")
    land = next(item for item in out.unit_estimates.areas if item.basis == "land_area")
    assert gross.status == "non_representable"
    assert land.status == "ok"
    assert all(item.basis != "gross_area" for item in out.unit_estimates.values)
    assert any(item.basis == "land_area" for item in out.unit_estimates.values)
