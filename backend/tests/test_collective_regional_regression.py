"""집합 지역회귀 — 단지 그레인 OLS 단위 테스트 (DB 없음)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import statsmodels.api as sm
import pytest
from pydantic import ValidationError

from app.collective.regional_regression import engine
from app.collective.regional_regression.engine import (
    MIN_FIT_N,
    MIN_TX,
    WEIGHT_N0,
    _asset_type_ref,
    _category_support,
    _collapse_dummy,
    _design,
    _extension_comparison,
    assign_region_groups,
    _eligible_mask,
    _fit_ols,
    _flags,
    _is_usable_tier,
    _newbuild_age0_gap,
    _opt_num,
    _opt_str,
    _price_intervals,
    _split_hold,
    _tx_weights,
    _usable_tier_mask,
    build_sample_funnel,
)
from app.collective.regional_regression.schemas import (
    RegionalRegressionPredictInputs,
    RegionalRegressionPredictRequest,
    RegionalRegressionRunRequest,
    RegionalRegressionVariables,
)


def test_flags_split_csv():
    assert _flags("hh_zero,scale_inconsistent") == {"hh_zero", "scale_inconsistent"}
    assert _flags(None) == set()
    assert _flags(np.nan) == set()


def test_opt_num_and_str():
    assert _opt_num(None) is None
    assert _opt_num(np.nan) is None
    assert _opt_num(12.5) == 12.5
    assert _opt_str(None) is None
    assert _opt_str("") is None
    assert _opt_str(" 현대 ") == "현대"


def test_collapse_dummy_merges_rare():
    s = pd.Series(["철근"] * 10 + ["벽돌"] * 2 + ["목"] * 1)
    out = _collapse_dummy(s, min_n=5)
    assert (out == "철근").sum() == 10
    assert (out == "기타").sum() == 3


def test_eligible_mask_requires_usable_tier_and_selected_cols():
    df = pd.DataFrame(
        {
            "median": [800, 900, 0, 850],
            "match_tier": ["A", "Z", "A", "C"],
            "households": [200, 180, 90, np.nan],
            "max_floor": [15, 12, 10, 11],
            "building_age": [10, 8, 5, 7],
            "parking_per_household": [1.1, 1.0, 0.9, 1.2],
            "n_tx": [10, 10, 10, 10],
            "asset_type": ["apartment"] * 4,
        }
    )
    v = RegionalRegressionVariables()
    m = _eligible_mask(df, v)
    assert m.tolist() == [True, False, False, False]


def test_eligible_mask_drops_thin_tx():
    df = pd.DataFrame(
        {
            "median": [800, 900],
            "match_tier": ["A", "A"],
            "households": [200, 180],
            "max_floor": [15, 12],
            "building_age": [10, 8],
            "parking_per_household": [1.1, 1.0],
            "n_tx": [4, 5],
            "asset_type": ["apartment", "apartment"],
        }
    )
    v = RegionalRegressionVariables()
    assert _eligible_mask(df, v).tolist() == [False, True]


def test_eligible_mask_min_tx_option():
    df = pd.DataFrame(
        {
            "median": [800, 900, 850],
            "match_tier": ["A", "A", "A"],
            "households": [200, 180, 160],
            "max_floor": [15, 12, 10],
            "building_age": [10, 8, 6],
            "parking_per_household": [1.1, 1.0, 0.9],
            "n_tx": [2, 3, 5],
            "asset_type": ["apartment"] * 3,
        }
    )
    v = RegionalRegressionVariables()
    assert _eligible_mask(df, v).tolist() == [False, False, True]
    assert _eligible_mask(df, v, min_tx=3).tolist() == [False, True, True]
    assert _eligible_mask(df, v, min_tx=2).tolist() == [True, True, True]


def test_sample_funnel_uses_min_tx():
    df = pd.DataFrame(
        {
            "median": [800.0, 900.0],
            "match_tier": ["A", "A"],
            "households": [200.0, 180.0],
            "max_floor": [15.0, 12.0],
            "building_age": [10.0, 8.0],
            "parking_per_household": [1.1, 1.0],
            "n_tx": [3, 5],
            "asset_type": ["apartment", "apartment"],
        }
    )
    v = RegionalRegressionVariables(parking=False, households=False, max_floor=False, building_age=False)
    sample5 = build_sample_funnel(df, v, train_idx=df.index[[1]], hold_idx=df.index[:0], min_tx=5)
    assert _step(sample5, "thin_tx").label == "최소 거래수 미달(<5)"
    assert _step(sample5, "thin_tx").n == 1
    sample3 = build_sample_funnel(df, v, train_idx=df.index, hold_idx=df.index[:0], min_tx=3)
    assert _step(sample3, "thin_tx").label == "최소 거래수 미달(<3)"
    assert _step(sample3, "thin_tx").n == 0
    assert sample3.n_analysis == 2


def test_title_and_pnu_tiers_are_usable():
    assert _is_usable_tier("apartment", "T") is True
    assert _is_usable_tier("apartment", "P") is True
    assert _is_usable_tier("apartment", "A") is True
    assert _is_usable_tier("apartment", "D") is True
    assert _is_usable_tier("apartment", "F") is True
    assert _is_usable_tier("apartment", "E") is False
    assert _is_usable_tier("rowhouse", "T") is True
    assert _is_usable_tier("officetel", "T") is True
    assert _is_usable_tier("rowhouse", "Z") is False
    assert _is_usable_tier("officetel", "P", "kapt_same_pnu") is False
    assert _is_usable_tier("apartment", "P", "pnu_unique") is True


def test_kapt_same_pnu_excluded_from_usable_mask():
    df = pd.DataFrame(
        {
            "asset_type": ["officetel", "officetel", "apartment"],
            "match_tier": ["P", "T", "P"],
            "match_rule": ["kapt_same_pnu", "title_pnu", "pnu_unique"],
        }
    )
    assert _usable_tier_mask(df).tolist() == [False, True, True]


def test_fit_ols_recovers_scale_signal():
    rng = np.random.default_rng(0)
    n = 80
    hh = rng.uniform(50, 800, n)
    age = rng.uniform(1, 30, n)
    y = np.exp(6.7 + 0.0004 * hh - 0.01 * age + rng.normal(0, 0.05, n))
    work = pd.DataFrame({"median": y, "households": hh, "building_age": age})
    x = pd.DataFrame({"households": hh, "building_age": age})
    train_idx = work.index[:60]
    hold_idx = work.index[60:]
    fit = _fit_ols(work, x, model_type="log", train_idx=train_idx, hold_idx=hold_idx)
    assert fit is not None
    assert fit["n"] >= MIN_FIT_N
    assert fit["adj_r_squared"] is not None and fit["adj_r_squared"] > 0.5
    assert fit["hold_mape"] is not None
    names = {c.name for c in fit["coefficients"]}
    assert "households" in names and "building_age" in names


def test_design_structure_dummies_drop_reference():
    work = pd.DataFrame(
        {
            "households": [100] * 14,
            "structure_group": ["철근콘크리트"] * 8 + ["벽돌"] * 6,
        }
    )
    v = RegionalRegressionVariables(
        households=True,
        max_floor=False,
        building_age=False,
        parking=False,
        structure=True,
        builder=False,
    )
    x, labels, _warn = _design(work, v)
    dummy_cols = [c for c in x.columns if c.startswith("struct_")]
    assert dummy_cols == ["struct_벽돌"]
    assert labels["_struct_ref"] == "철근콘크리트"
    assert "struct_철근콘크리트" not in x.columns


def test_assessed_land_price_is_optional_raw_regressor():
    work = pd.DataFrame(
        {
            "median": [800.0, 900.0, 1000.0],
            "match_tier": ["A", "A", "A"],
            "n_tx": [10, 10, 10],
            "households": [100.0, 120.0, 140.0],
            "max_floor": [10.0, 12.0, 14.0],
            "building_age": [5.0, 6.0, 7.0],
            "parking_per_household": [1.0, 1.1, 1.2],
            "assessed_land_price": [120000.0, 150000.0, np.nan],
        }
    )
    v = RegionalRegressionVariables(assessed_land_price=True)
    eligible = _eligible_mask(work, v)
    assert eligible.tolist() == [True, True, False]
    x, labels, _warn = _design(work.loc[eligible], v)
    assert x["assessed_land_price"].tolist() == [120000.0, 150000.0]
    assert labels["assessed_land_price"] == "개별공시지가 (원/㎡, 최신 대표 필지)"


def test_design_builder_ref_is_most_frequent():
    work = pd.DataFrame(
        {
            "households": [100] * 19,
            "builder_group": ["현대"] * 8 + ["계룡"] * 6 + ["한화"] * 5,
        }
    )
    v = RegionalRegressionVariables(
        households=True,
        max_floor=False,
        building_age=False,
        parking=False,
        structure=False,
        builder=True,
    )
    x, labels, _warn = _design(work, v)
    assert labels["_builder_ref"] == "현대"
    assert "builder_현대" not in x.columns
    assert "builder_계룡" in x.columns and "builder_한화" in x.columns


def test_pick_dummy_ref_tie_breaks_alphabetically():
    from app.collective.regional_regression.engine import _pick_dummy_ref

    s = pd.Series(["금성"] * 4 + ["계룡"] * 4)
    assert _pick_dummy_ref(s) == "계룡"


def _funnel_frame() -> pd.DataFrame:
    """12단지: 적합 5 · 변수 탈락 4(한 행 한 사유) · 매칭 탈락 3."""
    n = 12
    df = pd.DataFrame(
        {
            "median": [800.0] * n,
            "match_tier": ["A"] * 9 + ["E", "Z", None],
            "households": [200.0] * n,
            "max_floor": [15.0] * n,
            "building_age": [10.0] * n,
            "parking_per_household": [1.1] * n,
            "structure_group": ["RC"] * n,
            "builder_group": ["한화"] * n,
            "quality_flags": [set() for _ in range(n)],
            "attr_quality_flags": [None] * n,
            "n_tx": [10] * n,
            "asset_type": ["apartment"] * n,
        }
    )
    df.at[5, "households"] = np.nan
    df.at[6, "max_floor"] = np.nan
    df.at[7, "parking_per_household"] = np.nan
    df.at[8, "households"] = np.nan
    df.at[8, "quality_flags"] = {"hh_zero"}
    df.at[8, "attr_quality_flags"] = "hh_zero"
    return df


def _step(sample, code: str):
    return next(s for s in sample.funnel if s.code == code)


def test_sample_funnel_exclusive_drop_reasons():
    df = _funnel_frame()
    v = RegionalRegressionVariables()
    elig = _eligible_mask(df, v)
    sample = build_sample_funnel(df, v, train_idx=df.index[elig], hold_idx=df.index[:0])

    assert sample.n_pool == 12
    assert sample.n_usable_tier == 9
    assert sample.n_analysis == 5
    assert _step(sample, "pool").n == 12
    assert _step(sample, "pool").label == "원본 단지"
    assert _step(sample, "usable").label == "속성 연결됨"
    assert _step(sample, "match_drop").label == "매칭 불확실·불가"
    assert _step(sample, "match_drop").delta is None
    assert _step(sample, "match_drop").n == 3
    assert _step(sample, "usable").n == 9
    assert _step(sample, "thin_tx").label == "최소 거래수 미달(<5)"
    assert _step(sample, "thin_tx").n == 0
    assert _step(sample, "var_drop").label == "숫자 결측 제외"
    assert _step(sample, "var_drop").n == 4
    assert _step(sample, "analysis").n == 5
    assert _step(sample, "train").n == 5
    assert _step(sample, "hold").n == 0

    match_n = {r.code: r.n for r in _step(sample, "match_drop").reasons}
    assert match_n["tier_E"] == 1
    assert match_n["tier_Z"] == 1
    assert match_n["no_attr"] == 1
    assert sum(match_n.values()) == 3

    var_n = {r.code: r.n for r in _step(sample, "var_drop").reasons}
    assert var_n == {
        "households_missing": 1,
        "max_floor_missing": 1,
        "parking_missing": 1,
        "households_flag": 1,
    }


def test_sample_funnel_splits_category_drop_and_notes_overlap():
    df = pd.DataFrame(
        {
            "median": [800.0, 900.0, 700.0],
            "match_tier": ["A", "A", "A"],
            "households": [np.nan, 120.0, 80.0],
            "structure_group": [None, None, "RC"],
            "n_tx": [10, 10, 10],
        }
    )
    v = RegionalRegressionVariables(
        households=True,
        max_floor=False,
        building_age=False,
        parking=False,
        structure=True,
        builder=False,
        asset_type_dummy=False,
    )
    kept = df.index[[2]]
    sample = build_sample_funnel(
        df,
        v,
        train_idx=kept,
        hold_idx=df.index[:0],
        categorical_missing="drop",
        category_columns=["structure_group"],
    )
    assert _step(sample, "var_drop").n == 1
    assert "범주 미상도 있는 단지 1곳" in (_step(sample, "var_drop").note or "")
    assert _step(sample, "cat_drop").label == "범주 결측 제외"
    assert _step(sample, "cat_drop").n == 1
    assert _step(sample, "analysis").label == "최종 분석 표본"
    assert _step(sample, "analysis").n == 1
    assert all(step.code != "cat_drop" for step in build_sample_funnel(
        df, v, train_idx=df.index[[1, 2]], hold_idx=df.index[:0], category_columns=["structure_group"]
    ).funnel)


def test_eligible_keeps_missing_builder_and_structure():
    df = pd.DataFrame(
        {
            "median": [800, 900],
            "match_tier": ["T", "A"],
            "households": [40, 200],
            "max_floor": [8, 15],
            "building_age": [12, 10],
            "parking_per_household": [np.nan, 1.1],
            "structure_group": ["", "RC"],
            "builder_group": [None, "한화"],
            "n_tx": [8, 10],
            "asset_type": ["apartment", "apartment"],
        }
    )
    v = RegionalRegressionVariables(
        parking=False,
        structure=True,
        builder=True,
    )
    assert _eligible_mask(df, v).tolist() == [True, True]
    v_park = RegionalRegressionVariables(parking=True, structure=True, builder=True)
    assert _eligible_mask(df, v_park).tolist() == [False, True]


def test_design_missing_builder_becomes_misang():
    work = pd.DataFrame(
        {
            "households": [100] * 14,
            "builder_group": [""] * 8 + ["한화"] * 6,
        }
    )
    v = RegionalRegressionVariables(
        households=True,
        max_floor=False,
        building_age=False,
        parking=False,
        structure=False,
        builder=True,
    )
    x, labels, _warn = _design(work, v)
    assert labels["_builder_ref"] == "한화"
    assert "builder_한화" not in x.columns
    assert "builder_미상" in x.columns
    assert int(x["builder_미상"].sum()) == 8


def test_sample_funnel_structure_missing_stays_in_sample():
    df = _funnel_frame()
    df.loc[0, "structure_group"] = ""
    v = RegionalRegressionVariables(structure=True)
    elig = _eligible_mask(df, v)
    sample = build_sample_funnel(df, v, train_idx=df.index[elig], hold_idx=df.index[:0])
    assert sample.n_analysis == 5
    var_n = {r.code: r.n for r in _step(sample, "var_drop").reasons}
    assert "structure_missing" not in var_n
    assert _step(sample, "match_drop").n == 3


def test_sample_funnel_hold_is_split_not_drop():
    n = 50
    df = pd.DataFrame(
        {
            "median": [800.0] * n,
            "match_tier": ["A"] * n,
            "households": [200.0] * n,
            "max_floor": [15.0] * n,
            "building_age": [10.0] * n,
            "parking_per_household": [1.1] * n,
            "structure_group": ["RC"] * n,
            "builder_group": ["한화"] * n,
            "quality_flags": [set() for _ in range(n)],
            "n_tx": [10] * n,
            "asset_type": ["apartment"] * n,
        }
    )
    v = RegionalRegressionVariables()
    elig_idx = df.index[_eligible_mask(df, v)]
    train_idx, hold_idx = _split_hold(elig_idx)
    sample = build_sample_funnel(df, v, train_idx=train_idx, hold_idx=hold_idx)
    assert _step(sample, "var_drop").n == 0
    assert _step(sample, "thin_tx").n == 0
    assert sample.n_analysis == 50
    assert sample.n_hold > 0
    assert sample.n_fit + sample.n_hold == sample.n_analysis
    assert _step(sample, "hold").kind == "split"
    assert _step(sample, "train").n == sample.n_fit


def test_funnel_thin_tx_by_asset_type():
    df = _funnel_frame()
    df.loc[0, "n_tx"] = 2
    df.loc[1, "n_tx"] = 3
    df.loc[1, "asset_type"] = "rowhouse"
    df.loc[1, "match_tier"] = "T"
    v = RegionalRegressionVariables()
    elig = _eligible_mask(df, v)
    sample = build_sample_funnel(df, v, train_idx=df.index[elig], hold_idx=df.index[:0])
    thin = _step(sample, "thin_tx")
    assert thin.n == 2
    reasons = {r.code: r.n for r in thin.reasons}
    assert reasons["thin_apartment"] == 1
    assert reasons["thin_rowhouse"] == 1
    assert _step(sample, "usable").label == "속성 연결됨"
    assert sample.n_analysis == 3


def test_design_atype_ref_is_apartment():
    work = pd.DataFrame(
        {
            "households": [100] * 20,
            "asset_type": ["officetel"] * 8 + ["apartment"] * 12,
        }
    )
    v = RegionalRegressionVariables(
        households=True,
        max_floor=False,
        building_age=False,
        parking=False,
        structure=False,
        builder=False,
        asset_type_dummy=True,
    )
    x, labels, warn = _design(work, v)
    assert labels["_atype_ref"] == "apartment"
    assert "atype_officetel" in x.columns
    assert "atype_apartment" not in x.columns
    assert _asset_type_ref(["officetel", "rowhouse"]) == "rowhouse"


def test_tx_weights_shrink_toward_n0():
    w = _tx_weights(pd.Series([5, 10, 90]))
    assert abs(w[0] - 5 / (5 + WEIGHT_N0)) < 1e-9
    assert abs(w[1] - 0.5) < 1e-9
    assert w[2] > w[1] > w[0]
    assert w[2] < 1.0


def test_fit_wls_differs_from_equal_when_n_tx_skewed():
    rng = np.random.default_rng(1)
    n = 40
    hh = rng.uniform(50, 400, n)
    # 거래 많은 단지가 더 비싸게 — equal은 신호를 약하게, tx는 강하게
    n_tx = np.array([5] * 20 + [80] * 20)
    y = np.exp(6.5 + 0.0002 * hh + 0.004 * (n_tx > 20) + rng.normal(0, 0.03, n))
    work = pd.DataFrame({"median": y, "households": hh, "n_tx": n_tx})
    x = pd.DataFrame({"households": hh})
    eq = _fit_ols(work, x, model_type="log", weight_mode="equal")
    tx = _fit_ols(work, x, model_type="log", weight_mode="tx")
    assert eq is not None and tx is not None
    assert tx["n_effective"] is not None
    assert tx["n_effective"] < tx["n"]
    assert eq["weight_mode"] == "equal"
    assert tx["weight_mode"] == "tx"


def test_newbuild_age0_gap_none_without_age_column():
    rng = np.random.default_rng(0)
    n = 30
    hh = rng.uniform(80, 400, n)
    work = pd.DataFrame(
        {
            "median": np.exp(6.5 + 0.0004 * hh),
            "households": hh,
            "building_age": np.full(n, 10.0),
        }
    )
    x = pd.DataFrame({"households": work["households"]})
    fit = _fit_ols(work, x, model_type="log")
    assert fit is not None
    assert _newbuild_age0_gap(work, x, fit, model_type="log") is None


def test_newbuild_age0_gap_empty_when_no_young_stock():
    n = 30
    work = pd.DataFrame(
        {
            "median": np.exp(6.7 - 0.01 * np.arange(10, 40)),
            "households": np.full(n, 200.0),
            "building_age": np.arange(10, 40, dtype=float),
        }
    )
    x = pd.DataFrame({"households": work["households"], "building_age": work["building_age"]})
    fit = _fit_ols(work, x, model_type="log")
    assert fit is not None
    gap = _newbuild_age0_gap(work, x, fit, model_type="log")
    assert gap is not None
    assert gap.n_0_3 == 0
    assert gap.median_residual_pct is None
    assert gap.thin is True


def test_newbuild_age0_gap_positive_when_young_above_age0_pred():
    n = 40
    age = np.linspace(5, 40, n)
    hh = np.linspace(80, 400, n)
    y = np.exp(6.5 + 0.0003 * hh - 0.012 * age)
    work = pd.DataFrame({"median": y, "households": hh, "building_age": age})
    x = pd.DataFrame({"households": hh, "building_age": age})
    fit = _fit_ols(work, x, model_type="log")
    assert fit is not None
    x0 = x.copy()
    x0["building_age"] = 0.0
    x0c = sm.add_constant(x0, has_constant="add").reindex(columns=fit["x_cols"], fill_value=0.0)
    raw0 = np.asarray(fit["model"].predict(x0c), dtype=float)
    yhat0 = np.exp(raw0) * float(fit["smear"])
    young = work.index[:12]
    work = work.copy()
    x = x.copy()
    work.loc[young, "building_age"] = np.array([1.0, 2.0, 3.0] * 4)
    x.loc[young, "building_age"] = work.loc[young, "building_age"]
    work.loc[young, "median"] = yhat0[:12] * 1.4
    gap = _newbuild_age0_gap(work, x, fit, model_type="log")
    assert gap is not None
    assert gap.n_0_3 == 12
    assert gap.n_0_1 == 4
    assert gap.median_residual_pct is not None and abs(gap.median_residual_pct - 28.6) < 1.0
    assert gap.underpred_share_pct == 100.0
    assert gap.thin is False


def test_newbuild_age0_gap_thin_when_few_young():
    n = 30
    age = np.array([2.0, 2.0, 2.0] + [20.0] * 27)
    hh = np.full(n, 180.0)
    y = np.exp(6.6 - 0.012 * age)
    work = pd.DataFrame({"median": y, "households": hh, "building_age": age})
    x = pd.DataFrame({"households": hh, "building_age": age})
    fit = _fit_ols(work, x, model_type="log")
    assert fit is not None
    gap = _newbuild_age0_gap(work, x, fit, model_type="log")
    assert gap is not None
    assert gap.n_0_3 == 3
    assert gap.thin is True


def test_price_intervals_pi_wider_than_mean_ci():
    rng = np.random.default_rng(0)
    n = 40
    hh = rng.uniform(80, 400, n)
    age = rng.uniform(5, 30, n)
    y = np.exp(6.5 + 0.0003 * hh - 0.01 * age + rng.normal(0, 0.08, n))
    work = pd.DataFrame({"median": y, "households": hh, "building_age": age})
    x = pd.DataFrame({"households": hh, "building_age": age})
    fit = _fit_ols(work, x, model_type="log")
    assert fit is not None
    x1 = pd.DataFrame({"households": [200.0], "building_age": [0.0]})
    x1c = sm.add_constant(x1, has_constant="add").reindex(columns=fit["x_cols"], fill_value=0)
    y_hat, ci_lo, ci_hi, pi_lo, pi_hi = _price_intervals(
        fit["model"], x1c, model_type="log", smear=float(fit["smear"])
    )
    assert ci_lo is not None and ci_hi is not None and pi_lo is not None and pi_hi is not None
    assert pi_lo < ci_lo <= y_hat <= ci_hi < pi_hi


def test_price_intervals_level_changes_only_ranges_and_request_rejects_other_levels():
    rng = np.random.default_rng(1)
    n = 40
    hh = rng.uniform(80, 400, n)
    age = rng.uniform(5, 30, n)
    y = np.exp(6.5 + 0.0003 * hh - 0.01 * age + rng.normal(0, 0.08, n))
    work = pd.DataFrame({"median": y, "households": hh, "building_age": age})
    x = pd.DataFrame({"households": hh, "building_age": age})
    fit = _fit_ols(work, x, model_type="log")
    assert fit is not None
    x1 = pd.DataFrame({"households": [200.0], "building_age": [0.0]})
    x1c = sm.add_constant(x1, has_constant="add").reindex(columns=fit["x_cols"], fill_value=0)
    outputs = [
        _price_intervals(
            fit["model"],
            x1c,
            model_type="log",
            smear=float(fit["smear"]),
            interval_level=level,
        )
        for level in (0.70, 0.80, 0.95)
    ]
    assert [out[0] for out in outputs] == pytest.approx([outputs[0][0]] * 3)
    assert all(out[1] is not None and out[2] is not None for out in outputs)
    widths = [out[2] - out[1] for out in outputs]
    assert widths[0] < widths[1] < widths[2]
    base = dict(addr1="서울특별시", addr2="강남구")
    assert RegionalRegressionPredictRequest(**base).interval_level is None
    assert "interval_level" not in RegionalRegressionRunRequest.model_fields
    for bad in (0.50, 0.90, 1.0):
        with pytest.raises(ValidationError):
            RegionalRegressionPredictRequest(**base, interval_level=bad)


def test_omitted_prediction_interval_matches_explicit_95_without_changing_fit(monkeypatch):
    n = 64
    frame = pd.DataFrame(
        {
            "building_key": [f"b{i}" for i in range(n)],
            "display_name": [f"단지{i}" for i in range(n)],
            "addr1": "서울특별시",
            "addr2": "종로구",
            "addr3": "",
            "addr4": "청운동",
            "median": 800.0 + np.arange(n) * 3.0,
            "match_tier": "A",
            "households": 100.0 + np.arange(n),
            "n_tx": 8,
            "asset_type": "apartment",
        }
    )
    req = RegionalRegressionRunRequest(
        addr1="서울특별시",
        addr2="종로구",
        asset_type="apartment",
        model_type="linear",
        variables=RegionalRegressionVariables(
            households=True,
            max_floor=False,
            building_age=False,
            parking=False,
            structure=False,
            builder=False,
            asset_type_dummy=False,
            assessed_land_price=False,
        ),
    )
    monkeypatch.setattr(engine, "load_danji_frame", lambda conn, request: (frame.copy(), {}))
    before = engine.run_regional_regression(None, req, with_recommendation=False)
    inputs = RegionalRegressionPredictInputs(households=120)
    omitted = engine.predict_regional(
        None,
        RegionalRegressionPredictRequest(**req.model_dump()),
        inputs,
    )
    explicit = engine.predict_regional(
        None,
        RegionalRegressionPredictRequest(**req.model_dump(), interval_level=0.95),
        inputs,
    )
    for key in ("y_hat", "ci_lower", "ci_upper", "pi_lower", "pi_upper", "interval_level"):
        assert omitted[key] == pytest.approx(explicit[key])
    after = engine.run_regional_regression(None, req, with_recommendation=False)
    assert before.r_squared == pytest.approx(after.r_squared)
    assert before.coefficients == after.coefficients


def test_ri_leaf_matches_addr5_for_groups_and_extension():
    ri = "충청북도|청주시|내판리"
    other = "충청북도|청주시|연동면"
    ri_rows = [
        {
            "addr1": "충청북도", "addr2": "청주시", "addr3": "연동면", "addr4": "", "addr5": "내판리",
            "median": 800 + i, "households": 40 + i, "n_tx": 6, "asset_type": "officetel",
            "building_key": f"ri-{i}",
        }
        for i in range(48)
    ]
    other_rows = [
        {
            "addr1": "충청북도", "addr2": "청주시", "addr3": "", "addr4": "연동면", "addr5": "",
            "median": 900 + i, "households": 80 + i, "n_tx": 6, "asset_type": "officetel",
            "building_key": f"myeon-{i}",
        }
        for i in range(24)
    ]
    work = pd.DataFrame(ri_rows + other_rows)
    groups = assign_region_groups(work, [ri, other])
    assert list(groups.iloc[:48]) == [ri] * 48
    assert list(groups.iloc[48:]) == [other] * 24
    req = RegionalRegressionRunRequest(
        addr1="충청북도",
        addr2="청주시",
        asset_type="officetel",
        variables=RegionalRegressionVariables(
            households=True, max_floor=False, building_age=False, parking=False,
            structure=False, builder=False, asset_type_dummy=False, assessed_land_price=False,
        ),
        region_addrs=[ri, other],
        evaluation_region_addrs=[ri],
    )
    result = _extension_comparison(work, req)
    assert result is not None
    assert result.fit_before_n > 0
    assert result.status == "available"
    assert result.evaluation_by_type == {"officetel": result.evaluation_n}


def test_region_dummy_anchor_is_reference_intercept():
    keys = ["충청북도|증평군|증평읍", "충청북도|충주시|연수동"]
    work = pd.DataFrame(
        [
            {"addr1": "충청북도", "addr2": "증평군", "addr3": "", "addr4": "증평읍", "households": 100.0},
            {"addr1": "충청북도", "addr2": "충주시", "addr3": "", "addr4": "연수동", "households": 200.0},
        ]
    )
    groups = assign_region_groups(work, keys)
    assert list(groups) == keys
    work["region_group"] = groups
    v = RegionalRegressionVariables(
        households=True,
        max_floor=False,
        building_age=False,
        parking=False,
        structure=False,
        builder=False,
        asset_type_dummy=False,
        assessed_land_price=False,
    )
    x, labels, warns = _design(work, v, region_levels=keys, region_ref=keys[0])
    assert warns == []
    assert x.loc[0, "region_1"] == 0
    assert x.loc[1, "region_1"] == 1
    assert "연수동" in labels["region_1"]
    assert labels["_region_ref"] == "충청북도 증평군 증평읍"


def test_saturated_fit_is_not_computable():
    n = 24
    work = pd.DataFrame({"median": np.linspace(100, 200, n)})
    x = pd.DataFrame(np.eye(n, n - 1), columns=[f"d{i}" for i in range(n - 1)])
    fit = _fit_ols(work, x, model_type="linear")
    assert fit is not None and fit["computable"] is False
    assert any("잔차 자유도" in note for note in fit["sample_notes"])


def test_holdout_only_structure_stays_in_the_score_and_is_marked():
    train = pd.DataFrame({
        "median": 500 + np.arange(48) * 4,
        "households": 80 + np.arange(48),
        "structure_group": "철근콘크리트",
    })
    hold = pd.DataFrame({
        "median": 700 + np.arange(16) * 4,
        "households": 90 + np.arange(16),
        "structure_group": "벽돌",
    })
    work = pd.concat([train, hold], ignore_index=True)
    v = RegionalRegressionVariables(
        households=True, max_floor=False, building_age=False, parking=False,
        structure=True, builder=False, asset_type_dummy=False,
    )
    support = _category_support(work.iloc[:48], v, region_levels=None, region_ref=None)
    assert support.structure_levels == ("철근콘크리트",)
    x, _labels, _warn = _design(work, v, **support.design_kwargs())
    fit = _fit_ols(
        work, x, model_type="linear", train_idx=work.index[:48], hold_idx=work.index[48:],
        category_support=support,
    )
    assert fit["computable"] is True
    assert fit["hold_mape"] is not None
    assert fit["validation"]["status"] == "partial"
    assert fit["validation"]["reason_code"] == "unseen_category"
    assert "16곳 중 16곳" in fit["validation"]["reason"]
    assert "기준 구조(철근콘크리트)" in fit["validation"]["reason"]


def test_screen_other_matches_the_prediction_allow_list(monkeypatch):
    n = 64
    df = pd.DataFrame({
        "building_key": [f"b{i}" for i in range(n)],
        "display_name": [f"단지{i}" for i in range(n)],
        "median": 800 + np.arange(n) * 3.0,
        "match_tier": "A",
        "households": 100 + np.arange(n),
        "max_floor": 15,
        "building_age": 10,
        "parking_per_household": 1.0,
        "n_tx": 8,
        "asset_type": "apartment",
        "structure_group": ["철근콘크리트"] * n,
        "builder_group": "한화",
    })
    train_idx, hold_idx = _split_hold(df.index)
    df.loc[list(train_idx[:4]), "structure_group"] = "특수구조"
    df.loc[list(hold_idx[:2]), "structure_group"] = "특수구조"
    req = RegionalRegressionRunRequest(
        addr1="서울특별시", addr2="종로구", asset_type="apartment", model_type="linear",
        variables=RegionalRegressionVariables(
            households=True, max_floor=False, building_age=False, parking=False,
            structure=True, builder=False, asset_type_dummy=False,
        ),
    )
    monkeypatch.setattr(engine, "load_danji_frame", lambda conn, request: (df.copy(), {}))
    result = engine.run_regional_regression(None, req, with_recommendation=False)
    assert "기타" in result.predict_options["structure_group"]
    assert "특수구조" not in result.predict_options["structure_group"]
    assert all(c.name != "struct_특수구조" for c in result.coefficients)
    assert any(c.name == "struct_기타" for c in result.coefficients)
    predicted = engine.predict_regional(None, req, RegionalRegressionPredictInputs(
        households=120, structure_group="기타"))
    assert predicted["y_hat"] > 0
    try:
        engine.predict_regional(None, req, RegionalRegressionPredictInputs(
            households=120, structure_group="특수구조"))
        raised = False
    except ValueError as exc:
        raised = True
        assert "구조" in str(exc)
    assert raised
    validation = next(metric.validation for metric in result.analysis.metrics if metric.role != "training")
    assert validation.status == "partial"
    assert "기타" in validation.reason




BLANKS = ["", None, "NaN", "(null)"]


def _only(**on) -> RegionalRegressionVariables:
    flags = dict(
        households=True, max_floor=False, building_age=False, parking=False,
        structure=False, builder=False, asset_type_dummy=False, assessed_land_price=False,
    )
    flags.update(on)
    return RegionalRegressionVariables(**flags)


@pytest.mark.parametrize("with_other", [True, False])
@pytest.mark.parametrize("flag, column, prefix, levels_arg, ref_arg", [
    ("structure", "structure_group", "struct", "struct_levels", "struct_ref"),
    ("builder", "builder_group", "builder", "builder_levels", "builder_ref"),
])
def test_design_with_levels_sends_blanks_to_misang(flag, column, prefix, levels_arg, ref_arg, with_other):
    values = ["가"] * 8 + ["나"] * 6 + BLANKS + ["희소"]
    work = pd.DataFrame({"households": [100.0] * len(values), column: values})
    levels = ["가", "나", "미상"] + (["기타"] if with_other else [])
    x, _labels, _warn = _design(work, _only(**{flag: True}), **{levels_arg: levels, ref_arg: "가"})
    assert x[f"{prefix}_미상"].tolist() == [0.0] * 14 + [1.0] * 4 + [0.0]
    if with_other:
        assert x[f"{prefix}_기타"].tolist() == [0.0] * 18 + [1.0]
    else:
        assert f"{prefix}_기타" not in x.columns


def _blank_category_frame(column: str, *, with_other: bool) -> pd.DataFrame:
    """미상 단지는 기준보다 300 비싸고, 다른 범주는 100 싸다."""
    n = 160
    rng = np.random.default_rng(7)
    group = np.array(["가"] * 70 + ["나"] * 40 + ["빈칸"] * 40 + ["희소"] * 10)
    if not with_other:
        group[group == "희소"] = "가"
    rng.shuffle(group)
    households = rng.uniform(100, 900, n)
    effect = {"가": 0.0, "나": -100.0, "빈칸": 300.0, "희소": 50.0}
    blank_at = np.cumsum(group == "빈칸")
    rare_at = np.cumsum(group == "희소")
    values = [
        BLANKS[blank_at[i] % 4] if g == "빈칸" else (f"희소{rare_at[i]}" if g == "희소" else g)
        for i, g in enumerate(group)
    ]
    frame = pd.DataFrame({
        "building_key": [f"b{i:03d}" for i in range(n)],
        "display_name": [f"단지{i}" for i in range(n)],
        "median": 1000 + households * 0.5 + np.array([effect[g] for g in group]) + rng.normal(0, 3, n),
        "match_tier": "A",
        "households": households,
        "max_floor": 15,
        "building_age": 10,
        "parking_per_household": 1.0,
        "n_tx": 8,
        "asset_type": "apartment",
        "structure_group": "철근콘크리트",
        "builder_group": "한화",
    })
    frame[column] = pd.Series(values, dtype=object)
    return frame


CATEGORY_CASES = [("structure", "structure_group", "struct"), ("builder", "builder_group", "builder")]


def _category_request(flag: str, **kwargs) -> RegionalRegressionRunRequest:
    return RegionalRegressionRunRequest(
        addr1="서울특별시", addr2="종로구", asset_type="apartment", model_type="linear",
        variables=_only(**{flag: True}), **kwargs,
    )


@pytest.mark.parametrize("with_other", [True, False])
@pytest.mark.parametrize("flag, column, prefix", CATEGORY_CASES)
def test_run_estimates_misang_apart_from_reference_and_other(monkeypatch, flag, column, prefix, with_other):
    df = _blank_category_frame(column, with_other=with_other)
    monkeypatch.setattr(engine, "load_danji_frame", lambda conn, request: (df.copy(), {}))
    seen = []
    original = engine._fit_ols

    def spy(work, x, **kwargs):
        seen.append((work, x, kwargs["train_idx"]))
        return original(work, x, **kwargs)

    monkeypatch.setattr(engine, "_fit_ols", spy)
    result = engine.run_regional_regression(None, _category_request(flag), with_recommendation=False)
    coefs = {c.name: c.coef for c in result.coefficients}
    assert coefs[f"{prefix}_미상"] == pytest.approx(300, abs=5)
    assert coefs[f"{prefix}_나"] == pytest.approx(-100, abs=5)
    assert result.reference_categories[column] == "가"
    work, x, train_idx = seen[0]
    train = work.loc[train_idx, column]
    blank = train.isna() | train.isin(["", "NaN", "(null)"])
    assert int(x.loc[train_idx, f"{prefix}_미상"].sum()) == int(blank.sum()) > 0
    if with_other:
        rare = train.fillna("").str.startswith("희소")
        assert int(x.loc[train_idx, f"{prefix}_기타"].sum()) == int(rare.sum()) > 0
    else:
        assert f"{prefix}_기타" not in x.columns


@pytest.mark.parametrize("flag, column, prefix", CATEGORY_CASES)
def test_predict_misang_adds_its_own_coefficient(monkeypatch, flag, column, prefix):
    df = _blank_category_frame(column, with_other=False)
    monkeypatch.setattr(engine, "load_danji_frame", lambda conn, request: (df.copy(), {}))
    req = _category_request(flag)
    unknown = engine.predict_regional(None, req, RegionalRegressionPredictInputs(households=300, **{column: "미상"}))
    base = engine.predict_regional(None, req, RegionalRegressionPredictInputs(households=300, **{column: "가"}))
    used = {c["name"]: c for c in unknown["contributions"]}[f"{prefix}_미상"]
    assert used["value"] == 1.0
    assert unknown["y_hat"] - base["y_hat"] == pytest.approx(used["coef"], abs=0.11)
    assert used["coef"] == pytest.approx(300, abs=5)


@pytest.mark.parametrize("flag, column, prefix", CATEGORY_CASES)
def test_drop_mode_equals_fit_without_blank_rows(monkeypatch, flag, column, prefix):
    df = _blank_category_frame(column, with_other=True)
    known = df.loc[df[column].notna() & ~df[column].isin(["", "NaN", "(null)"])]
    req = _category_request(flag, categorical_missing="drop")
    monkeypatch.setattr(engine, "load_danji_frame", lambda conn, request: (df.copy(), {}))
    dropped = engine.run_regional_regression(None, req, with_recommendation=False)
    monkeypatch.setattr(engine, "load_danji_frame", lambda conn, request: (known.copy(), {}))
    without = engine.run_regional_regression(None, req, with_recommendation=False)
    assert dropped.n_excluded_missing == 40
    assert all(c.name != f"{prefix}_미상" for c in dropped.coefficients)
    assert dropped.n == without.n
    assert dropped.coefficients == without.coefficients
    assert dropped.hold_mape == without.hold_mape


@pytest.mark.parametrize("with_other, treatment", [(True, "'기타'"), (False, "기준 구조(가)")])
def test_holdout_only_misang_keeps_fallback_and_notice(with_other, treatment):
    train_groups = ["가"] * 40 + (["나"] * 5 + ["희소"] * 3 if with_other else ["나"] * 8)
    groups = train_groups + BLANKS * 2
    n_train = len(train_groups)
    work = pd.DataFrame({
        "median": 500 + np.arange(len(groups)) * 4.0,
        "households": 80.0 + (np.arange(len(groups)) * 7) % 31,
        "structure_group": pd.Series(groups, dtype=object),
    })
    v = _only(structure=True)
    support = _category_support(work.iloc[:n_train], v, region_levels=None, region_ref=None)
    assert "미상" not in support.structure_levels
    x, _labels, _warn = _design(work, v, **support.design_kwargs())
    assert "struct_미상" not in x.columns
    hold = x.iloc[n_train:]
    assert hold["struct_나"].sum() == 0
    if with_other:
        assert hold["struct_기타"].tolist() == [1.0] * 8
    fit = _fit_ols(
        work, x, model_type="linear", train_idx=work.index[:n_train], hold_idx=work.index[n_train:],
        category_support=support,
    )
    assert fit["validation"]["status"] == "partial"
    assert "8곳 중 8곳" in fit["validation"]["reason"]
    assert treatment in fit["validation"]["reason"]


def _run_with_blanks(monkeypatch, *, train_blanks=0, hold_blanks=0, missing="keep_unknown", **on):
    df = _blank_category_frame("structure_group", with_other=False)
    df["structure_group"] = np.where(np.arange(len(df)) % 3 == 0, "나", "가")
    df["builder_group"] = df["structure_group"]
    train_idx, hold_idx = _split_hold(df.index)
    blank = list(train_idx[:train_blanks]) + list(hold_idx[:hold_blanks])
    df.loc[blank, ["structure_group", "builder_group"]] = None
    monkeypatch.setattr(engine, "load_danji_frame", lambda conn, request: (df.copy(), {}))
    req = RegionalRegressionRunRequest(
        addr1="서울특별시", addr2="종로구", asset_type="apartment", model_type="linear",
        variables=_only(**on), categorical_missing=missing,
    )
    result = engine.run_regional_regression(None, req, with_recommendation=False)
    assert result.coefficients
    return [w for w in result.warnings if w.startswith("미상 범주가 적습니다")]


@pytest.mark.parametrize("on, names", [
    ({"structure": True}, "구조 1곳"),
    ({"builder": True}, "시공사 1곳"),
    ({"structure": True, "builder": True}, "구조 1곳, 시공사 1곳"),
])
def test_rare_misang_in_training_is_announced(monkeypatch, on, names):
    assert _run_with_blanks(monkeypatch, train_blanks=1, hold_blanks=3, **on) == [
        f"미상 범주가 적습니다 ({names}). 그 계수는 불안정할 수 있습니다."
    ]


@pytest.mark.parametrize("case", [
    dict(train_blanks=5, structure=True, builder=True),
    dict(hold_blanks=1, structure=True, builder=True),
    dict(train_blanks=1, missing="drop", structure=True, builder=True),
    dict(train_blanks=1),
])
def test_rare_misang_notice_stays_silent(monkeypatch, case):
    assert _run_with_blanks(monkeypatch, **case) == []
