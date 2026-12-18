"""집합상가·공장 cluster OLS 회귀 + 예측."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import statsmodels.api as sm

from app.collective.regression.engine import (
    _add_contract_period_columns,
    _add_floor_columns,
    _duan_smearing,
    _floor_row_for_predict,
    restrict_sparse_training_rows,
    _sanitize_key,
    count_significant_coefficients,
    _build_model_comparison,
    fit_model_price_metrics,
    resolve_product_floor_mode,
    row_max_floors,
    _set_floor_reference_option,
)
from app.regression_missing import (
    UNKNOWN,
    categorical_dummies,
    normalize_categories,
    rare_unknown_warning,
)
from app.collective.regression.presentation import enrich_regression_response
from app.collective.schemas import ContinuousRange
from app.collective_commercial.schemas import (
    CommercialModelCandidate,
    CommercialPredictOptions,
    CommercialRegressionPredictInputs,
    CommercialRegressionRequest,
    CommercialRegressionResponse,
    CommercialRegressionSpec,
    RegressionCoeff,
)


@dataclass
class CommercialRegressionDesignMeta:
    floor_mode: str = "relative"
    max_floor: float | None = None
    floor_dummy_cols: list[str] = field(default_factory=list)
    floor_reference_code: str | None = None
    floor_trained_codes: list[str] = field(default_factory=list)
    continuous_ranges: dict[str, tuple[float, float]] = field(default_factory=dict)
    column_labels: dict[str, str] = field(default_factory=dict)
    zone_categories: list[str] = field(default_factory=list)
    zone_reference: str | None = None
    building_use_categories: list[str] = field(default_factory=list)
    building_use_reference: str | None = None
    road_width_categories: list[str] = field(default_factory=list)
    road_width_reference: str | None = None
    cluster_counts: dict[str, int] = field(default_factory=dict)
    cluster_labels: dict[str, str] = field(default_factory=dict)
    cluster_reference_key: str | None = None
    cluster_fe_map: dict[str, str] = field(default_factory=dict)
    time_reference: str | None = None
    time_periods: list[str] = field(default_factory=list)


MIN_CLUSTER_FE_GROUP = 5


def _add_cat_dummies(
    work: pd.DataFrame,
    col: str,
    prefix: str,
    label_fn,
) -> tuple[pd.DataFrame, dict[str, str], list[str], str | None]:
    """범주 더미. 빈 값은 「미상」 범주로 따로 두고 기준이 되지 않는다.

    기준 범주는 이름순 첫 실제 범주(기존 규칙 유지). 반환 범주 목록은 실제 범주만이라
    예측 선택지에 「미상」이 나오지 않는다.
    """
    if col not in work.columns:
        return pd.DataFrame(index=work.index), {}, [], None
    series = normalize_categories(work[col])
    cats = sorted(c for c in series.unique() if c != UNKNOWN)
    if len(cats) < 2:
        # 실제 범주가 하나뿐이면 전처럼 변수를 뺀다(빈칸 더미는 도로 조건이 아니라 신고 차이를 잡는다).
        return pd.DataFrame(index=work.index), {}, [], None
    dummies, _levels, _ref = categorical_dummies(series, prefix, reference=cats[0])
    if dummies.empty:
        return pd.DataFrame(index=work.index), {}, [], None
    labels = {c: label_fn(c) for c in dummies.columns}
    return dummies, labels, cats, cats[0]


_UNKNOWN_COL_PREFIXES = ("zone_", "use_", "roadw_")


def _drop_redundant_unknown_columns(X: pd.DataFrame, y: pd.Series) -> tuple[pd.DataFrame, list[str]]:
    """「미상」 더미가 다른 열로 완전히 설명되면(넣어도 rank가 안 늘면) 그 열만 뺀다.

    적합에 실제로 쓰이는 행(X·y가 모두 유한한 행)에서 잰다. 그렇지 않으면 예측점이 식별되지 않는다.
    """
    unknown = [c for c in X.columns if c.startswith(_UNKNOWN_COL_PREFIXES) and c.endswith(f"_{UNKNOWN}")]
    if not unknown:
        return X, []
    ok = np.isfinite(X.to_numpy(dtype=float)).all(axis=1) & np.isfinite(y.to_numpy(dtype=float))
    if not ok.any():
        return X, []
    redundant: list[str] = []
    keep = [c for c in X.columns]
    for col in unknown:
        rest = [c for c in keep if c != col]
        base = np.column_stack([np.ones(int(ok.sum())), X.loc[ok, rest].to_numpy(dtype=float)])
        if np.linalg.matrix_rank(base) == np.linalg.matrix_rank(
            np.column_stack([np.ones(int(ok.sum())), X.loc[ok, keep].to_numpy(dtype=float)])
        ):
            redundant.append(col)
            keep = rest
    if not redundant:
        return X, []
    return X[keep], redundant


def _continuous_range(work: pd.DataFrame, col: str) -> tuple[float, float] | None:
    if col not in work.columns or not work[col].notna().any():
        return None
    s = work[col].astype(float)
    return float(s.min()), float(s.max())


def _prepare_work(df: pd.DataFrame, req: CommercialRegressionRequest) -> tuple[pd.DataFrame, list[str]]:
    warnings: list[str] = []
    work = df.copy()
    if "transaction_id" in work.columns:
        work = work.sort_values("transaction_id", kind="stable").reset_index(drop=True)
    mask = work["building_age"].isna() & work["building_year"].notna() & work["contract_year"].notna()
    work.loc[mask, "building_age"] = (
        work.loc[mask, "contract_year"].astype(float) - work.loc[mask, "building_year"].astype(float)
    )
    work = work.dropna(subset=["price"])
    if req.variables.assessed_land_price:
        if "assessed_land_price" not in work.columns:
            work["assessed_land_price"] = np.nan
        price = pd.to_numeric(work["assessed_land_price"], errors="coerce")
        keep = price > 0
        n_drop = int((~keep).sum())
        work = work.loc[keep].copy()
        if not work.empty:
            work["assessed_land_price"] = price.loc[keep].astype(float)
        if n_drop:
            warnings.append(f"개별공시지가 결측 {n_drop}건 제외")
    if req.exclude_outliers_iqr and len(work) >= 4:
        up = work["unit_price"].astype(float)
        q1, q3 = up.quantile(0.25), up.quantile(0.75)
        iqr = q3 - q1
        mult = req.outlier_iqr_multiplier
        lo, hi = q1 - mult * iqr, q3 + mult * iqr
        work = work[(up >= lo) & (up <= hi)]
    return work, warnings


def _build_design_matrix(
    work: pd.DataFrame,
    req: CommercialRegressionRequest,
    *,
    is_shop: bool,
    cohort_mode: bool = False,
    cluster_display_labels: dict[str, str] | None = None,
) -> tuple[pd.Series, pd.DataFrame, dict[str, str], CommercialRegressionDesignMeta, list[str]]:
    warnings: list[str] = []
    asset_type = "collective_shop" if is_shop else "collective_factory"
    meta = CommercialRegressionDesignMeta(
        floor_mode=resolve_product_floor_mode(asset_type, req.variables.floor_mode)
    )
    labels: dict[str, str] = {"const": "절편"}
    parts: list[pd.DataFrame] = []

    display_labels = cluster_display_labels or {}
    use_cluster = (
        cohort_mode
        and "cluster_key" in work.columns
        and work["cluster_key"].astype(str).nunique() > 1
    )
    cluster_names = {
        str(key): display_labels.get(str(key), str(key)[:12])
        for key in (work["cluster_key"].astype(str).unique() if use_cluster else [])
    }
    work, drop_notes = restrict_sparse_training_rows(
        work,
        group_col="cluster_key" if use_cluster else None,
        group_label="cluster FE",
        labels=cluster_names,
        use_period=bool(getattr(req.variables, "contract_period", False)),
    )
    warnings.extend(drop_notes)
    if "cluster_key" in work.columns:
        for ck, cnt in work.groupby("cluster_key").size().items():
            meta.cluster_counts[str(ck)] = int(cnt)
            meta.cluster_labels[str(ck)] = display_labels.get(str(ck), str(ck))

    if cohort_mode and "cluster_key" in work.columns and work["cluster_key"].nunique() > 1:
        keys = work["cluster_key"].astype(str)
        ref = str(work.groupby("cluster_key").size().idxmax())
        meta.cluster_reference_key = ref
        ref_name = meta.cluster_labels.get(ref, ref[:12])
        warnings.append(f"cluster FE 기준: {ref_name} (거래 최다)")
        for ck in sorted(keys.unique()):
            if ck == ref:
                continue
            cnt = meta.cluster_counts.get(ck, 0)
            ck_name = meta.cluster_labels.get(ck, ck[:12])
            if cnt < MIN_CLUSTER_FE_GROUP:
                warnings.append(f"cluster FE 제외 — {ck_name} n={cnt} (최소 {MIN_CLUSTER_FE_GROUP}건)")
                continue
            col = _sanitize_key(ck, "clu")
            work[col] = (keys == ck).astype(float)
            parts.append(work[[col]])
            labels[col] = f"cluster {ck_name}"
            meta.cluster_fe_map[ck] = col

    if req.variables.assessed_land_price and "assessed_land_price" in work.columns and work["assessed_land_price"].notna().any():
        parts.append(work[["assessed_land_price"]].astype(float))
        labels["assessed_land_price"] = "개별공시지가 (원/㎡)"
        rng = _continuous_range(work, "assessed_land_price")
        if rng:
            meta.continuous_ranges["assessed_land_price"] = rng

    if req.variables.gross_area:
        parts.append(work[["gross_area"]].astype(float))
        labels["gross_area"] = "연면적"
        rng = _continuous_range(work, "gross_area")
        if rng:
            meta.continuous_ranges["gross_area"] = rng

    if req.variables.building_age and work["building_age"].notna().any():
        parts.append(work[["building_age"]].astype(float))
        labels["building_age"] = "연식"
        rng = _continuous_range(work, "building_age")
        if rng:
            meta.continuous_ranges["building_age"] = rng

    if req.variables.road_code and not is_shop and work["road_code"].notna().any():
        parts.append(work[["road_code"]].astype(float))
        labels["road_code"] = "도로폭(m)"
        rng = _continuous_range(work, "road_code")
        if rng:
            meta.continuous_ranges["road_code"] = rng

    floor_dummy_cols: list[str] = []
    floor_reference_code: str | None = None
    floor_trained_codes: list[str] = []
    if req.variables.floor and work["floor"].notna().any():
        maxes = row_max_floors(work)
        meta.max_floor = float(maxes.max()) if maxes.notna().any() else None
        floor_part, floor_labels, floor_dummy_cols, floor_reference_code, floor_trained_codes = _add_floor_columns(
            work, meta.floor_mode, max_floor=meta.max_floor
        )
        if not floor_part.empty:
            parts.append(floor_part)
            labels.update(floor_labels)
        rng = _continuous_range(work, "floor")
        if rng:
            meta.continuous_ranges["floor"] = rng

    if getattr(req.variables, "contract_period", False):
        period_part, period_labels, time_ref = _add_contract_period_columns(work)
        meta.time_reference = time_ref
        if time_ref:
            meta.time_periods = sorted([time_ref, *[col.removeprefix("time_") for col in period_part.columns]])
        if not period_part.empty:
            parts.append(period_part)
            labels.update(period_labels)

    unknown_cols: list[tuple[str, str]] = []
    if req.variables.zone_type:
        zone_part, zone_labels, zone_cats, zone_ref = _add_cat_dummies(
            work, "zone_type", "zone", lambda c: f"용도지역 {c.replace('zone_', '')} (기준 대비)"
        )
        if not zone_part.empty:
            parts.append(zone_part)
            labels.update(zone_labels)
            meta.zone_categories = zone_cats
            meta.zone_reference = zone_ref
            unknown_cols.append(("zone_type", "용도지역"))

    if req.variables.building_use:
        use_part, use_labels, use_cats, use_ref = _add_cat_dummies(
            work, "building_use", "use", lambda c: f"건축물용도 {c.replace('use_', '')} (기준 대비)"
        )
        if not use_part.empty:
            parts.append(use_part)
            labels.update(use_labels)
            meta.building_use_categories = use_cats
            meta.building_use_reference = use_ref
            unknown_cols.append(("building_use", "건축물용도"))

    if req.variables.road_width and is_shop:
        rw_part, rw_labels, rw_cats, rw_ref = _add_cat_dummies(
            work,
            "road_width_label",
            "roadw",
            lambda c: f"도로폭 {c.replace('roadw_', '')} (기준 대비)",
        )
        if not rw_part.empty:
            parts.append(rw_part)
            labels.update(rw_labels)
            meta.road_width_categories = rw_cats
            meta.road_width_reference = rw_ref
            unknown_cols.append(("road_width_label", "도로조건"))

    rare_note = rare_unknown_warning(work, unknown_cols, unit="건")
    if rare_note:
        warnings.append(rare_note)

    meta.column_labels = labels
    meta.floor_dummy_cols = floor_dummy_cols
    meta.floor_reference_code = floor_reference_code
    meta.floor_trained_codes = floor_trained_codes

    if not parts:
        empty_x = pd.DataFrame(index=work.index)
        return work["price"].astype(float), empty_x, labels, meta, warnings

    X = pd.concat(parts, axis=1).astype(float)
    y = work["price"].astype(float)
    return y, X, labels, meta, warnings


def _meta_to_predict_options(
    meta: CommercialRegressionDesignMeta,
    req: CommercialRegressionRequest,
) -> CommercialPredictOptions:
    opts = CommercialPredictOptions(floor_mode=meta.floor_mode, max_floor=meta.max_floor)
    opts.contract_periods = meta.time_periods
    opts.contract_period_reference = meta.time_reference

    if req.variables.gross_area and "gross_area" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["gross_area"]
        opts.gross_area = ContinuousRange(name="gross_area", min=lo, max=hi)
    if req.variables.building_age and "building_age" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["building_age"]
        opts.building_age = ContinuousRange(name="building_age", min=lo, max=hi)
    if req.variables.floor and "floor" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["floor"]
        opts.floor = ContinuousRange(name="floor", min=lo, max=hi)
    if req.variables.road_code and "road_code" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["road_code"]
        opts.road_code = ContinuousRange(name="road_code", min=lo, max=hi)
    if req.variables.assessed_land_price and "assessed_land_price" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["assessed_land_price"]
        opts.assessed_land_price = ContinuousRange(name="assessed_land_price", min=lo, max=hi)

    if req.variables.zone_type and meta.zone_categories:
        opts.zone_types = meta.zone_categories
        opts.zone_type_reference = meta.zone_reference
    if req.variables.building_use and meta.building_use_categories:
        opts.building_uses = meta.building_use_categories
        opts.building_use_reference = meta.building_use_reference
    if req.variables.road_width and meta.road_width_categories:
        opts.road_width_labels = meta.road_width_categories
        opts.road_width_reference = meta.road_width_reference
    _set_floor_reference_option(opts, meta)

    return opts


def _extrapolation_warnings(
    meta: CommercialRegressionDesignMeta,
    inputs: CommercialRegressionPredictInputs,
) -> list[str]:
    warns: list[str] = []
    labels = {
        "gross_area": "연면적",
        "building_age": "연식",
        "floor": "층",
        "road_code": "도로폭(m)",
        "assessed_land_price": "개별공시지가(원/㎡)",
    }
    for key, val in [
        ("gross_area", inputs.gross_area),
        ("building_age", inputs.building_age),
        ("floor", inputs.floor),
        ("road_code", inputs.road_code),
        ("assessed_land_price", inputs.assessed_land_price),
    ]:
        if val is None or key not in meta.continuous_ranges:
            continue
        lo, hi = meta.continuous_ranges[key]
        label = labels.get(key, key)
        if val < lo:
            warns.append(f"{label}={val} — 표본 하한({lo}) 미만 (외삽)")
        if val > hi:
            warns.append(f"{label}={val} — 표본 상한({hi}) 초과 (외삽)")
    return warns


def _cat_predict_col(prefix: str, value: str | None, reference: str | None) -> str | None:
    if value is None or reference is None:
        return None
    val = str(value).strip()
    if not val or val == reference:
        return None
    return f"{prefix}_{val}"


def _inputs_to_x_row(
    X: pd.DataFrame,
    meta: CommercialRegressionDesignMeta,
    req: CommercialRegressionRequest,
    inputs: CommercialRegressionPredictInputs,
    *,
    cluster_key: str | None = None,
) -> pd.Series:
    for name, allowed, label in (("zone_type", meta.zone_categories, "용도지역"),
            ("building_use", meta.building_use_categories, "건축물용도"),
            ("road_width_label", meta.road_width_categories, "도로조건")):
        value = getattr(inputs, name)
        if allowed and value is not None and str(value).strip() not in allowed:
            raise ValueError(f"모형에 포함된 {label} 값을 선택해 주세요.")
    if (cluster_key and meta.cluster_reference_key and cluster_key != meta.cluster_reference_key
            and cluster_key not in meta.cluster_fe_map):
        raise ValueError("모형에 포함된 도로를 선택해 주세요.")
    row = {c: 0.0 for c in X.columns}
    for name in ("gross_area", "building_age", "floor", "road_code"):
        if name not in X.columns or name not in meta.continuous_ranges:
            continue
        value = getattr(inputs, name)
        if value is None or not np.isfinite(value):
            raise ValueError(f"{meta.column_labels.get(name, name)} 값을 입력해 주세요.")
        if name == "gross_area" and value <= 0:
            raise ValueError("연면적은 0보다 커야 합니다.")
    if meta.time_reference:
        period = inputs.contract_period or meta.time_reference
        if period not in meta.time_periods:
            raise ValueError("모형에 포함된 거래시점을 선택해 주세요.")
        if period != meta.time_reference:
            row[f"time_{period}"] = 1.0
    if req.variables.gross_area and inputs.gross_area is not None:
        row["gross_area"] = float(inputs.gross_area)
    if req.variables.building_age and inputs.building_age is not None:
        row["building_age"] = float(inputs.building_age)
    if req.variables.road_code and inputs.road_code is not None:
        row["road_code"] = float(inputs.road_code)
    if "assessed_land_price" in X.columns and req.variables.assessed_land_price:
        if inputs.assessed_land_price is None or float(inputs.assessed_land_price) <= 0:
            raise ValueError("개별공시지가(원/㎡)를 입력해 주세요.")
        row["assessed_land_price"] = float(inputs.assessed_land_price)

    if req.variables.floor and (meta.floor_dummy_cols or meta.floor_trained_codes):
        mx = float(meta.max_floor or inputs.floor or 1)
        floor_vals = _floor_row_for_predict(
            inputs.floor, meta.floor_mode, mx, meta.floor_dummy_cols,
            reference_code=meta.floor_reference_code, trained_codes=meta.floor_trained_codes,
        )
        for c, v in floor_vals.items():
            if c in row:
                row[c] = v

    zone_col = _cat_predict_col("zone", inputs.zone_type, meta.zone_reference)
    if zone_col and zone_col in row:
        row[zone_col] = 1.0

    use_col = _cat_predict_col("use", inputs.building_use, meta.building_use_reference)
    if use_col and use_col in row:
        row[use_col] = 1.0

    rw_col = _cat_predict_col("roadw", inputs.road_width_label, meta.road_width_reference)
    if rw_col and rw_col in row:
        row[rw_col] = 1.0

    if cluster_key and cluster_key != meta.cluster_reference_key:
        fe_col = meta.cluster_fe_map.get(cluster_key)
        if fe_col and fe_col in row:
            row[fe_col] = 1.0

    return pd.Series(row, index=X.columns)


def _run_regression_core(
    df: pd.DataFrame,
    req: CommercialRegressionRequest,
    *,
    is_shop: bool,
    cohort_mode: bool = False,
    cluster_display_labels: dict[str, str] | None = None,
) -> tuple[sm.regression.linear_model.RegressionResultsWrapper | None, pd.DataFrame, CommercialRegressionDesignMeta, CommercialRegressionResponse]:
    # 집합상가·집합공장 대표필지 공시지가가 없다. 요청에 켜져 있어도 쓰지 않는다.
    req = req.model_copy(
        update={"variables": req.variables.model_copy(update={"assessed_land_price": False})}
    )
    if df.empty:
        resp = CommercialRegressionResponse(
            cluster_key="",
            display_label="",
            n=0,
            warnings=["거래 표본 없음"],
        )
        return None, pd.DataFrame(), CommercialRegressionDesignMeta(), resp

    work, prep_warnings = _prepare_work(df, req)
    n = len(work)
    if n < 5:
        resp = CommercialRegressionResponse(
            cluster_key="",
            display_label="",
            n=n,
            warnings=[*prep_warnings, f"n={n} — 회귀 최소 표본 부족"],
        )
        return None, pd.DataFrame(), CommercialRegressionDesignMeta(), resp

    y, X, labels, meta, base_warnings = _build_design_matrix(
        work,
        req,
        is_shop=is_shop,
        cohort_mode=cohort_mode,
        cluster_display_labels=cluster_display_labels,
    )
    if X.empty:
        resp = CommercialRegressionResponse(
            cluster_key="",
            display_label="",
            n=n,
            warnings=[*prep_warnings, *base_warnings, "선택 변수 없음"],
        )
        return None, pd.DataFrame(), meta, resp

    warnings = [*prep_warnings, *base_warnings]
    model_type = req.model_type
    if model_type == "log" and (y <= 0).any():
        warnings.append("price≤0 거래가 있어 선형모델로 대체")
        model_type = "linear"
    y_fit = np.log(y) if model_type == "log" else y
    X, dropped_unknown = _drop_redundant_unknown_columns(X, y_fit)
    if dropped_unknown:
        warnings.append("「미상」 열이 다른 열로 모두 설명돼 식에서 뺐습니다: " + ", ".join(dropped_unknown))
    X_const = sm.add_constant(X, has_constant="add")
    try:
        model = sm.OLS(y_fit, X_const, missing="drop").fit()
    except Exception as exc:
        resp = CommercialRegressionResponse(
            cluster_key="",
            display_label="",
            n=n,
            warnings=warnings + [f"회귀 실패: {exc}"],
        )
        return None, X, meta, resp

    from app.regression_sample_judge import blank_unidentified_effects, judge_exog, sample_notes

    verdict = judge_exog(model.model.exog)
    notes = sample_notes(verdict)
    if verdict.tier == "blocked":
        resp = CommercialRegressionResponse(
            cluster_key="",
            display_label="",
            n=int(model.nobs),
            warnings=warnings + notes,
        )
        return None, X, meta, resp
    warnings.extend(notes)

    metrics = fit_model_price_metrics(y, X_const, model, model_type)

    coefs: list[RegressionCoeff] = []
    for name in X_const.columns:
        if name not in model.params.index:
            continue
        coefs.append(
            RegressionCoeff(
                name=name,
                label=labels.get(name, name),
                coef=float(model.params[name]),
                se=float(model.bse[name]) if name in model.bse.index else None,
                t=float(model.tvalues[name]) if name in model.tvalues.index else None,
                p=float(model.pvalues[name]) if name in model.pvalues.index else None,
            )
        )

    equation, enriched, price_adj = enrich_regression_response(
        coefs,
        model_type=model_type,
        price_adj_r_squared=metrics.get("price_adj_r_squared"),
    )
    enriched = blank_unidentified_effects(enriched, model.model.exog, list(model.params.index))
    coefs = [RegressionCoeff(**row) for row in enriched]
    sig_count = count_significant_coefficients(coefs)

    predict_options = _meta_to_predict_options(meta, req)
    comparison = _build_model_comparison(y, X_const)
    from app.regression_contracts import build_analysis_context
    resp = CommercialRegressionResponse(
        analysis=build_analysis_context(request=req, rows=work.loc[model.model.data.row_labels], coefficients=coefs,
            sample_steps=[dict(label="조회 조건에 맞는 입력 거래", n=len(df), excluded=0),
                dict(label="기본 값·이상치 확인 후", n=len(work), excluded=len(df)-len(work)),
                dict(label="변수 자료 확인 후 적합", n=int(model.nobs), excluded=len(work)-int(model.nobs))],
            reference_categories={"용도지역": meta.zone_reference, "건축물 용도": meta.building_use_reference,
                "도로조건": meta.road_width_reference, "거래시점": meta.time_reference,
                "도로": meta.cluster_labels.get(meta.cluster_reference_key)},
            observation_unit="transaction", target="price", target_unit="만원", response_scale=model_type,
            fit_n=int(model.nobs), exog=model.model.exog, source_n=len(df), metrics=[
                dict(key="mape", role="training", scale="price", value=metrics["in_sample_mape"], n=int(model.nobs), method="in_sample"),
                dict(key="mape", role="selection_validation", scale="price", value=metrics["cv_mape"],
                    n=int(model.nobs) if metrics["cv_mape"] is not None else None, method="random_kfold_5",
                    reason=metrics["cv_diagnostics"].get("reason"), validation=metrics["cv_diagnostics"]),
            ]),
        cluster_key="",
        display_label="",
        n=int(model.nobs),
        model_type=model_type,
        r_squared=float(model.rsquared) if model.rsquared is not None else None,
        adj_r_squared=float(model.rsquared_adj) if model.rsquared_adj is not None else None,
        price_adj_r_squared=price_adj,
        mape=metrics.get("mape"),
        in_sample_mape=metrics.get("in_sample_mape"),
        cv_mape=metrics.get("cv_mape"),
        metric_basis=metrics["metric_basis"],
        f_p_value=float(model.f_pvalue) if model.f_pvalue is not None else None,
        significant_count=sig_count,
        equation=equation,
        coefficients=coefs,
        warnings=warnings,
        predict_options=predict_options,
        model_comparison=comparison,
        time_reference=meta.time_reference,
    )
    from app.regression_contracts import grouped_sample_details
    resp.analysis.sample_groups = grouped_sample_details(df, work.loc[model.model.data.row_labels],
        key="cluster_key", labels=meta.cluster_labels, reference=meta.cluster_reference_key,
        effects=meta.cluster_fe_map)
    return model, X, meta, resp


_COMMERCIAL_SEARCH_FLAGS = (
    "gross_area",
    "land_area",
    "building_age",
    "floor",
    "zone_type",
    "building_use",
    "road_width",
    "road_code",
    "addr4",
    "contract_period",
)


def commercial_recommendation_pool(*, is_shop: bool) -> list[str]:
    """화면에서 켜고 끌 수 있는 변수. 체크 상태와 무관하다."""
    fields = ["gross_area", "building_age", "floor", "zone_type", "building_use", "contract_period"]
    fields.append("road_width" if is_shop else "road_code")
    return fields


def suggest_commercial_regression(
    df: pd.DataFrame,
    req: CommercialRegressionRequest,
    *,
    is_shop: bool,
    cohort_mode: bool = False,
    cluster_display_labels: dict[str, str] | None = None,
) -> list[CommercialModelCandidate]:
    from app.collective.regression.recommend import search_block_models

    pool = commercial_recommendation_pool(is_shop=is_shop)
    work, _prep_warnings = _prepare_work(df, req.model_copy(
        update={"variables": req.variables.model_copy(update={"assessed_land_price": False})}
    ))
    if len(work) < 5:
        return []

    def build_xy(blocks: list[str]):
        update = {name: False for name in _COMMERCIAL_SEARCH_FLAGS}
        update["floor_mode"] = req.variables.floor_mode
        update["assessed_land_price"] = False
        for name in blocks:
            if name in update:
                update[name] = True
        variables = req.variables.model_copy(update=update)
        candidate_req = req.model_copy(update={"variables": variables, "model_type": "linear"})
        y, x, _labels, _meta, _warnings = _build_design_matrix(
            work,
            candidate_req,
            is_shop=is_shop,
            cohort_mode=cohort_mode,
            cluster_display_labels=cluster_display_labels,
        )
        if x.empty or len(y) < 5:
            return None
        return y, x

    found = search_block_models(pool, build_xy, observations=work)
    return [
        CommercialModelCandidate(
            comparison=row.get("comparison"), cv_diagnostics=row.get("cv_diagnostics"),
            rank=row["rank"],
            purpose=row["purpose"],
            blocks=row["blocks"],
            model_type=row["model_type"],
            n=row["n"],
            adj_r_squared=row.get("adj_r_squared"),
            mape=row.get("mape"),
            cv_mape=row.get("cv_mape"),
        )
        for row in found
    ]


def _attach_commercial_candidates(
    resp: CommercialRegressionResponse,
    df: pd.DataFrame,
    req: CommercialRegressionRequest,
    *,
    is_shop: bool,
    cohort_mode: bool,
    cluster_display_labels: dict[str, str] | None = None,
) -> CommercialRegressionResponse:
    if resp.n < 5:
        return resp
    try:
        candidates = suggest_commercial_regression(
            df,
            req,
            is_shop=is_shop,
            cohort_mode=cohort_mode,
            cluster_display_labels=cluster_display_labels,
        )
    except Exception:
        warnings = [*resp.warnings, "모형 추천 탐색을 마치지 못했습니다"]
        return resp.model_copy(update={"warnings": warnings})
    return resp.model_copy(update={"model_candidates": candidates,
        "warnings": resp.warnings if candidates else [*resp.warnings, "공통 유효 표본에서 비교 가능한 모형 후보를 확보하지 못했습니다."]})


def run_commercial_regression(
    df: pd.DataFrame,
    cluster_key: str,
    display_label: str,
    req: CommercialRegressionRequest,
    *,
    is_shop: bool,
) -> CommercialRegressionResponse:
    model, _, _, resp = _run_regression_core(df, req, is_shop=is_shop, cohort_mode=False)
    if resp.analysis is not None and model is not None and not resp.analysis.sample_groups:
        from app.regression_contracts import grouped_sample_details
        # Use the actual fit rows; the core may disable unsupported request options.
        resp.analysis.sample_groups = grouped_sample_details(df.assign(cluster_key=cluster_key),
            df.loc[model.model.data.row_labels].assign(cluster_key=cluster_key), key="cluster_key",
            labels={cluster_key: display_label})
    resp = resp.model_copy(update={"cluster_key": cluster_key, "display_label": display_label})
    if model is None:
        return resp
    return _attach_commercial_candidates(resp, df, req, is_shop=is_shop, cohort_mode=False)


def run_cohort_commercial_regression(
    df: pd.DataFrame,
    cluster_keys: list[str],
    display_label: str,
    req: CommercialRegressionRequest,
    *,
    is_shop: bool,
    cluster_display_labels: dict[str, str] | None = None,
) -> CommercialRegressionResponse:
    names = cluster_display_labels or {}
    _, _, _, resp = _run_regression_core(
        df,
        req,
        is_shop=is_shop,
        cohort_mode=True,
        cluster_display_labels=names,
    )
    if len(cluster_keys) > 1 and resp.n > 0 and not any("cluster FE" in w for w in resp.warnings):
        resp.warnings.insert(0, f"코호트 {len(cluster_keys)}개 cluster — cluster 고정효과 적용")
    resp = resp.model_copy(
        update={
            "cluster_key": cluster_keys[0] if cluster_keys else "",
            "display_label": display_label,
        }
    )
    return _attach_commercial_candidates(
        resp,
        df,
        req,
        is_shop=is_shop,
        cohort_mode=True,
        cluster_display_labels=names,
    )


def predict_commercial_regression(
    df: pd.DataFrame,
    req: CommercialRegressionRequest,
    inputs: CommercialRegressionPredictInputs,
    *,
    is_shop: bool,
    cohort_mode: bool = False,
    cluster_display_labels: dict[str, str] | None = None,
    predict_cluster_key: str | None = None,
) -> dict:
    model, X, meta, fit_resp = _run_regression_core(
        df,
        req,
        is_shop=is_shop,
        cohort_mode=cohort_mode,
        cluster_display_labels=cluster_display_labels,
    )
    if model is None or X.empty:
        raise ValueError("; ".join(fit_resp.warnings) or "예측 불가 — 회귀 미추정")

    from app.regression_contracts import require_model_signature
    require_model_signature(getattr(req, "expected_model_signature", None),
        fit_resp.analysis.model_signature if fit_resp.analysis else None)

    x_row = _inputs_to_x_row(
        X,
        meta,
        req,
        inputs,
        cluster_key=predict_cluster_key,
    )
    vals: dict[str, float] = {"const": 1.0}
    vals.update(x_row.to_dict())
    x_df = pd.DataFrame([vals]).reindex(columns=model.params.index, fill_value=0.0)

    from app.regression_sample_judge import identification_note, judge_exog, prediction_is_identified, provision_note

    if not prediction_is_identified(model.model.exog, x_df.iloc[0].to_numpy()):
        raise ValueError("이 조건은 계수가 한 값으로 정해지지 않아 예측하지 않습니다.")
    interval_level = 0.95 if getattr(req, "interval_level", None) is None else float(req.interval_level)
    frame = model.get_prediction(x_df).summary_frame(alpha=1.0 - interval_level)
    row = frame.iloc[0]

    warnings = _extrapolation_warnings(meta, inputs)
    predict_verdict = judge_exog(model.model.exog)
    if predict_verdict.tier == "caution":
        warnings.insert(0, f"{provision_note(predict_verdict)} · 예측구간 넓음")
    predict_ident = identification_note(predict_verdict)
    if predict_ident:
        warnings.insert(1 if predict_verdict.tier == "caution" else 0, predict_ident)

    model_type = fit_resp.model_type
    if model_type == "log":
        duan = _duan_smearing(model.resid)
        y_hat = float(np.exp(float(row["mean"])) * duan)
        pi_lower = float(np.exp(float(row["obs_ci_lower"])))
        pi_upper = float(np.exp(float(row["obs_ci_upper"])))
        ci_lower = float(np.exp(float(row["mean_ci_lower"])) * duan)
        ci_upper = float(np.exp(float(row["mean_ci_upper"])) * duan)
    else:
        y_hat = float(row["mean"])
        pi_lower = float(row["obs_ci_lower"])
        pi_upper = float(row["obs_ci_upper"])
        ci_lower = float(row["mean_ci_lower"])
        ci_upper = float(row["mean_ci_upper"])

    gross = inputs.gross_area
    unit_hat = round(y_hat / float(gross), 2) if gross and float(gross) > 0 else None

    return {
        "n": fit_resp.n,
        "applied_contract_period": (inputs.contract_period or meta.time_reference) if meta.time_reference else None,
        "model_type": model_type,
        "y_hat": round(y_hat, 1),
        "pi_lower": round(pi_lower, 1),
        "pi_upper": round(pi_upper, 1),
        "ci_lower": round(ci_lower, 1),
        "ci_upper": round(ci_upper, 1),
        "unit_price_hat": unit_hat,
        "interval_level": interval_level,
        "warnings": warnings,
    }
