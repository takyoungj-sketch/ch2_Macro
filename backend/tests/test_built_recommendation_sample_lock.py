"""추천 추정 표본, Twin 필터, 부분 CV 순위."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.built.regression.engine import (
    _lock_recommendation_sample,
    _with_recommendation_missing_policy,
)
from app.built.regression.selection.best_subset import _rank_candidates
from app.built.regression.selection.fit import BlockFitResult, CvPhase
from app.built.schemas import RegressionRunRequest, RegressionVariableSpec


def _fit(mape: float, phase: CvPhase, blocks: list[str]) -> BlockFitResult:
    return BlockFitResult(
        blocks=blocks,  # type: ignore[arg-type]
        variables=RegressionVariableSpec(),
        response_scale="linear",
        n=40,
        n_params=2,
        aic=1.0,
        bic=1.0,
        adj_r_squared=None,
        mape=10.0,
        model=None,
        x_const=pd.DataFrame(),
        y_price=np.array([]),
        joint_f_tests={},
        cv_mape=mape,
        cv_folds=phase.folds,
        cv_search=phase,
    )


def test_partial_cv_does_not_outrank_a_complete_search():
    partial = _fit(
        5.0,
        CvPhase(
            mape=5.0,
            folds=2,
            years=(2022, 2024),
            held_years=(2022, 2023, 2024),
            failure_reasons=((2023, "학습 표본 부족"),),
        ),
        ["gross_area"],
    )
    complete = _fit(
        20.0,
        CvPhase(mape=20.0, folds=2, years=(2022, 2023), held_years=(2022, 2023)),
        ["land_area"],
    )
    ranked = _rank_candidates(
        [(partial.blocks, partial, None), (complete.blocks, complete, None)],
        "cv_mape",
    )
    assert [list(item.blocks) for item in ranked] == [["land_area"]]


def test_sample_lock_drops_rows_the_selected_model_would_keep():
    frame = pd.DataFrame(
        {
            "price": [100.0, 100.0, 100.0, 100.0],
            "gross_area": [10.0, 10.0, 10.0, 10.0],
            "land_area": [5.0, 5.0, None, None],
        }
    )
    req = RegressionRunRequest(
        asset_type="commercial",
        sample_lock_blocks=["gross_area", "land_area"],
        categorical_missing="drop",
    )
    locked = _lock_recommendation_sample(
        frame,
        req,
        admin_level="sigungu",
        addr4_city=False,
        mode="sigungu_only",
        unified=False,
    )
    assert len(locked) == 2
    kept = _with_recommendation_missing_policy(req)
    assert kept.categorical_missing == "keep_unknown"


def test_twin_fetch_keeps_the_analysis_filters():
    from app.built.regression.candidates.factory import fetch_candidate_rows

    captured: dict = {}

    class Result:
        def mappings(self):
            return self

        def all(self):
            return []

    class Conn:
        def execute(self, sql, params):
            captured["sql"] = str(sql)
            captured["params"] = params
            return Result()

    req = RegressionRunRequest(
        asset_type="commercial",
        enrich=False,
        road_width_labels=["narrow"],
        zone_types=["상업지역"],
        building_uses=["근린생활"],
        gross_area_min=10,
        building_age_max=30,
        exclude_outliers_iqr=True,
    )
    fetch_candidate_rows(
        Conn(),
        admin_level="eupmyeondong",
        region_codes=("1111010100",),
        asset_type="commercial",
        req=req,
    )
    sql = captured["sql"]
    assert "road_width_label = ANY(:road_width_labels)" in sql
    assert "zone_type = ANY(:zone_types)" in sql
    assert "building_use = ANY(:building_uses)" in sql
    assert "gross_area >= :gross_area_min" in sql
    assert "building_age <= :building_age_max" in sql
    assert captured["params"]["road_width_labels"] == ["narrow"]


def test_twin_fetch_binds_enriched_zone_filter():
    from types import SimpleNamespace

    from app.built.regression.candidates.factory import fetch_candidate_rows

    class Conn:
        def execute(self, sql, params):
            assert "WHERE c.canon = ANY(:zone_types)" in str(sql)
            assert sql.compile().construct_params(params)["zone_types"] == ["상업지역"]
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))

    req = RegressionRunRequest(asset_type="commercial", enrich=True, zone_types=["상업지역"])
    fetch_candidate_rows(
        Conn(), admin_level="eupmyeondong", region_codes=("30140101",),
        asset_type=req.asset_type, req=req,
    )


def test_twin_fetch_default_uses_enriched_zone_filter():
    from types import SimpleNamespace

    from app.built.regression.candidates.factory import fetch_candidate_rows

    class Conn:
        def execute(self, sql, params):
            assert "WHERE c.canon = ANY(:zone_types)" in str(sql)
            assert "zone_type = ANY(:zone_types)" not in str(sql)
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))

    req = RegressionRunRequest(asset_type="commercial", zone_types=["상업지역"])
    fetch_candidate_rows(
        Conn(), admin_level="eupmyeondong", region_codes=("30140101",),
        asset_type=req.asset_type, req=req,
    )


@pytest.mark.parametrize("cause", ["land_area", "partial", "zone", "direct", "thin_base"])
def test_twin_eligibility_counts_actual_pool_rows(cause):
    from types import SimpleNamespace

    from app.built.regression.selection.context import SelectionContext
    from app.built.regression.selection.pooling import build_pool_frame
    from app.recommendation.twin_validation import validate_recommend_twin_neighbors

    anchor, first, second = "30140101", "44131101", "43111101"
    checked_sql = {
        "partial": "is_partial_ownership",
        "zone": "zone_type = ANY",
        "direct": "deal_type",
    }
    rows = [
        dict(eupmyeondong_code=code, transaction_id=100 * k + i,
             price=float(100 + i), gross_area=20.0, land_area=10.0)
        for k, code in enumerate((anchor, first, second)) for i in range(5)
    ]
    if cause in ("land_area", "thin_base"):
        rows[5]["land_area"] = None
    if cause == "thin_base":
        rows[0]["land_area"] = None

    class Conn:
        selects = 0

        def execute(self, sql, params):
            assert set(params["codes"]) == {anchor, first, second}
            if "COUNT(*)" in str(sql):
                assert all(fragment not in str(sql) for fragment in checked_sql.values())
                result = [dict(code=code, n=5) for code in params["codes"]]
            else:
                self.selects += 1
                if cause in checked_sql:
                    assert checked_sql[cause] in str(sql)
                    result = [row for row in rows if row["transaction_id"] != 100]
                else:
                    result = rows
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: result))

    from app.built.schemas import RegressionSelectionRequest

    req = RegressionSelectionRequest(
        asset_type="commercial", region_codes=[anchor], profile_version="v2.1-national",
        enrich=False,
        include_partial=cause != "partial", zone_types=["상업지역"] if cause == "zone" else [],
        exclude_direct_trades=cause == "direct",
        profile_twin_neighbors=[{"region_code": code} for code in (first, second)],
    )
    ctx = SelectionContext(pd.DataFrame(rows[:5]), "Local", "eupmyeondong", False, "two_way", False)
    conn = Conn()
    result = validate_recommend_twin_neighbors(
        conn, req=req, admin_level=ctx.admin_level, search_pool=["gross_area", "land_area"],
        anchor_df=ctx.df, local_ctx=ctx, fixed_blocks=["gross_area", "land_area"],
    )
    assert conn.selects == 1
    assert result.twin_codes == (second,)
    assert [(c.raw_count, c.effective_count, c.reason) for c in result.sample_checks] == [
        (5, 4, "min_effective_n"), (5, 5, None),
    ]
    pool, _ = build_pool_frame(
        result.source_rows, req=req, local_ctx=ctx, region_codes=(anchor, second),
        blocks=["gross_area", "land_area"], region_col=None,
    )
    assert pool.selection_n == (9 if cause == "thin_base" else 10)
    assert set(pool.df["eupmyeondong_code"]) == {anchor, second}


def test_prediction_uses_the_recommendation_sample_lock(monkeypatch):
    import pytest
    from app.built.regression import engine
    from app.built.schemas import RegressionPredictRequest

    req = RegressionPredictRequest(
        asset_type="commercial", admin_level="sigungu",
        sample_lock_blocks=["gross_area", "land_area"], categorical_missing="drop",
    )
    frame = pd.DataFrame({"price": [100.] * 40, "gross_area": [10.] * 40,
                          "land_area": [5.] * 20 + [None] * 20})
    monkeypatch.setattr(engine, "_prepare_regression_scope", lambda *_: (frame, req, False, "sigungu_only", 0))
    monkeypatch.setattr(engine, "_focus_admin_level", lambda *_: "sigungu")
    monkeypatch.setattr(engine, "_eup_scope_for_level", lambda *_: None)
    monkeypatch.setattr(engine, "_scope_for_level", lambda *a, **kw: frame)
    monkeypatch.setattr(engine, "_label_for_level", lambda *a, **kw: "test")
    monkeypatch.setattr(engine, "_window_year_index", lambda *_: None)

    class ReachedDesign(Exception):
        pass

    def capture_design(df, variables, **kwargs):
        assert len(df) == 20
        assert kwargs["categorical_missing"] == "keep_unknown"
        raise ReachedDesign

    monkeypatch.setattr(engine, "_build_design_matrix", capture_design)
    with pytest.raises(ReachedDesign):
        engine.predict_regression(None, req)
