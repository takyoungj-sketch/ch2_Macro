"""비주거 기간·검증 오차·추정 시점 및 공유 계산 계약 회귀 테스트."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from app.collective.regression import engine as shared
from app.collective.regression.presentation import interpret_coefficient
from app.collective_commercial import router
from app.collective_commercial.regression import engine
from app.collective_commercial.schemas import (
    CommercialRegressionRequest, CommercialRegressionSpec,
    CommercialRegressionPredictRequest, CommercialRegressionPredictInputs,
    CommercialRegressionResponse,
)


def sample():
    rng = np.random.default_rng(10)
    n = 80
    area = rng.uniform(50, 120, n)
    age = rng.integers(1, 30, n)
    month = np.where(np.arange(n) % 2 == 0, 3, 9)
    price = 10000 + 400 * area - 100 * age + (month == 9) * 4000 + rng.normal(0, 100, n)
    return pd.DataFrame(dict(
        transaction_id=np.arange(n), price=price, unit_price=price/area,
        gross_area=area, building_age=age, building_year=2024-age,
        contract_year=2024, contract_month=month, floor=1,
        zone_type="상업", building_use="판매", road_width_label="25m미만",
        road_code=10, asset_type="collective_shop", building_key="b", addr4="개포동",
    ))


def request():
    return CommercialRegressionRequest(variables=CommercialRegressionSpec(
        floor=False, zone_type=False, building_use=False, road_width=False,
        contract_period=True,
    ))


def test_unknown_category_does_not_silently_use_reference():
    df, req = sample(), request()
    df["zone_type"] = np.where(df.index % 2, "상업", "주거")
    req.variables.zone_type = True
    _, X, meta, _ = engine._run_regression_core(df, req, is_shop=True)
    with pytest.raises(ValueError, match="용도지역"):
        engine._inputs_to_x_row(X, meta, req, CommercialRegressionPredictInputs(
            gross_area=85, building_age=10, zone_type="다른모형의범주"))


def test_cv_cleans_missing_rows_before_folds():
    df = sample()
    y = df.price.to_numpy()
    x = np.column_stack([np.ones(len(df)), df.gross_area, df.building_age])
    x[[2, 7, 16, 35], 1] = np.nan
    good = np.isfinite(x).all(axis=1)
    assert shared._cv_price_metrics(y, x, "linear") == shared._cv_price_metrics(y[good], x[good], "linear")


def test_cv_never_reports_partial_fold_success(monkeypatch):
    original = shared.sm.OLS
    calls = 0
    def fail_one_fold(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("one fold failed")
        return original(*args, **kwargs)
    monkeypatch.setattr(shared.sm, "OLS", fail_one_fold)
    df = sample()
    assert shared._cv_price_metrics(df.price, np.column_stack([np.ones(len(df)), df.gross_area]), "linear") == (None, None)


@pytest.mark.parametrize("model_type", ["linear", "log"])
@pytest.mark.parametrize("is_shop", [True, False])
def test_response_separates_metrics_and_is_order_invariant(model_type, is_shop):
    df = sample()
    df.loc[[2, 7, 16], "gross_area"] = np.nan
    req = request().model_copy(update={"model_type": model_type})
    first = engine.run_commercial_regression(df, "road", "도로", req, is_shop=is_shop)
    other = engine.run_commercial_regression(df.sample(frac=1, random_state=29), "road", "도로", req, is_shop=is_shop)
    assert first.n == 77
    assert first.in_sample_mape is not None and first.cv_mape is not None
    assert first.metric_basis == "cv" and first.mape == first.cv_mape
    assert first.model_dump() == other.model_dump()


def test_cohort_regression_keeps_same_metrics_after_shuffling():
    df = sample()
    df["cluster_key"] = np.where(df.index < 40, "road-a", "road-b")
    kwargs = dict(cluster_keys=["road-a", "road-b"], display_label="두 도로", req=request(), is_shop=True)
    first = engine.run_cohort_commercial_regression(df, **kwargs)
    other = engine.run_cohort_commercial_regression(df.sample(frac=1, random_state=29), **kwargs)
    assert first.n == 80 and first.cv_mape is not None
    assert first.model_dump() == other.model_dump()


def test_prediction_uses_selected_half_year_and_reports_it():
    df, req = sample(), request()
    _, _, meta, fit = engine._run_regression_core(df, req, is_shop=True)
    periods = fit.predict_options.contract_periods
    assert periods == ["2024H1", "2024H2"]
    predictions = [engine.predict_commercial_regression(df, req,
        CommercialRegressionPredictInputs(gross_area=85, building_age=10, contract_period=p), is_shop=True)
        for p in periods]
    coefficient = next(c.coef for c in fit.coefficients if c.name == "time_2024H2")
    assert predictions[1]["y_hat"] - predictions[0]["y_hat"] == pytest.approx(coefficient, abs=0.11)
    assert [x["applied_contract_period"] for x in predictions] == periods
    assert meta.time_reference == "2024H1"


def test_prediction_interval_level_changes_only_ranges_and_is_returned():
    df, req = sample(), request()
    inputs = CommercialRegressionPredictInputs(gross_area=85, building_age=10)
    outputs = [
        engine.predict_commercial_regression(
            df,
            CommercialRegressionPredictRequest(**req.model_dump(), interval_level=level),
            inputs,
            is_shop=True,
        )
        for level in (0.70, 0.80, 0.95)
    ]
    assert [out["interval_level"] for out in outputs] == [0.70, 0.80, 0.95]
    assert [out["y_hat"] for out in outputs] == pytest.approx([outputs[0]["y_hat"]] * 3)
    ci_widths = [out["ci_upper"] - out["ci_lower"] for out in outputs]
    pi_widths = [out["pi_upper"] - out["pi_lower"] for out in outputs]
    assert ci_widths[0] < ci_widths[1] < ci_widths[2]
    assert pi_widths[0] < pi_widths[1] < pi_widths[2]
    assert "interval_level" not in CommercialRegressionRequest.model_fields
    for bad in (0.50, 0.90, 1.0):
        with pytest.raises(ValidationError):
            CommercialRegressionPredictRequest(**req.model_dump(), interval_level=bad)


def test_omitted_prediction_interval_matches_explicit_95_without_changing_fit():
    df, req = sample(), request()
    inputs = CommercialRegressionPredictInputs(gross_area=85, building_age=10)
    _, _, _, before = engine._run_regression_core(df, req, is_shop=True)
    omitted = engine.predict_commercial_regression(
        df,
        CommercialRegressionPredictRequest(**req.model_dump()),
        inputs,
        is_shop=True,
    )
    explicit = engine.predict_commercial_regression(
        df,
        CommercialRegressionPredictRequest(**req.model_dump(), interval_level=0.95),
        inputs,
        is_shop=True,
    )
    for key in ("y_hat", "ci_lower", "ci_upper", "pi_lower", "pi_upper", "interval_level"):
        assert omitted[key] == pytest.approx(explicit[key])
    _, _, _, after = engine._run_regression_core(df, req, is_shop=True)
    assert before.analysis.model_signature == after.analysis.model_signature
    assert before.r_squared == pytest.approx(after.r_squared)
    assert before.coefficients == after.coefficients


def test_prediction_requires_same_model_after_data_refresh():
    from fastapi import HTTPException
    df, req = sample(), request()
    _, _, _, fit = engine._run_regression_core(df, req, is_shop=True)
    pred_req = CommercialRegressionPredictRequest(**req.model_dump(), expected_model_signature=fit.analysis.model_signature)
    inputs = CommercialRegressionPredictInputs(gross_area=85, building_age=10)
    engine.predict_commercial_regression(df, pred_req, inputs, is_shop=True)
    df.loc[0, "price"] += 1000
    with pytest.raises(HTTPException) as exc:
        engine.predict_commercial_regression(df, pred_req, inputs, is_shop=True)
    assert exc.value.status_code == 409


@pytest.mark.parametrize("inputs", [
    dict(building_age=10), dict(gross_area=0, building_age=10),
    dict(gross_area=85, building_age=10, contract_period="2099H1"),
])
def test_missing_or_unmodeled_prediction_input_is_rejected(inputs):
    with pytest.raises(ValueError):
        engine.predict_commercial_regression(sample(), request(), CommercialRegressionPredictInputs(**inputs), is_shop=True)


@pytest.mark.parametrize("endpoint", ["run", "predict"])
def test_single_road_routes_forward_date_bounds_and_order(endpoint, monkeypatch):
    seen = {}
    def where(**kwargs):
        seen.update(kwargs)
        return "TRUE", {}
    monkeypatch.setattr(router, "_tx_where", where)
    monkeypatch.setattr(router, "evaluate_analysis_gates", lambda *args: SimpleNamespace(regression_eligible=True))
    monkeypatch.setattr(router, "_cluster_display_label", lambda *args: "도로")
    monkeypatch.setattr(router, "run_commercial_regression", lambda *args, **kwargs: CommercialRegressionResponse(cluster_key="r", display_label="도로", n=80))
    monkeypatch.setattr(router, "predict_commercial_regression", lambda *args, **kwargs: dict(
        n=80, y_hat=1, pi_lower=0, pi_upper=2, ci_lower=0.5, ci_upper=1.5))
    db = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = sample().to_dict("records")
    cls = CommercialRegressionRequest if endpoint == "run" else CommercialRegressionPredictRequest
    body = cls(contract_date_from="2021-10-01", contract_date_to="2026-09-30")
    fn = router.cluster_regression if endpoint == "run" else router.cluster_regression_predict
    fn("road", body, db)
    assert seen["contract_date_from"] == date(2021, 10, 1)
    assert seen["contract_date_to"] == date(2026, 9, 30)
    assert "ORDER BY id" in str(db.execute.call_args.args[0])


def test_single_floor_index_forwards_rolling_dates(monkeypatch):
    seen = {}

    def where(**kwargs):
        seen.update(kwargs)
        return "TRUE", {"cluster_key": "road"}

    monkeypatch.setattr(router, "_tx_where", where)
    monkeypatch.setattr(router, "_cluster_display_label", lambda *args: "도로")
    monkeypatch.setattr(
        router,
        "evaluate_analysis_gates",
        lambda *args, **kwargs: SimpleNamespace(
            floor_index_eligible=True,
            regression_eligible=True,
            count_total=80,
            count_recent=80,
            messages=[],
        ),
    )
    monkeypatch.setattr(
        router,
        "compute_residential_floor_index_regression",
        lambda *args, **kwargs: {
            "dimension": "floor",
            "method": "reference_only",
            "floor_mode": "shop",
            "reference_floor": "1층",
            "controls": [],
            "n_total": 80,
            "cells": [],
            "warnings": [],
        },
    )
    db = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = sample().to_dict("records")
    router.cluster_floor_index(
        "road",
        db,
        contract_date_from=date(2021, 10, 1),
        contract_date_to=date(2026, 9, 30),
    )
    assert seen["contract_date_from"] == date(2021, 10, 1)
    assert seen["contract_date_to"] == date(2026, 9, 30)


def test_date_filter_uses_exact_bounds():
    where, params = router._tx_where(contract_date_from=date(2021, 10, 1), contract_date_to=date(2026, 9, 30))
    assert "contract_date" in where
    assert date(2021, 10, 1) in params.values()
    assert date(2026, 9, 30) in params.values()


@pytest.mark.parametrize("name", ["time_2024H2", "shop_high", "fac_3p", "clu_road"])
def test_category_effect_is_reference_comparison(name):
    assert "기준 대비" in interpret_coefficient(name, name, 200, model_type="linear")


# ---- IMP-033: 빈 도로조건은 「미상」 범주 ----

def _road_df(blank_n=0, cats=("25m미만", "8m미만", "12m미만"), counts=(10, 40, 20)):
    rng = np.random.default_rng(33)
    labels = [c for c, k in zip(cats, counts) for _ in range(k)]
    labels += [None] * blank_n
    n = len(labels)
    df = sample().iloc[:1].copy()
    df = pd.concat([df] * n, ignore_index=True)
    area = rng.uniform(50, 120, n)
    df["transaction_id"] = np.arange(n)
    df["gross_area"] = area
    df["price"] = 10000 + 400 * area + rng.normal(0, 100, n)
    df["unit_price"] = df["price"] / area
    df["building_age"] = rng.integers(1, 30, n)
    df["road_width_label"] = labels
    return df


def _road_req():
    return CommercialRegressionRequest(variables=CommercialRegressionSpec(
        floor=False, zone_type=False, building_use=False, road_width=True,
        contract_period=False))


def test_blank_road_width_becomes_unknown_dummy_with_same_reference():
    df = _road_df(blank_n=7)
    part, labels, cats, ref = engine._add_cat_dummies(
        df, "road_width_label", "roadw", lambda c: f"도로폭 {c.replace('roadw_', '')} (기준 대비)")
    assert ref == sorted(cats)[0] == "12m미만"          # 이름순 첫째, 최다(8m미만) 아님
    assert "미상" not in cats
    assert "roadw_미상" in part.columns and part["roadw_미상"].sum() == 7
    assert "roadw_12m미만" not in part.columns
    assert labels["roadw_미상"] == "도로폭 미상 (기준 대비)"
    assert part.to_numpy().dtype == float


def test_no_blank_design_matrix_unchanged():
    df = _road_df(blank_n=0)
    part, _, cats, ref = engine._add_cat_dummies(df, "road_width_label", "roadw", lambda c: c)
    old = pd.get_dummies(df["road_width_label"], prefix="roadw", drop_first=True).astype(float)
    assert list(part.columns) == list(old.columns)
    pd.testing.assert_frame_equal(part, old, check_dtype=False)
    assert ref == "12m미만" and cats == sorted(cats)


def test_single_real_category_with_blank_drops_variable_like_before():
    df = _road_df(blank_n=6, cats=("25m미만",), counts=(30,))
    part, labels, cats, ref = engine._add_cat_dummies(df, "road_width_label", "roadw", lambda c: c)
    assert part.empty and labels == {} and cats == [] and ref is None
    for variant in (df.assign(road_width_label=None), df[df.road_width_label.notna()]):
        assert engine._add_cat_dummies(variant, "road_width_label", "roadw", lambda c: c)[0].empty


def test_rare_unknown_warning_and_no_unknown_in_predict_options():
    df, req = _road_df(blank_n=3), _road_req()
    _, X, meta, resp = engine._run_regression_core(df, req, is_shop=True)
    assert any("미상 범주가 적습니다" in w and "도로조건 3건" in w for w in resp.warnings)
    assert "roadw_미상" in X.columns
    assert "미상" not in meta.road_width_categories
    assert "미상" not in (engine._meta_to_predict_options(meta, req).road_width_labels or [])
    with pytest.raises(ValueError, match="도로조건"):
        engine._inputs_to_x_row(X, meta, req, CommercialRegressionPredictInputs(
            gross_area=85, building_age=10, road_width_label="미상"))
    row = engine._inputs_to_x_row(X, meta, req, CommercialRegressionPredictInputs(
        gross_area=85, building_age=10, road_width_label="8m미만"))
    assert row["roadw_미상"] == 0.0 and row["roadw_8m미만"] == 1.0
    many = _road_df(blank_n=9)
    _, _, _, resp2 = engine._run_regression_core(many, req, is_shop=True)
    assert not any("미상 범주가 적습니다" in w for w in resp2.warnings)


def test_unknown_column_fully_explained_by_other_columns_is_dropped():
    df = _road_df(blank_n=12)
    # 빈칸 거래가 곧 특정 용도지역 거래라서 「미상」 열이 zone 더미와 똑같다.
    df["zone_type"] = np.where(df.road_width_label.isna(), "공업", "상업")
    req = _road_req()
    req.variables.zone_type = True
    _, X, meta, resp = engine._run_regression_core(df, req, is_shop=True)
    assert "roadw_미상" not in X.columns and "zone_상업" in X.columns
    assert any("「미상」 열이 다른 열로 모두 설명" in w and "roadw_미상" in w for w in resp.warnings)
    out = engine.predict_commercial_regression(df, req, CommercialRegressionPredictInputs(
        gross_area=85, building_age=10, zone_type="상업", road_width_label="8m미만"), is_shop=True)
    assert out["y_hat"] > 0


def test_unknown_column_kept_when_it_adds_information():
    df = _road_df(blank_n=12)
    _, X, _, resp = engine._run_regression_core(df, _road_req(), is_shop=True)
    assert "roadw_미상" in X.columns
    assert not any("모두 설명" in w for w in resp.warnings)
