import pandas as pd

from app.built.regression import engine
from app.built.regression.engine import DesignMeta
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
