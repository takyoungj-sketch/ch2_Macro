"""LREG-001 칸 안 용도지역·지목 구분: 더미·기준·소수 범주·예측·추천·직렬화 계약."""
import math

import numpy as np
import pytest
from fastapi import HTTPException

from app import land_regression as engine
from app.schemas import (
    LandRegressionPredictRequest,
    LandRegressionRequest,
    LandRegressionVariables,
)

ZONE_EFFECT = {"농림": 0.0, "보관": 0.5, "보녹": 1.0}


def rows(zones, jimoks=None):
    rng = np.random.default_rng(7)
    out = []
    for i, zone in enumerate(zones):
        area = float(rng.uniform(100, 3000))
        log_price = 3 - 0.2 * math.log(area) + ZONE_EFFECT.get(zone, 0.0) + float(rng.normal(0, 0.05))
        row = dict(id=i, unit_price_per_sqm=math.exp(log_price), area_sqm=area,
            contract_year=2021 + i % 5, road_condition="8미만" if i % 2 else "맹지",
            deal_type="중개거래", beopjungri_name="가동" if i % 3 else "나동",
            land_category=jimoks[i] if jimoks else "전")
        if zone is not None:
            row["zone_type"] = zone
        out.append(row)
    return out


def request(*, zone=None, jimok=None, missing="keep_unknown", **over):
    flags = dict(area_sqm=True, log_area=True, road_condition=False, deal_type=False, year_trend=False)
    flags.update(over)
    return LandRegressionRequest(zone_type="농림·보전", land_category="농경지", min_n=10,
        row_axis="zone_group", matrix_mode="group", categorical_missing=missing,
        variables=LandRegressionVariables(**flags, zone_type_fe=zone, land_category_fe=jimok))


def coefs(result):
    return {c.name: c for c in result.coefficients}


def state(result, name):
    return next((v for v in result.analysis.variables if v.name == name), None)


MIXED = ["농림"] * 40 + ["보관"] * 20 + ["보녹"] * 10 + ["자보"] * 3


def test_flags_off_leave_no_trace_in_any_payload():
    data = rows(MIXED)
    off, false = request(), request(zone=False, jimok=False)
    assert off.model_dump_json() == false.model_dump_json()
    assert "zone_type_fe" not in off.model_dump_json() and "land_category_fe" not in off.model_dump_json()
    fit = engine.run_land_regression(data, off).model_dump()
    suggestion = engine.suggest_land_regression(data, off).model_dump()
    predict = LandRegressionPredictRequest(**off.model_dump(), area_sqm=500).model_dump()
    flags = {"zone_type_fe", "land_category_fe"}
    assert "category_counts" not in fit
    assert not flags & set(fit["analysis"]["conditions"]["variables"])
    assert not {"zone_types", "zone_type_reference", "land_categories", "land_category_reference"} & set(
        fit["predict_options"])
    assert suggestion["candidates_by_aic"]
    assert all(not flags & set(c["variables"]) for c in suggestion["candidates_by_aic"])
    assert not {"predict_zone_type", "predict_land_category"} & set(predict)


def test_zone_dummies_use_largest_reference_and_fold_small_categories():
    result = engine.run_land_regression(rows(MIXED), request(zone=True))
    found = coefs(result)
    assert {n for n in found if n.startswith("zone_")} == {"zone_보관", "zone_보녹"}
    assert found["zone_보관"].label == "용도지역:보관"
    assert found["zone_보관"].coef == pytest.approx(0.5, abs=0.06)
    assert found["zone_보녹"].coef == pytest.approx(1.0, abs=0.06)
    assert result.reference_categories["용도지역"] == "농림"
    small = [w for w in result.warnings if "5건 미만" in w]
    assert len(small) == 1 and "자보 3건" in small[0]
    assert result.category_counts == {"용도지역": {"농림": 40, "보관": 20, "보녹": 10, "자보": 3}}
    assert result.predict_options.zone_types == ["농림", "보관", "보녹"]
    assert result.predict_options.zone_type_reference == "농림"
    assert result.n == 73
    included = state(result, "zone_type_fe")
    assert included.state == "included" and included.columns == ["zone_보관", "zone_보녹"]


def test_five_rows_is_enough_for_a_dummy():
    found = coefs(engine.run_land_regression(rows(["농림"] * 40 + ["보관"] * 5 + ["보녹"] * 4), request(zone=True)))
    assert "zone_보관" in found and "zone_보녹" not in found


@pytest.mark.parametrize("zones", [["농림"] * 60, [None] * 60])
def test_single_value_or_missing_column_keeps_the_same_fit(zones):
    data = rows(zones)
    off = engine.run_land_regression(data, request())
    on = engine.run_land_regression(data, request(zone=True))
    assert on.coefficients == off.coefficients
    assert on.warnings == off.warnings
    assert on.reference_categories == off.reference_categories
    assert on.predict_options == off.predict_options
    assert on.analysis.model_signature == off.analysis.model_signature
    assert state(on, "zone_type_fe").state == "not_in_model"


def test_jimok_dummies():
    jimoks = ["답"] * 35 + ["전"] * 25 + ["과"] * 10
    result = engine.run_land_regression(rows(["농림"] * 70, jimoks), request(jimok=True))
    assert {n for n in coefs(result) if n.startswith("jimok_")} == {"jimok_전", "jimok_과"}
    assert coefs(result)["jimok_전"].label == "지목:전"
    assert result.reference_categories["지목"] == "답"
    assert result.category_counts == {"지목": {"답": 35, "전": 25, "과": 10}}
    assert state(result, "land_category_fe").state == "included"
    assert result.predict_options.land_categories == ["답", "과", "전"]


def test_blank_zone_is_unknown_never_reference_and_drop_removes_it():
    data = rows(["미지정"] * 40 + ["농림"] * 20 + ["보관"] * 10)
    keep = engine.run_land_regression(data, request(zone=True))
    assert keep.reference_categories["용도지역"] == "농림"
    assert "zone_미상" in coefs(keep)
    drop_req = request(zone=True, missing="drop")
    drop = engine.run_land_regression(data, drop_req)
    assert drop.n == 30 and drop.n_excluded_missing == 40
    assert drop.category_counts == {"용도지역": {"농림": 20, "보관": 10}}
    assert engine.run_land_regression(data, request(missing="drop")).n == 70
    predicted = engine.predict_land_regression(data, LandRegressionPredictRequest(
        **drop_req.model_dump(), area_sqm=500, expected_model_signature=drop.analysis.model_signature))
    assert predicted.n == 30


def test_drop_also_removes_blank_jimok():
    data = rows(["농림"] * 60, ["답"] * 30 + ["전"] * 20 + [None] * 10)
    assert engine.run_land_regression(data, request(jimok=True, missing="drop")).n == 50


def test_prediction_follows_selected_category_and_signature():
    data, req = rows(MIXED), request(zone=True)
    fit = engine.run_land_regression(data, req)

    def predict(zone=None):
        return engine.predict_land_regression(data, LandRegressionPredictRequest(
            **req.model_dump(), area_sqm=500, predict_zone_type=zone,
            expected_model_signature=fit.analysis.model_signature)).y_hat

    assert predict() == predict("농림")
    assert predict("보관") / predict() == pytest.approx(math.exp(coefs(fit)["zone_보관"].coef))
    for unknown in ("자보", "계관"):  # 5건 미만이라 뺀 범주, 칸에 없는 범주
        with pytest.raises(HTTPException) as exc:
            predict(unknown)
        assert exc.value.status_code == 400


def test_prediction_input_does_not_replace_the_cell():
    req = LandRegressionPredictRequest(**request(zone=True).model_dump(), predict_zone_type="보관",
        predict_land_category="답")
    assert (req.zone_type, req.land_category) == ("농림·보전", "농경지")


def test_suggestion_keeps_the_choice_in_every_candidate():
    data = rows(MIXED)
    over = dict(road_condition=True, year_trend=True)
    on = engine.suggest_land_regression(data, request(zone=True, **over))
    off = engine.suggest_land_regression(data, request(**over))
    candidates = on.candidates_by_aic + on.candidates_by_mape
    assert candidates and all(c.variables.zone_type_fe is True for c in candidates)
    assert all(not {"zone_type_fe", "land_category_fe"} & set(c.blocks) for c in candidates)
    assert len([w for w in on.warnings if "모든 후보" in w]) == 1
    assert not [w for w in off.warnings if "모든 후보" in w]
    # 더미가 실제로 들어가 같은 조합의 적합이 좋아진다.
    by_blocks = {tuple(c.blocks): c.aic for c in off.candidates_by_aic}
    shared = [c for c in on.candidates_by_aic if tuple(c.blocks) in by_blocks]
    assert shared and all(c.aic < by_blocks[tuple(c.blocks)] for c in shared)


def test_zone_and_region_that_cannot_be_separated_are_flagged():
    data = rows(["농림"] * 40 + ["보관"] * 30)
    for row in data:
        row["beopjungri_name"] = "가동" if row["zone_type"] == "농림" else "나동"
    result = engine.run_land_regression(data, request(zone=True, beopjungri_fe=True))
    assert result.analysis.design_rank < result.analysis.coefficient_n
    assert result.analysis.provision["identification_limited"]
