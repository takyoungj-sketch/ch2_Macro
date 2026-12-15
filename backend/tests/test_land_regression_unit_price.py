"""LREG-002 토지 회귀 단가: 총액 ÷ 면적 재계산과 0 이하 거래 제외."""
import math

import numpy as np
import pytest

from app import land_regression as engine
from app.schemas import (
    LandRegressionPredictRequest,
    LandRegressionRequest,
    LandRegressionVariables,
)


def rows(n=60):
    """실제 원장처럼 저장 단가는 총액 ÷ 면적을 0.1 단위로 반올림한 값이다."""
    rng = np.random.default_rng(11)
    out = []
    for i in range(n):
        area = float(round(rng.uniform(200, 3000), 1))
        zone = "보관" if i % 3 == 0 else "농림"
        total = float(round(math.exp(2 - 0.2 * math.log(area) + (0.4 if zone == "보관" else 0) + rng.normal(0, 0.2)) * area))
        out.append(dict(id=i, area_sqm=area, total_price_10k=total, unit_price_per_sqm=round(total / area, 1),
            contract_year=2021 + i % 5, zone_type=zone))
    return out


def request(**over):
    fields = dict(zone_type="농림·보전", land_category="전", row_axis="zone_group", min_n=10,
        variables=LandRegressionVariables(area_sqm=True, log_area=True, road_condition=False, deal_type=False,
            year_trend=True, zone_type_fe=True))
    fields.update(over)
    return LandRegressionRequest(**fields)


def cheap():
    """59㎡·2만원: 실제 단가 0.034, 저장 단가 0.0."""
    return dict(id=900, area_sqm=59.0, total_price_10k=2.0, unit_price_per_sqm=0.0, contract_year=2023, zone_type="농림")


def nonpositive(warnings):
    return [w for w in warnings if "단가 0 이하" in w]


def test_stored_zero_with_positive_total_keeps_log_model():
    result = engine.run_land_regression(rows() + [cheap()], request())
    assert result.model_type == "log"
    assert result.n == 61
    assert not nonpositive(result.warnings)
    assert not [w for w in result.warnings if "선형 모델로 전환" in w]


@pytest.mark.parametrize("model_type", ["log", "linear"])
def test_only_truly_nonpositive_rows_are_dropped(model_type):
    zero = {**cheap(), "total_price_10k": 0.0}
    req = request(model_type=model_type)
    result = engine.run_land_regression(rows() + [zero], req)
    clean = engine.run_land_regression(rows(), req)
    assert result.model_type == model_type
    assert result.n == 60
    assert nonpositive(result.warnings) == ["단가 0 이하 거래 1건 제외"]
    assert not nonpositive(clean.warnings)
    assert result.coefficients == clean.coefficients


def test_price_is_recomputed_without_rounding():
    data = rows()
    df, warnings = engine._prepare_df(data, request())
    expected = [r["total_price_10k"] / r["area_sqm"] for r in data]
    assert df["unit_price_per_sqm"].tolist() == expected
    assert df["unit_price_per_sqm"].tolist() != [r["unit_price_per_sqm"] for r in data]
    assert warnings == []
    # 조회 행은 바꾸지 않는다.
    assert data == rows()


def test_rows_without_total_or_area_keep_the_stored_price():
    data = rows(4)
    data[0]["total_price_10k"] = None
    data[1]["area_sqm"] = 0.0
    df, _ = engine._prepare_df(data, request())
    prices = dict(zip(df["id"], df["unit_price_per_sqm"]))
    assert prices[0] == data[0]["unit_price_per_sqm"]
    assert prices[1] == data[1]["unit_price_per_sqm"]
    assert prices[2] == data[2]["total_price_10k"] / data[2]["area_sqm"]
    for row in data:
        del row["total_price_10k"]
    df, _ = engine._prepare_df(data, request())
    assert df["unit_price_per_sqm"].tolist() == [r["unit_price_per_sqm"] for r in data]


def test_recompute_and_exclusion_come_before_iqr():
    zeros = [{**cheap(), "id": 900 + i, "total_price_10k": 0.0} for i in range(30)]
    req = request(exclude_outliers_iqr=True, outlier_iqr_multiplier=1.5)
    df, warnings = engine._prepare_df(rows() + zeros, req)
    clean, clean_warnings = engine._prepare_df(rows(), req)
    assert df["id"].tolist() == clean["id"].tolist()
    assert warnings == ["단가 0 이하 거래 30건 제외", *clean_warnings]
    empty, warnings = engine._prepare_df(zeros, req)
    assert empty.empty and warnings == ["단가 0 이하 거래 30건 제외"]


def test_fit_suggestion_and_prediction_share_the_recomputed_price():
    data, req = rows() + [cheap(), {**cheap(), "id": 901, "total_price_10k": 0.0}], request()
    fit = engine.run_land_regression(data, req)
    predicted = engine.predict_land_regression(data, LandRegressionPredictRequest(
        **req.model_dump(), area_sqm=800, contract_year=2025, predict_zone_type="보관",
        expected_model_signature=fit.analysis.model_signature))
    suggestion = engine.suggest_land_regression(data, req)
    assert fit.n == predicted.n == suggestion.selection_n == 61
    assert fit.model_type == predicted.model_type == "log"
    assert predicted.pi_lower > 0
    assert nonpositive(predicted.warnings) == nonpositive(suggestion.warnings) == nonpositive(fit.warnings)
    full = next(c for c in suggestion.candidates_by_aic if set(c.blocks) == {"area_sqm", "year_trend"})
    assert full.model_type == "log"
    assert full.adj_r_squared == pytest.approx(fit.adj_r_squared)
    # 저장 단가만 달라져도 총액·면적이 같으면 같은 식이다.
    changed = [{**row, "unit_price_per_sqm": 99.9} for row in data]
    assert engine.run_land_regression(changed, req).coefficients == fit.coefficients
