import pandas as pd
import pytest

from app.built.regression import engine
from app.built.regression.engine import DesignMeta
from app.built.regression.selection import fit as selection_fit
from app.built.schemas import (
    RegressionPredictRequest,
    RegressionRunRequest,
    RegressionVariableSpec,
)


def _frame():
    return pd.DataFrame(
        {
            "price": [100.0, 200.0, 300.0, 400.0],
            "gross_area": [10.0, None, 30.0, 40.0],
            "land_area": [1.0, 2.0, 3.0, 4.0],
            "building_age": [1.0, 2.0, 3.0, 4.0],
            "road_width_label": ["8m", None, "8m", "8m"],
            "zone_type": ["주거", None, "상업", "상업"],
            "building_use": ["상가", "상가", "상가", "상가"],
            "structure_group": ["철근", "철근", None, "철근"],
            "asset_type": ["commercial"] * 4,
            "contract_year": [2023, 2023, 2024, 2024],
            "addr3": ["가", "가", "나", "나"],
            "addr4": [None, None, None, None],
        }
    )


def _cv_frame():
    rows = []
    for year in range(2021, 2025):
        for offset in range(8):
            gross = 50.0 + (year - 2021) * 8 + offset
            rows.append(
                {
                    "price": 1000.0 + gross * 4.0,
                    "gross_area": gross,
                    "contract_year": year,
                    "asset_type": "commercial",
                }
            )
    return pd.DataFrame(rows)


def _cv_spec():
    return RegressionVariableSpec(
        gross_area=True,
        land_area=False,
        building_age=False,
        road_width_dummy=False,
        zone_type_dummy=False,
        building_use_dummy=False,
        structure_dummy=False,
        asset_type_dummy=False,
    )


@pytest.mark.parametrize("failure", [RuntimeError("injected"), Exception("injected"), ZeroDivisionError()])
def test_cv_diagnostic_failure_keeps_cv_result(monkeypatch, caplog, failure):
    frame = _cv_frame()
    spec = _cv_spec()
    baseline_search, baseline_confirm = selection_fit._rolling_time_cv_mape(
        frame, spec, unified=False, response_scale="linear", region_col=None, holdout_last_year=True
    )

    def fail(_actual, _predicted):
        raise failure

    monkeypatch.setattr(selection_fit, "error_distribution", fail)
    with caplog.at_level("WARNING", logger=selection_fit.__name__):
        search, confirm = selection_fit._rolling_time_cv_mape(
            frame, spec, unified=False, response_scale="linear", region_col=None, holdout_last_year=True
        )

    assert (search.mape, search.folds, search.n_trades, search.years, search.evaluation_signature) == (
        baseline_search.mape,
        baseline_search.folds,
        baseline_search.n_trades,
        baseline_search.years,
        baseline_search.evaluation_signature,
    )
    assert (confirm.mape, confirm.folds, confirm.n_trades, confirm.years, confirm.evaluation_signature) == (
        baseline_confirm.mape,
        baseline_confirm.folds,
        baseline_confirm.n_trades,
        baseline_confirm.years,
        baseline_confirm.evaluation_signature,
    )
    assert search.error_distribution is None
    assert confirm.error_distribution is None
    assert any("regression CV diagnostic failed at error_distribution" in record.message for record in caplog.records)


def test_training_diagnostic_failure_isolated(monkeypatch):
    frame = _cv_frame()
    spec = _cv_spec()
    baseline = engine._fit_ols(frame, spec, "sigungu", "test")

    def fail(_actual, _predicted):
        raise RuntimeError("injected")

    import app.regression_error_distribution as diagnostics

    monkeypatch.setattr(diagnostics, "error_distribution", fail)
    isolated = engine._fit_ols(frame, spec, "sigungu", "test")

    assert isolated.n == baseline.n
    assert isolated.mape == baseline.mape
    assert isolated.coefficients == baseline.coefficients
    assert isolated.error_distribution is None
    assert isolated.top_errors == []


def test_coverage_drop_gain_uses_joint_missingness(monkeypatch):
    frame = _frame()
    request = RegressionRunRequest(
        asset_type="commercial",
        variables=RegressionVariableSpec(
            gross_area=True,
            land_area=False,
            building_age=False,
            road_width_dummy=False,
            building_use_dummy=False,
            structure_dummy=False,
            asset_type_dummy=False,
            assessed_land_price=False,
            zone_type_dummy=True,
        ),
        exclude_outliers_iqr=False,
    )
    monkeypatch.setattr(
        engine,
        "_coverage_focus",
        lambda _conn, _req: (frame, request, None, False),
    )

    result = engine.regression_coverage(None, request)
    assert result.analyzable_n == 3
    assert "approve_year" in {item.key for item in result.variables}
    assert {item.key: item.gain for item in result.drop_gain}["gross_area"] == 1
    assert {item.key: item.gain for item in result.drop_gain}["zone_type_dummy"] == 0


def test_coverage_keeps_categorical_unknown_rows(monkeypatch):
    frame = _frame()
    request = RegressionRunRequest(
        asset_type="commercial",
        categorical_missing="keep_unknown",
        variables=RegressionVariableSpec(
            gross_area=False,
            land_area=False,
            building_age=False,
            road_width_dummy=False,
            building_use_dummy=False,
            structure_dummy=False,
            asset_type_dummy=False,
            zone_type_dummy=True,
        ),
        exclude_outliers_iqr=False,
    )
    monkeypatch.setattr(
        engine,
        "_coverage_focus",
        lambda _conn, _req: (frame, request, None, False),
    )

    result = engine.regression_coverage(None, request)
    assert result.analyzable_n == len(frame)
    assert result.sample_composition is None


def test_coverage_reports_partial_excluded_separately(monkeypatch):
    frame = _frame()
    request = RegressionRunRequest(
        asset_type="commercial",
        variables=RegressionVariableSpec(
            gross_area=False,
            land_area=False,
            building_age=False,
            road_width_dummy=False,
            building_use_dummy=False,
            structure_dummy=False,
            asset_type_dummy=False,
            assessed_land_price=False,
            zone_type_dummy=False,
        ),
        exclude_outliers_iqr=False,
    )
    def coverage_focus(_conn, req):
        if req.include_partial:
            return (pd.concat([frame, frame.iloc[:2]], ignore_index=True), req, None, False)
        return (frame, req, None, False)

    monkeypatch.setattr(engine, "_coverage_focus", coverage_focus)

    result = engine.regression_coverage(None, request)
    assert result.base_n == len(frame)
    assert result.partial_excluded == 2
    assert result.base_n + result.partial_excluded == 6


def test_prediction_does_not_require_dropped_continuous_column():
    meta = DesignMeta(
        feature_columns=["land_area"],
        continuous_ranges={"gross_area": (10.0, 100.0), "land_area": (1.0, 10.0)},
    )
    variables = RegressionVariableSpec(
        gross_area=True,
        land_area=True,
        building_age=False,
        road_width_dummy=False,
        zone_type_dummy=False,
        building_use_dummy=False,
        structure_dummy=False,
        asset_type_dummy=False,
    )
    request = RegressionPredictRequest(
        admin_level="sigungu",
        land_area=5.0,
    )

    result = engine._input_to_x_row(meta, variables, request)

    assert list(result.columns) == ["land_area"]
    assert result.iloc[0]["land_area"] == 5.0


def test_composition_returns_null_when_no_rows_are_excluded():
    frame = _frame()
    composition = engine.build_sample_composition(frame, frame.index)
    assert composition is None


def test_composition_without_contract_year_returns_empty_distribution():
    frame = _frame().drop(columns=["contract_year"])
    composition = engine.build_sample_composition(frame, frame.index[:-1])
    assert composition is not None
    assert composition.excluded is not None
    assert composition.excluded.contract_year_counts == {}
