"""단일·코호트 OLS — 층·동 더미, 단지 FE, 예측."""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
import statsmodels.api as sm

from app.collective.regression.presentation import enrich_regression_response
from app.structure_labels import structure_display
from app.collective.schemas import (
    BuildingFeOption,
    CollectivePredictOptions,
    CollectiveDataDiagnostics,
    CollectiveRegressionPredictInputs,
    CollectiveRegressionRequest,
    CollectiveRegressionResponse,
    CollectiveRegressionSpec,
    CohortAugmentation,
    CohortSlopeShift,
    CollectiveModelCandidate,
    ContinuousRange,
    DongOption,
    ExcludedVariable,
    ModelComparison,
    ModelMetrics,
    RegressionCoeff,
)

MIN_BUILDING_FE_GROUP = 5
CV_MIN_N = 40  # 이 이상이면 5-fold 교차검증으로 MAPE/RMSE 산정

_ASSET_TYPE_LABELS = {
    "apartment": "아파트",
    "rowhouse": "연립·다세대",
    "officetel": "오피스텔",
    "presale": "분양권",
}
_ATTR_CONTINUOUS = ("households", "parking_per_household", "assessed_land_price")
_ATTR_FLAG_COLS: tuple[tuple[str, str, str], ...] = (
    ("households", "households", "세대수"),
    ("parking", "parking_per_household", "세대당 주차"),
    ("assessed_land_price", "assessed_land_price", "개별공시지가"),
    ("structure", "structure_group", "구조"),
    ("asset_type_dummy", "asset_type", "유형"),
)


def _duan_smearing(resid: pd.Series | np.ndarray) -> float:
    """로그모델 역변환 편의 보정계수 = mean(exp(residual))."""
    arr = np.asarray(resid, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return 1.0
    return float(np.mean(np.exp(arr)))


def _insample_price_pred(model, x_const: pd.DataFrame, model_type: str) -> np.ndarray:
    """적합 모델의 표본내 예측을 원척도(price)로 환산."""
    pred = np.asarray(model.predict(x_const), dtype=float)
    if model_type == "log":
        return np.exp(pred) * _duan_smearing(model.resid)
    return pred


def _orig_scale_metrics(
    y_price: np.ndarray, y_pred: np.ndarray, k_params: int
) -> tuple[float | None, float | None, float | None]:
    """원척도 조정 R²·MAPE(%)·RMSE(만원)."""
    y = np.asarray(y_price, dtype=float)
    p = np.asarray(y_pred, dtype=float)
    mask = np.isfinite(y) & np.isfinite(p)
    y, p = y[mask], p[mask]
    n = y.size
    if n < 2:
        return None, None, None
    err = y - p
    ss_res = float(np.sum(err**2))
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else None
    adj = r2
    if r2 is not None and n - k_params - 1 > 0:
        adj = 1.0 - (1.0 - r2) * (n - 1) / (n - k_params - 1)
    nz = y != 0
    mape = float(np.mean(np.abs(err[nz]) / y[nz])) * 100 if nz.any() else None
    rmse = float(np.sqrt(np.mean(err**2)))
    return (
        round(adj, 4) if adj is not None else None,
        round(mape, 2) if mape is not None else None,
        round(rmse, 1) if rmse is not None else None,
    )


def _cv_price_metrics(
    y_price: np.ndarray, x_const: np.ndarray, model_type: str, *, k: int = 5, seed: int = 42,
    diagnostics: dict | None = None, feature_names: list[str] | None = None, meta: RegressionDesignMeta | None = None,
) -> tuple[float | None, float | None]:
    """전체 평가 거래를 검증한 경우만 원척도 MAPE·RMSE를 반환한다."""
    y = np.asarray(y_price, dtype=float)
    X = np.asarray(x_const, dtype=float)
    valid = np.isfinite(y) & np.isfinite(X).all(axis=1)
    input_n = len(y)
    y, X = y[valid], X[valid]
    n = len(y)
    report = dict(status="unavailable", requested_folds=k, attempted_folds=0, completed_folds=0,
        eligible_n=n, evaluated_n=0, excluded_n=input_n-n, reason_code=None, reason=None, failures=[])

    def finish(code=None, reason=None, values=(None, None)):
        report.update(reason_code=code, reason=reason, status="available" if code is None else "unavailable")
        if diagnostics is not None:
            diagnostics.clear()
            diagnostics.update(report)
        return values

    if n < CV_MIN_N:
        return finish("insufficient_sample", f"유효 거래 {n}건으로 교차검증 최소 {CV_MIN_N}건에 못 미칩니다.")
    if k < 2 or k > n:
        return finish("invalid_split", "유효 거래 수에 맞는 검증 분할을 구성하지 못했습니다.")
    if (y <= 0).any():
        return finish("invalid_target", "양수가 아닌 거래금액이 있어 금액 오차율을 검증하지 못했습니다.")
    idx = np.random.default_rng(seed).permutation(n)
    folds = np.array_split(idx, k)
    preds = np.full(n, np.nan)
    y_fit = np.log(y) if model_type == "log" else y
    for fold_number, test in enumerate(folds, start=1):
        report["attempted_folds"] += 1
        train = np.setdiff1d(idx, test, assume_unique=False)
        code, reason = None, None
        if train.size <= X.shape[1] + 1:
            code, reason = "insufficient_training", "설명변수 수에 비해 학습 거래가 부족합니다."
        else:
            from app.regression_sample_judge import rows_are_identified

            if not rows_are_identified(X[train], X[test]):
                code, reason = "unseen_category", "검증 거래에 학습되지 않은 범주가 있어 이 분할을 완료로 보지 않습니다."
        if code is None:
            try:
                m = sm.OLS(y_fit[train], X[train]).fit()
                p = np.asarray(m.predict(X[test]), dtype=float)
                if model_type == "log":
                    p = np.exp(p) * _duan_smearing(m.resid)
                if p.shape != (len(test),) or not np.isfinite(p).all():
                    code, reason = "invalid_prediction", "평가 거래 전체의 유한한 예측값을 확보하지 못했습니다."
                else:
                    preds[test] = p
                    report["completed_folds"] += 1
                    report["evaluated_n"] += len(test)
            except Exception:
                code, reason = "fit_failure", "해당 분할에서 모형 적합 또는 예측이 실패했습니다."
        if code:
            failure = dict(fold=fold_number, code=code, reason=reason)
            if code == "unseen_category" and feature_names:
                groups = []
                for idx_col, name in enumerate(feature_names):
                    train_col, test_col = X[train, idx_col], X[test, idx_col]
                    if np.allclose(train_col, train_col[0]) and not np.allclose(test_col, train_col[0]):
                        group = _exclusion_group(name, meta) if meta is not None else None
                        if group is None:
                            group = (
                                "floor" if name == "floor" or name.startswith("floor_")
                                else "dong" if name.startswith("dong_")
                                else "contract_period" if name.startswith("time_")
                                else name
                            )
                        if group not in groups:
                            groups.append(group)
                failure["cause_groups"] = groups
            report["failures"].append(failure)
    if report["completed_folds"] != k or not np.isfinite(preds).all():
        codes = {f["code"] for f in report["failures"]}
        code = next(iter(codes)) if len(codes) == 1 else "incomplete_validation"
        return finish(code, f"{k}개 분할 중 {report['completed_folds']}개를 완료했습니다. 전체 교차검증 오차는 제공하지 않습니다.")
    err = y - preds
    mape = float(np.mean(np.abs(err) / np.abs(y))) * 100
    rmse = float(np.sqrt(np.mean(err**2)))
    if not np.isfinite([mape, rmse]).all():
        return finish("invalid_metric", "전체 예측 후 유한한 오차 지표를 계산하지 못했습니다.")
    return finish(values=(round(mape, 2), round(rmse, 1)))


def _confidence_rating(mape: float | None, n: int) -> tuple[int, str]:
    """권장 모델 MAPE·표본수 기반 신뢰등급(별 1~5)."""
    if mape is None:
        return 0, "평가 불가"
    if mape <= 5 and n >= 100:
        return 5, "매우 높음"
    if mape <= 8 and n >= 50:
        return 4, "높음"
    if mape <= 12:
        return 3, "보통"
    if mape <= 20:
        return 2, "낮음"
    return 1, "매우 낮음"


def fit_model_price_metrics(
    y: pd.Series,
    x_const: pd.DataFrame,
    model,
    model_type: str,
    meta: RegressionDesignMeta | None = None,
) -> dict[str, Any]:
    """선택 모델 1회 적합 기준 원척도 MAPE·adj R² (이중 OLS 비교 없음)."""
    k_params = max(x_const.shape[1] - 1, 0)
    pred = _insample_price_pred(model, x_const, model_type)
    adj, mape, rmse = _orig_scale_metrics(y.to_numpy(), pred, k_params)
    diagnostics = {}
    cv_mape, cv_rmse = _cv_price_metrics(y.to_numpy(), x_const.to_numpy(), model_type, diagnostics=diagnostics,
        feature_names=[str(c) for c in x_const.columns], meta=meta)
    basis: str = "cv" if cv_mape is not None else "insample"
    return {
        "price_adj_r_squared": adj,
        "mape": cv_mape if cv_mape is not None else mape,
        "in_sample_mape": mape,
        "cv_mape": cv_mape,
        "cv_diagnostics": diagnostics,
        "rmse": cv_rmse if cv_rmse is not None else rmse,
        "metric_basis": basis,
    }


def count_significant_coefficients(coefs: list[RegressionCoeff], *, p_threshold: float = 0.1) -> int:
    return sum(
        1
        for c in coefs
        if c.name != "const" and c.p is not None and c.p < p_threshold
    )


def _build_model_comparison(
    y_price: pd.Series, x_const: pd.DataFrame, meta: RegressionDesignMeta | None = None
) -> ModelComparison | None:
    """로그·선형 모델을 모두 적합해 원척도 지표로 비교·권장."""
    y = y_price.astype(float)
    if y.shape[0] < 5 or x_const.empty:
        return None
    k_params = max(x_const.shape[1] - 1, 0)  # const 제외
    n = int(y.shape[0])
    metrics: dict[str, ModelMetrics] = {}
    cv_mape: dict[str, float | None] = {}

    for mt in ("linear", "log"):
        if mt == "log" and (y <= 0).any():
            continue
        try:
            y_fit = np.log(y) if mt == "log" else y
            model = sm.OLS(y_fit, x_const, missing="drop").fit()
        except Exception:
            continue
        pred = _insample_price_pred(model, x_const, mt)
        adj, mape, rmse = _orig_scale_metrics(y.to_numpy(), pred, k_params)
        diagnostics = {}
        cmape, crmse = _cv_price_metrics(y.to_numpy(), x_const.to_numpy(), mt, diagnostics=diagnostics,
            feature_names=[str(c) for c in x_const.columns], meta=meta)
        cv_mape[mt] = cmape
        metrics[mt] = ModelMetrics(
            model_type=mt,
            adj_r_squared=adj,
            mape=mape,
            rmse=rmse,
            cv_mape=cmape,
            cv_folds=diagnostics["completed_folds"],
            cv_diagnostics=diagnostics,
            cv_method="kfold_random" if cmape is not None else None,
        )

    if not metrics:
        return None
    def _mape_of(mt: str, basis: str) -> float:
        m = metrics.get(mt)
        if not m:
            return float("inf")
        if basis == "cv" and m.cv_mape is not None:
            return m.cv_mape
        return m.mape if m.mape is not None else float("inf")

    if "log" in metrics and "linear" in metrics:
        basis = (
            "cv"
            if cv_mape.get("log") is not None and cv_mape.get("linear") is not None
            else "insample"
        )
        recommended = "log" if _mape_of("log", basis) <= _mape_of("linear", basis) else "linear"
    else:
        recommended = next(iter(metrics))
        basis = "cv" if cv_mape.get(recommended) is not None else "insample"
    stars, label = _confidence_rating(_mape_of(recommended, basis), n)
    return ModelComparison(
        log=metrics.get("log"),
        linear=metrics.get("linear"),
        recommended=recommended,
        metric_basis=basis,
        confidence_stars=stars,
        confidence_label=label,
    )

# 상대 층(단지 max 층 대비)
_REL_FLOOR_LABELS: dict[str, str] = {
    "floor_rel_b": "지하",
    "floor_rel_1": "1층",
    "floor_rel_top": "최상층",
    "floor_rel_low": "저층부",
    "floor_rel_mid": "중층부",
    "floor_rel_high": "고층부",
}


def relative_floor_group(floor: float, max_floor: float) -> str:
    if pd.isna(floor):
        return "floor_rel_mid"
    f = float(floor)
    if f < 1:
        return "floor_rel_b"
    mx = float(max_floor) if pd.notna(max_floor) and float(max_floor) > 0 else f
    if f == 1:
        return "floor_rel_1"
    if f == mx:
        return "floor_rel_top"
    ratio = f / mx if mx > 0 else 0.5
    if f > 1 and ratio <= 0.3:
        return "floor_rel_low"
    if 0.3 < ratio <= 0.7:
        return "floor_rel_mid"
    if ratio > 0.7 and f < mx:
        return "floor_rel_high"
    return "floor_rel_mid"


def rowhouse_floor_group(floor: float, max_floor: float) -> str | None:
    """연립·다세대 기본 칸. 1층 / 중간(2~최고-1) / 최상. 최고층은 그 건물의 거래 최대 층."""
    if pd.isna(floor) or pd.isna(max_floor):
        return None
    f = float(floor)
    mx = float(max_floor)
    if f < 1 or mx < 1:
        return None
    if f == 1:
        return "floor_rh_1"
    if mx >= 2 and f == mx:
        return "floor_rh_top"
    if 1 < f < mx:
        return "floor_rh_mid"
    return None


_ROWHOUSE_FLOOR_LABELS: dict[str, str] = {
    "floor_rh_1": "1층",
    "floor_rh_mid": "중간층",
    "floor_rh_top": "최상층",
}


def resolve_product_floor_mode(asset_type: str | None, floor_mode: str | None) -> str:
    """유형별 기본 층 구간. 사용자가 고른 개별·절대·선형은 유지한다."""
    mode = floor_mode or "relative"
    if asset_type == "rowhouse" and mode == "relative":
        return "rowhouse"
    if asset_type == "collective_shop" and mode == "relative":
        return "shop"
    if asset_type == "collective_factory" and mode in ("relative", "shop"):
        return "factory"
    return mode


def row_max_floors(work: pd.DataFrame, fallback: float | None = None) -> pd.Series:
    """상대층 분모. 단지가 둘 이상이면 단지별 최고층, 하나면 그 표본의 최고층."""
    fl = pd.to_numeric(work["floor"], errors="coerce") if "floor" in work.columns else pd.Series(np.nan, index=work.index)
    if "building_key" in work.columns:
        keys = work["building_key"].astype(str)
        if keys.nunique(dropna=True) > 1:
            return fl.groupby(keys).transform("max")
    if fallback is not None and pd.notna(fallback):
        mx = float(fallback)
    elif fl.notna().any():
        mx = float(fl.max())
    else:
        mx = 1.0
    return pd.Series(mx, index=work.index)


def _floor_group_label(floor: float) -> str:
    if floor < 1:
        return "floor_grp_b"
    if floor <= 5:
        return "floor_grp_1-5"
    if floor <= 15:
        return "floor_grp_6-15"
    return "floor_grp_16+"


_GROUPED_FLOOR_LABELS: dict[str, str] = {
    "floor_grp_b": "지하",
    "floor_grp_1-5": "1–5층",
    "floor_grp_6-15": "6–15층",
    "floor_grp_16+": "16층+",
}


def _sanitize_key(key: str, prefix: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", str(key).strip())[:40]
    return f"{prefix}_{s}" if s else f"{prefix}_unknown"


def _clean_dong_values(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip()


def _dong_cats(series: pd.Series) -> list[str]:
    return sorted(c for c in series.dropna().unique() if c and c not in ("nan", "None"))


def _nested_dong_col(building_key: str, dong: str) -> str:
    token = hashlib.sha1(f"{building_key}|{dong}".encode("utf-8")).hexdigest()[:12]
    return f"dong_{token}"


def _explicit_category_dummies(series: pd.Series, prefix: str) -> tuple[pd.DataFrame, list[str], str | None]:
    """빈 값은 미상이다. 미상은 기준이 아니고, 기준은 이름순 첫 실제 범주다."""
    from app.regression_missing import UNKNOWN, categorical_dummies, normalize_categories

    normalized = normalize_categories(series)
    real = sorted(str(value) for value in normalized.unique() if str(value) != UNKNOWN)
    if not real:
        return pd.DataFrame(index=series.index), [], None
    frame, levels, ref = categorical_dummies(series, prefix, reference=real[0])
    return frame, levels, ref


def _as_category(value: object) -> str | None:
    if value is None:
        return None
    from app.regression_missing import normalize_categories

    return str(normalize_categories(pd.Series([value])).iloc[0])


def _add_pooled_dong_columns(
    work: pd.DataFrame,
    series: pd.Series,
    meta: RegressionDesignMeta,
    labels: dict[str, str],
) -> pd.DataFrame:
    dummies, levels, ref = _explicit_category_dummies(series, "dong")
    if dummies.empty or ref is None:
        return pd.DataFrame(index=work.index)
    meta.dong_categories = levels
    meta.dong_reference = ref
    meta.dong_options = [
        DongOption(dong=c, label=c, is_reference=(c == ref)) for c in levels
    ]
    for c in dummies.columns:
        labels[c] = f"동 {c.replace('dong_', '', 1)}"
    return dummies


def _add_nested_dong_columns(
    work: pd.DataFrame,
    meta: RegressionDesignMeta,
    labels: dict[str, str],
    warnings: list[str],
) -> pd.DataFrame:
    """단지마다 동을 따로 두고, 단지별 기준동 1개는 단지 FE에 흡수한다."""
    from app.regression_missing import UNKNOWN, normalize_categories

    keys = work["building_key"].astype(str)
    dongs = normalize_categories(work["dong"])
    parts: list[pd.DataFrame] = []
    options: list[DongOption] = []
    for bk in sorted(keys.unique()):
        mask = keys == bk
        series = dongs[mask]
        cats = sorted(str(c) for c in series.unique() if str(c) != UNKNOWN)
        if not cats:
            continue
        counts = series[series.isin(cats)].value_counts()
        ref = str(counts.idxmax())
        meta.dong_reference_by_building[bk] = ref
        bname = meta.building_labels.get(bk, bk[:12])
        if len(cats) < 2:
            warnings.append(f"동 더미 없음 — {bname} 동 1개 (단지 FE에 흡수)")
        unknown = series == UNKNOWN
        if bool(unknown.any()):
            col = _nested_dong_col(bk, UNKNOWN)
            flag = pd.Series(0.0, index=work.index)
            flag.loc[unknown.index[unknown]] = 1.0
            work[col] = flag
            parts.append(work[[col]])
            labels[col] = f"동 {bname} 미상"
            meta.dong_fe_map[(bk, UNKNOWN)] = col
            options.append(
                DongOption(dong=UNKNOWN, label=f"{bname} 미상", building_key=bk, is_reference=False)
            )
        for dong in sorted(cats):
            is_ref = dong == ref
            options.append(
                DongOption(
                    dong=dong,
                    label=f"{bname} {dong}",
                    building_key=bk,
                    is_reference=is_ref,
                )
            )
            if is_ref:
                continue
            col = _nested_dong_col(bk, dong)
            work[col] = ((keys == bk) & (dongs == dong)).astype(float)
            parts.append(work[[col]])
            labels[col] = f"동 {bname} {dong}"
            meta.dong_fe_map[(bk, dong)] = col
    meta.dong_options = options
    meta.dong_categories = [o.label for o in options]
    ref_labels = [o.label for o in options if o.is_reference]
    meta.dong_reference = ref_labels[0] if len(ref_labels) == 1 else None
    if parts:
        warnings.append("동 더미는 단지별로 구분 (같은 동 번호라도 단지가 다르면 별개)")
        return pd.concat(parts, axis=1)
    return pd.DataFrame(index=work.index)


@dataclass
class RegressionDesignMeta:
    variable_states: dict[str, str] = field(default_factory=dict)
    column_labels: dict[str, str] = field(default_factory=dict)
    floor_mode: str = "relative"
    max_floor: float | None = None
    max_floor_by_building: dict[str, float] = field(default_factory=dict)
    dong_reference: str | None = None
    dong_categories: list[str] = field(default_factory=list)
    dong_options: list[DongOption] = field(default_factory=list)
    dong_fe_map: dict[tuple[str, str], str] = field(default_factory=dict)
    dong_reference_by_building: dict[str, str] = field(default_factory=dict)
    housing_subtype_reference: str | None = None
    housing_subtype_categories: list[str] = field(default_factory=list)
    building_reference_key: str | None = None
    building_fe_map: dict[str, str] = field(default_factory=dict)  # building_key -> col
    building_labels: dict[str, str] = field(default_factory=dict)
    building_counts: dict[str, int] = field(default_factory=dict)
    continuous_ranges: dict[str, tuple[float | None, float | None]] = field(default_factory=dict)
    floor_dummy_cols: list[str] = field(default_factory=list)
    floor_reference_code: str | None = None
    floor_trained_codes: list[str] = field(default_factory=list)
    structure_reference: str | None = None
    structure_dummy_cols: list[str] = field(default_factory=list)
    asset_type_reference: str | None = None
    asset_type_dummy_cols: list[str] = field(default_factory=list)
    used_building_attrs: bool = False
    time_reference: str | None = None


def _shop_floor_code(floor: object) -> str | None:
    from app.collective_commercial.floor_index_regression import shop_floor_group

    grp = shop_floor_group(floor)
    if grp is None:
        return None
    return f"shop_{grp[1]}"


def _factory_floor_code(floor: object) -> str | None:
    if floor is None or (isinstance(floor, float) and pd.isna(floor)):
        return None
    try:
        f = float(floor)
    except (TypeError, ValueError):
        return None
    if f < 1:
        return "fac_b"
    if f == 1:
        return "fac_1"
    if f == 2:
        return "fac_2"
    if f >= 3:
        return "fac_3p"
    return None


_FACTORY_FLOOR_LABELS: dict[str, str] = {
    "fac_b": "지하",
    "fac_1": "1층",
    "fac_2": "2층",
    "fac_3p": "3층 이상",
}


def _floor_level_token(floor: float) -> str:
    value = float(floor)
    return str(int(value)) if value == int(value) else f"{value:g}"


def _categorical_floor_support(
    levels: pd.Series,
    columns: list[str],
    column_name,
) -> tuple[str | None, list[str]]:
    """학습에 있는 층 열과, 더미에서 뺀 기준 열."""
    present: list[str] = []
    seen: set[str] = set()
    for value in levels.dropna().unique():
        name = column_name(value)
        if not name or name in seen:
            continue
        present.append(str(name))
        seen.add(str(name))
    if len(present) == 1:
        return present[0], present
    column_set = {str(c) for c in columns}
    omitted = [name for name in present if name not in column_set]
    return (omitted[0] if len(omitted) == 1 else None), present


def _shop_floor_labels() -> dict[str, str]:
    from app.collective_commercial.floor_index_regression import SHOP_FLOOR_GROUPS

    return {f"shop_{code}": label for label, code, _ in SHOP_FLOOR_GROUPS}


def _floor_code_label(code: str) -> str:
    """더미에서 뺀 층 코드의 화면 이름."""
    for table in (
        _REL_FLOOR_LABELS,
        _GROUPED_FLOOR_LABELS,
        _ROWHOUSE_FLOOR_LABELS,
        _FACTORY_FLOOR_LABELS,
        _shop_floor_labels(),
    ):
        if code in table:
            return table[code]
    if code.startswith("floor_"):
        token = code[len("floor_"):]
        if token.startswith("-"):
            return f"지하 {token[1:]}층"
        return f"{token}층"
    return code


def _with_floor_contrast(base: str, reference: str | None) -> str:
    if reference:
        return f"{base} ({_floor_code_label(reference)} 대비)"
    return f"{base} (기준 대비)"


def _set_floor_reference_option(opts, meta) -> None:
    code = getattr(meta, "floor_reference_code", None)
    if not code or not getattr(meta, "floor_dummy_cols", None):
        return
    opts.floor_reference = code
    opts.floor_reference_label = _floor_code_label(code)


def _labeled_floor_dummies(
    codes: pd.Series,
    label_map: dict[str, str],
) -> tuple[pd.DataFrame, dict[str, str], list[str], str | None, list[str]]:
    valid = codes.dropna()
    if valid.nunique() < 2:
        reference, trained = _categorical_floor_support(codes, [], lambda value: str(value))
        return pd.DataFrame(index=codes.index), {}, [], reference, trained
    dummies = pd.get_dummies(codes, prefix="", prefix_sep="", drop_first=True)
    dummies.columns = dummies.columns.astype(str)
    missing = codes.isna()
    if missing.any() and not dummies.empty:
        dummies = dummies.astype(float)
        dummies.loc[missing, :] = np.nan
    columns = list(dummies.columns)
    reference, trained = _categorical_floor_support(codes, columns, lambda value: str(value))
    labels = {c: _with_floor_contrast(label_map.get(c, c), reference) for c in dummies.columns}
    return dummies, labels, columns, reference, trained


def _period_codes(work: pd.DataFrame) -> pd.Series | None:
    if "contract_year" not in work.columns:
        return None
    months = (
        work["contract_month"]
        if "contract_month" in work.columns
        else pd.Series(np.nan, index=work.index)
    )
    codes: list[str | None] = []
    for year, month in zip(work["contract_year"], months):
        if year is None or (isinstance(year, float) and pd.isna(year)):
            codes.append(None)
            continue
        y = int(year)
        if month is None or (isinstance(month, float) and pd.isna(month)):
            codes.append(str(y))
        else:
            codes.append(f"{y}H{1 if int(month) <= 6 else 2}")
    return pd.Series(codes, index=work.index)


def _add_contract_period_columns(
    work: pd.DataFrame,
) -> tuple[pd.DataFrame, dict[str, str], str | None]:
    """반기 더미. 거래가 가장 많은 반기를 뺀다. 반기가 하나면 열을 만들지 않는다."""
    series = _period_codes(work)
    if series is None:
        return pd.DataFrame(index=work.index), {}, None
    counts = series.dropna().value_counts()
    if len(counts) < 2:
        return pd.DataFrame(index=work.index), {}, None
    ref = str(counts.idxmax())
    out = pd.DataFrame(index=work.index)
    labels: dict[str, str] = {}
    for code, cnt in counts.items():
        if str(code) == ref or int(cnt) < 5:
            continue
        col = f"time_{code}"
        out[col] = (series == code).astype(float)
        labels[col] = f"거래시점 {code} (최다 반기 대비)"
    if out.empty:
        return pd.DataFrame(index=work.index), {}, ref
    return out, labels, ref


def _add_floor_columns(
    work: pd.DataFrame,
    mode: str,
    *,
    max_floor: float | None = None,
) -> tuple[pd.DataFrame, dict[str, str], list[str], str | None, list[str]]:
    """더미, 라벨, 더미 열, 기준 층 열, 학습에 있는 층 열."""
    labels: dict[str, str] = {}
    empty = pd.DataFrame(index=work.index)
    if "floor" not in work.columns or not work["floor"].notna().any():
        return empty, labels, [], None, []

    if mode == "linear":
        fl = pd.to_numeric(work["floor"], errors="coerce")
        out = fl.to_frame("floor")
        labels["floor"] = "층(선형)"
        return out, labels, ["floor"], None, []

    fl = work["floor"].astype(float)

    if mode == "relative":
        maxes = row_max_floors(work, max_floor)
        grp = pd.Series(
            [
                relative_floor_group(f, m) if pd.notna(f) else None
                for f, m in zip(fl, maxes)
            ],
            index=work.index,
        )
        return _labeled_floor_dummies(grp, _REL_FLOOR_LABELS)

    if mode == "rowhouse":
        maxes = row_max_floors(work, max_floor)
        grp = pd.Series(
            [rowhouse_floor_group(f, m) if pd.notna(f) else None for f, m in zip(fl, maxes)],
            index=work.index,
        )
        return _labeled_floor_dummies(grp, _ROWHOUSE_FLOOR_LABELS)

    if mode == "shop":
        from app.collective_commercial.floor_index_regression import SHOP_FLOOR_GROUPS

        label_map = {f"shop_{code}": label for label, code, _ in SHOP_FLOOR_GROUPS}
        grp = fl.map(_shop_floor_code)
        return _labeled_floor_dummies(grp, label_map)

    if mode == "factory":
        grp = fl.map(_factory_floor_code)
        return _labeled_floor_dummies(grp, _FACTORY_FLOOR_LABELS)

    if mode == "grouped":
        grp = fl.apply(lambda x: _floor_group_label(x) if pd.notna(x) else None)
        dummies = pd.get_dummies(grp, prefix="", prefix_sep="", drop_first=True)
        column_name = lambda value: str(value)
    else:
        floor_str = fl.apply(
            lambda x: _floor_level_token(x) if pd.notna(x) else None
        )
        dummies = pd.get_dummies(floor_str, prefix="floor", drop_first=True)
        column_name = lambda value: f"floor_{value}"

    dummies.columns = dummies.columns.astype(str)
    dummy_cols = list(dummies.columns)
    levels = grp if mode == "grouped" else floor_str
    missing = levels.isna()
    if missing.any() and not dummies.empty:
        dummies = dummies.astype(float)
        dummies.loc[missing, :] = np.nan
    reference, trained = _categorical_floor_support(levels, dummy_cols, column_name)
    if dummies.empty:
        return pd.DataFrame(index=work.index), labels, [], reference, trained

    for c in dummies.columns:
        if c.startswith("floor_grp_"):
            base = _GROUPED_FLOOR_LABELS.get(c, c)
        elif c.startswith("floor_rel_"):
            base = _REL_FLOOR_LABELS.get(c, c)
        else:
            token = c.replace("floor_", "", 1)
            base = f"지하 {token[1:]}층" if token.startswith("-") else f"{token}층"
        labels[c] = _with_floor_contrast(base, reference)
    return dummies, labels, dummy_cols, reference, trained


def _predict_floor_column(floor: float, mode: str, max_floor: float) -> str | None:
    if mode == "relative":
        return relative_floor_group(floor, max_floor)
    if mode == "rowhouse":
        return rowhouse_floor_group(floor, max_floor)
    if mode == "shop":
        return _shop_floor_code(floor)
    if mode == "factory":
        return _factory_floor_code(floor)
    if mode == "grouped":
        return _floor_group_label(floor)
    return f"floor_{_floor_level_token(floor)}"


def _floor_row_for_predict(
    floor: float | None,
    mode: str,
    max_floor: float,
    dummy_cols: list[str],
    *,
    reference_code: str | None = None,
    trained_codes: list[str] | None = None,
) -> dict[str, float]:
    out = {c: 0.0 for c in dummy_cols}
    if mode == "linear":
        if floor is not None and not pd.isna(floor) and "floor" in out:
            out["floor"] = float(floor)
        return out
    trained = set(trained_codes or [])
    if floor is None or pd.isna(floor):
        if trained:
            raise ValueError("모형에 포함된 층을 선택해 주세요.")
        return out
    code = _predict_floor_column(float(floor), mode, max_floor)
    if trained and (not code or code not in trained):
        raise ValueError("모형에 포함된 층을 선택해 주세요.")
    if reference_code and code == reference_code:
        return out
    if code and code in out:
        out[code] = 1.0
        return out
    if trained:
        raise ValueError("모형에 포함된 층을 선택해 주세요.")
    return out


def _prepare_work(df: pd.DataFrame, req: CollectiveRegressionRequest) -> pd.DataFrame:
    work = df.copy()
    if "transaction_id" in work.columns:
        work = work.sort_values("transaction_id", kind="stable").reset_index(drop=True)
    work = work.dropna(subset=["price"])
    if req.exclude_outliers_iqr and len(work) >= 4:
        up = work["unit_price"].astype(float)
        q1, q3 = up.quantile(0.25), up.quantile(0.75)
        iqr = q3 - q1
        mult = req.outlier_iqr_multiplier
        lo, hi = q1 - mult * iqr, q3 + mult * iqr
        work = work[(up >= lo) & (up <= hi)]
    return work


def _period_code(row: pd.Series) -> str | None:
    year, month = row.get("contract_year"), row.get("contract_month")
    if pd.isna(year) or pd.isna(month):
        return None
    return f"{int(year)}H{1 if int(month) <= 6 else 2}"


def _data_diagnostics(
    df: pd.DataFrame,
    fit_rows: pd.DataFrame,
    model,
    req: CollectiveRegressionRequest,
    model_type: str,
) -> dict[str, Any]:
    """Additive description of the final OLS sample; never changes fit inputs."""
    from app.regression_error_distribution import error_distribution
    from app.regression_missing import normalize_categories

    price = pd.to_numeric(fit_rows["price"], errors="coerce")
    area = pd.to_numeric(fit_rows.get("exclusive_area", pd.Series(index=fit_rows.index, dtype=float)), errors="coerce")
    fitted = _insample_price_pred(model, model.model.exog, model_type)
    valid_area = area.dropna()
    unknown = normalize_categories(fit_rows.get("dong", pd.Series(index=fit_rows.index, dtype=object))) == "미상"
    unknown_periods = fit_rows.loc[unknown].apply(_period_code, axis=1).dropna().value_counts().sort_index().to_dict()

    raw = df.dropna(subset=["price"]).copy()
    removed = raw.iloc[0:0]
    if req.exclude_outliers_iqr and len(raw) >= 4 and "unit_price" in raw:
        unit = pd.to_numeric(raw["unit_price"], errors="coerce")
        q1, q3 = unit.quantile(.25), unit.quantile(.75)
        lo, hi = q1 - req.outlier_iqr_multiplier * (q3 - q1), q3 + req.outlier_iqr_multiplier * (q3 - q1)
        removed = raw.loc[~((unit >= lo) & (unit <= hi))]

    deal = fit_rows.get("deal_type", pd.Series(index=fit_rows.index, dtype=object)).fillna("")
    direct = deal.astype(str).str.strip().eq("직거래")
    brokered = deal.astype(str).str.strip().eq("중개거래")
    ratios: list[float] = []
    periods = fit_rows.apply(_period_code, axis=1)
    for idx in fit_rows.index[direct]:
        peers = price[(periods == periods.loc[idx]) & brokered]
        if not peers.empty and peers.median() != 0:
            ratios.append(float(price.loc[idx] / peers.median()))
    price_values = price.to_numpy(dtype=float)
    fitted_values = np.asarray(fitted, dtype=float)
    residual = np.full(len(price_values), np.nan, dtype=float)
    np.divide(price_values, fitted_values, out=residual, where=np.isfinite(fitted_values) & (fitted_values != 0))
    residual -= 1
    finite_residual = np.isfinite(residual)
    top = np.argsort(np.where(finite_residual, np.abs(residual), -1))[::-1]
    top_rows = []
    for pos in top:
        if not finite_residual[pos]:
            continue
        row = fit_rows.iloc[int(pos)]
        contract_date = row.get("contract_date")
        if pd.isna(contract_date):
            contract_date_value = None
        else:
            parsed_date = pd.to_datetime(contract_date, errors="coerce")
            contract_date_value = parsed_date.date().isoformat() if pd.notna(parsed_date) else str(contract_date)
        top_rows.append(dict(contract_date=contract_date_value,
            floor=float(row["floor"]) if pd.notna(row.get("floor")) else None,
            dong=None if unknown.iloc[int(pos)] else row.get("dong"), deal_type=row.get("deal_type"),
            price=float(price.iloc[int(pos)]), fitted=round(float(fitted_values[pos]), 1), residual_pct=round(float(residual[pos]) * 100, 2)))
        if len(top_rows) == 5:
            break
    return dict(n_fit=len(fit_rows), price_cv=round(float(price.std(ddof=1) / price.mean()), 3) if len(price) > 1 and price.mean() else None,
        exclusive_area=dict(distinct=int(area.round(2).nunique()), min=float(valid_area.min()) if not valid_area.empty else None, max=float(valid_area.max()) if not valid_area.empty else None),
        dong_unknown=dict(count=int(unknown.sum()), by_period={str(k): int(v) for k, v in unknown_periods.items()}),
        deal_type=dict(brokered=int(brokered.sum()), direct=int(direct.sum()), direct_price_ratio_median=round(float(np.median(ratios)), 3) if ratios else None, compared_n=len(ratios)),
        iqr=dict(applied=bool(req.exclude_outliers_iqr), multiplier=req.outlier_iqr_multiplier if req.exclude_outliers_iqr else 0, removed=len(removed), removed_by_period={str(k): int(v) for k, v in removed.apply(_period_code, axis=1).dropna().value_counts().sort_index().items()}),
        error_distribution=error_distribution(price.to_numpy(), fitted), top_residuals=top_rows)


def _continuous_range(work: pd.DataFrame, col: str) -> ContinuousRange | None:
    if col not in work.columns or not work[col].notna().any():
        return None
    s = work[col].astype(float)
    return ContinuousRange(name=col, min=float(s.min()), max=float(s.max()))


def _normalize_structure(series: pd.Series) -> pd.Series:
    s = series.where(series.notna(), "미상").astype(str).str.strip()
    return s.replace({"": "미상", "nan": "미상", "None": "미상"})


def _building_level_values(work: pd.DataFrame, col: str) -> pd.Series:
    if col not in work.columns:
        return pd.Series(dtype=object)
    if col == "structure_group":
        tmp = work.assign(_v=_normalize_structure(work[col]))
        col = "_v"
        work = tmp
    else:
        work = work.loc[work[col].notna()]
        if work.empty:
            return pd.Series(dtype=object)
    if "building_key" not in work.columns:
        return work[col]
    return work.groupby("building_key")[col].first()


def _resolve_entering_attrs(
    work: pd.DataFrame,
    req: CollectiveRegressionRequest,
    warnings: list[str],
    states: dict[str, str] | None = None,
) -> tuple[pd.DataFrame, set[str]]:
    v = req.variables
    entering: set[str] = set()
    for flag, col, label in _ATTR_FLAG_COLS:
        if not getattr(v, flag, False):
            continue
        if col not in work.columns:
            if states is not None:
                states[flag] = "no_data"
            warnings.append(f"{label} 데이터 없음 — 생략")
            continue
        grain = _building_level_values(work, col)
        n_unique = int(grain.nunique(dropna=True))
        if n_unique < 2:
            if states is not None:
                states[flag] = "no_data" if not work[col].notna().any() else (
                    "not_identifiable" if "building_key" not in work.columns or work["building_key"].nunique() <= 1 else "constant")
            if not work[col].notna().any():
                warnings.append(f"{label} 데이터 없음 — 생략")
            elif "building_key" not in work.columns or work["building_key"].nunique() <= 1:
                warnings.append(f"{label} — 단지 상수라 단일 단지에서는 식별되지 않습니다")
            else:
                warnings.append(f"{label} — 단지 간 차이가 없어 생략")
            continue
        entering.add(col)
        if states is not None:
            states[flag] = "included"

    drop_cols = [c for c in entering if c in _ATTR_CONTINUOUS]
    if drop_cols:
        n0 = len(work)
        work = work.dropna(subset=drop_cols)
        dropped = n0 - len(work)
        if dropped:
            warnings.append(f"단지 속성 결측 {dropped}건 제외")
        still: set[str] = set()
        for col in entering:
            grain = _building_level_values(work, col)
            if int(grain.nunique(dropna=True)) >= 2:
                still.add(col)
            else:
                if states is not None:
                    flag = next(flag for flag, c, _ in _ATTR_FLAG_COLS if c == col)
                    states[flag] = "missing_after_filter"
                label = next(lb for _, c, lb in _ATTR_FLAG_COLS if c == col)
                warnings.append(f"{label} — 결측 제외 후 단지 간 차이가 없어 생략")
        entering = still
    return work, entering


def _add_building_fe(
    work: pd.DataFrame,
    meta: RegressionDesignMeta,
    labels: dict[str, str],
    parts: list[pd.DataFrame],
    warnings: list[str],
) -> None:
    keys = work["building_key"].astype(str)
    ref = str(work.groupby("building_key").size().idxmax())
    meta.building_reference_key = ref
    ref_name = meta.building_labels.get(ref, ref[:12])
    warnings.append(f"단지 FE 기준: {ref_name} (거래 최다)")
    for bk in sorted(keys.unique()):
        if bk == ref:
            continue
        cnt = meta.building_counts.get(bk, 0)
        bk_name = meta.building_labels.get(bk, bk[:12])
        if cnt < MIN_BUILDING_FE_GROUP:
            warnings.append(f"단지 FE 제외 — {bk_name} n={cnt} (최소 {MIN_BUILDING_FE_GROUP}건)")
            continue
        col = _sanitize_key(bk, "bld")
        work[col] = (keys == bk).astype(float)
        parts.append(work[[col]])
        labels[col] = f"단지 {bk_name}"
        meta.building_fe_map[bk] = col


def _add_structure_dummies(
    work: pd.DataFrame,
    meta: RegressionDesignMeta,
    labels: dict[str, str],
    parts: list[pd.DataFrame],
    warnings: list[str],
) -> None:
    raw = _normalize_structure(work["structure_group"])
    grain = work.assign(_s=raw).groupby("building_key")["_s"].first() if "building_key" in work.columns else raw
    levels = [str(x) for x in grain.dropna().unique() if str(x)]
    if len(levels) < 2:
        warnings.append("구조 범주가 한 종류뿐이라 더미를 넣지 않았습니다")
        return
    from app.regression_missing import pick_reference

    ref = pick_reference(raw) or (levels[0] if levels else "미상")
    meta.structure_reference = ref
    dummy_cols: list[str] = []
    for lv in sorted(levels):
        if lv == ref:
            continue
        col = f"struct_{lv}"
        work[col] = (raw == lv).astype(float)
        parts.append(work[[col]])
        labels[col] = f"구조 {structure_display(lv)} (기준 대비)"
        dummy_cols.append(col)
    meta.structure_dummy_cols = dummy_cols


def _warn_type_floor_split(work: pd.DataFrame, warnings: list[str]) -> None:
    """한 건물에서 층으로 유형이 갈리면 유형 계수는 층 효과를 포함함."""
    if "asset_type" not in work.columns or "floor" not in work.columns:
        return
    ranges: dict[str, tuple[float, float]] = {}
    tmp = work.assign(
        _at=work["asset_type"].fillna("").astype(str).str.strip(),
        _fl=pd.to_numeric(work["floor"], errors="coerce"),
    )
    for at, g in tmp.groupby("_at"):
        fl = g["_fl"].dropna()
        if not at or fl.empty:
            continue
        ranges[str(at)] = (float(fl.min()), float(fl.max()))
    if len(ranges) < 2:
        return
    types = list(ranges)
    overlap = False
    for i, a in enumerate(types):
        for b in types[i + 1 :]:
            lo = max(ranges[a][0], ranges[b][0])
            hi = min(ranges[a][1], ranges[b][1])
            if lo <= hi:
                overlap = True
    if overlap:
        return
    bits = " · ".join(
        f"{_ASSET_TYPE_LABELS.get(t, t)} {int(lo)}–{int(hi)}층"
        for t, (lo, hi) in sorted(ranges.items(), key=lambda x: x[1][0])
    )
    warnings.append(
        f"유형이 층으로 갈립니다 ({bits}). 같은 층에 두 유형이 없어 "
        "유형 계수는 층 구간 차이를 포함합니다. 순수 유형 효과로 읽지 마세요."
    )


def _add_asset_type_dummies(
    work: pd.DataFrame,
    meta: RegressionDesignMeta,
    labels: dict[str, str],
    parts: list[pd.DataFrame],
    warnings: list[str],
) -> None:
    raw = work["asset_type"].fillna("").astype(str).str.strip()
    levels = [lv for lv in raw.unique() if lv]
    if len(levels) < 2:
        warnings.append("유형이 한 종류뿐이라 더미를 넣지 않았습니다")
        return
    counts = raw.value_counts()
    ref = str(counts.idxmax())
    meta.asset_type_reference = ref
    dummy_cols: list[str] = []
    for lv in sorted(levels):
        if lv == ref:
            continue
        col = f"atype_{lv}"
        work[col] = (raw == lv).astype(float)
        parts.append(work[[col]])
        labels[col] = f"유형 {_ASSET_TYPE_LABELS.get(lv, lv)} (기준 대비)"
        dummy_cols.append(col)
    meta.asset_type_dummy_cols = dummy_cols


def restrict_sparse_training_rows(
    work: pd.DataFrame,
    *,
    group_col: str | None,
    group_label: str,
    labels: dict[str, str] | None = None,
    use_period: bool,
    minimum: int = 5,
) -> tuple[pd.DataFrame, list[str]]:
    """5건 미만 단지·cluster·반기 거래는 기준 범주로 남기지 않고 학습에서 뺀다."""
    names = labels or {}
    notes: list[str] = []
    seen: set[str] = set()
    current = work
    for _ in range(40):
        before = len(current)
        if group_col and group_col in current.columns:
            keys = current[group_col].astype(str)
            if keys.nunique() > 1:
                counts = keys.value_counts()
                small = [str(key) for key, count in counts.items() if int(count) < minimum]
                large = {str(key) for key, count in counts.items() if int(count) >= minimum}
                if small and large:
                    for key in small:
                        note = (
                            f"{group_label} 제외 — {names.get(key, key[:12])} n={int(counts[key])} "
                            f"(최소 {minimum}건), 학습에서 제외"
                        )
                        if note not in seen:
                            notes.append(note)
                            seen.add(note)
                    current = current.loc[keys.isin(large)].copy()
        if use_period:
            series = _period_codes(current)
            if series is not None:
                counts = series.dropna().value_counts()
                large_periods = {str(code) for code, count in counts.items() if int(count) >= minimum}
                small_periods = [str(code) for code, count in counts.items() if int(count) < minimum]
                if large_periods and (small_periods or bool(series.isna().any())):
                    for code in sorted(small_periods):
                        note = (
                            f"거래시점 제외 — {code} n={int(counts[code])} "
                            f"(최소 {minimum}건), 학습에서 제외"
                        )
                        if note not in seen:
                            notes.append(note)
                            seen.add(note)
                    missing = int(series.isna().sum())
                    if missing:
                        note = f"거래시점 없음 {missing}건, 학습에서 제외"
                        if note not in seen:
                            notes.append(note)
                            seen.add(note)
                    current = current.loc[series.isin(large_periods)].copy()
        if len(current) == before:
            break
    return current, notes


def _build_design_matrix(
    work: pd.DataFrame,
    req: CollectiveRegressionRequest,
    *,
    cohort_mode: bool = False,
    building_display_names: dict[str, str] | None = None,
) -> tuple[pd.Series, pd.DataFrame, dict[str, str], RegressionDesignMeta, list[str]]:
    warnings: list[str] = []
    meta = RegressionDesignMeta(
        floor_mode=resolve_product_floor_mode(req.asset_type, req.variables.floor_mode)
    )
    labels: dict[str, str] = {"const": "절편"}
    parts: list[pd.DataFrame] = []

    work, entering_attrs = _resolve_entering_attrs(work, req, warnings, states=meta.variable_states)
    meta.used_building_attrs = bool(entering_attrs)
    if work.empty:
        return (
            pd.Series(dtype=float),
            pd.DataFrame(),
            labels,
            meta,
            warnings + ["단지 속성 결측으로 표본이 없습니다"],
        )

    display_names = building_display_names or {}
    use_building_fe = (
        cohort_mode
        and not entering_attrs
        and "building_key" in work.columns
        and work["building_key"].nunique() > 1
    )
    building_names = {
        str(key): display_names.get(str(key), str(key)[:12])
        for key in (work["building_key"].astype(str).unique() if use_building_fe else [])
    }
    work, drop_notes = restrict_sparse_training_rows(
        work,
        group_col="building_key" if use_building_fe else None,
        group_label="단지 FE",
        labels=building_names,
        use_period=bool(getattr(req.variables, "contract_period", False)),
    )
    warnings.extend(drop_notes)
    if "building_key" in work.columns:
        for bk, cnt in work.groupby("building_key").size().items():
            meta.building_counts[str(bk)] = int(cnt)
            meta.building_labels[str(bk)] = display_names.get(str(bk), str(bk))

    use_fe = (
        cohort_mode
        and "building_key" in work.columns
        and work["building_key"].nunique() > 1
        and not entering_attrs
    )
    if entering_attrs and cohort_mode and "building_key" in work.columns and work["building_key"].nunique() > 1:
        names = "·".join(
            lb for _, col, lb in _ATTR_FLAG_COLS if col in entering_attrs
        )
        warnings.append(f"단지 FE 생략 — 단지 속성({names})으로 단지 간 차이를 설명")
    if use_fe:
        _add_building_fe(work, meta, labels, parts, warnings)

    if req.variables.exclusive_area:
        parts.append(work[["exclusive_area"]].astype(float))
        labels["exclusive_area"] = "전용면적"
        rng = _continuous_range(work, "exclusive_area")
        if rng:
            meta.continuous_ranges["exclusive_area"] = (rng.min, rng.max)

    if req.variables.building_age:
        parts.append(work[["building_age"]].astype(float))
        labels["building_age"] = "연식"
        rng = _continuous_range(work, "building_age")
        if rng:
            meta.continuous_ranges["building_age"] = (rng.min, rng.max)

    floor_dummy_cols: list[str] = []
    floor_reference_code: str | None = None
    floor_trained_codes: list[str] = []
    if req.variables.floor and work["floor"].notna().any():
        maxes = row_max_floors(work)
        meta.max_floor = float(maxes.max()) if maxes.notna().any() else None
        if "building_key" in work.columns:
            for bk, mx in zip(work["building_key"].astype(str), maxes):
                if pd.notna(mx):
                    meta.max_floor_by_building[bk] = float(mx)
        floor_part, floor_labels, floor_dummy_cols, floor_reference_code, floor_trained_codes = _add_floor_columns(
            work, meta.floor_mode, max_floor=meta.max_floor
        )
        if not floor_part.empty:
            parts.append(floor_part)
            labels.update(floor_labels)
        rng = _continuous_range(work, "floor")
        if rng:
            meta.continuous_ranges["floor"] = (rng.min, rng.max)

    if getattr(req.variables, "contract_period", False):
        period_part, period_labels, time_ref = _add_contract_period_columns(work)
        meta.time_reference = time_ref
        if not period_part.empty:
            parts.append(period_part)
            labels.update(period_labels)

    if req.variables.dong and "dong" in work.columns and work["dong"].notna().any():
        series = _clean_dong_values(work["dong"])
        nested = (
            cohort_mode
            and "building_key" in work.columns
            and work["building_key"].nunique() > 1
        )
        if nested:
            dong_part = _add_nested_dong_columns(work, meta, labels, warnings)
        else:
            dong_part = _add_pooled_dong_columns(work, series, meta, labels)
        if not dong_part.empty:
            parts.append(dong_part)

    if (
        req.variables.housing_subtype
        and "housing_subtype" in work.columns
        and work["housing_subtype"].notna().any()
    ):
        dummies, levels, ref = _explicit_category_dummies(work["housing_subtype"], "rights")
        if not dummies.empty and ref is not None:
            meta.housing_subtype_categories = levels
            meta.housing_subtype_reference = ref
            parts.append(dummies)
            for c in dummies.columns:
                labels[c] = f"권리 {c.replace('rights_', '', 1)}"

    if "households" in entering_attrs:
        parts.append(work[["households"]].astype(float))
        labels["households"] = "세대수"
        rng = _continuous_range(work, "households")
        if rng:
            meta.continuous_ranges["households"] = (rng.min, rng.max)
    if "parking_per_household" in entering_attrs:
        parts.append(work[["parking_per_household"]].astype(float))
        labels["parking_per_household"] = "세대당 주차"
        rng = _continuous_range(work, "parking_per_household")
        if rng:
            meta.continuous_ranges["parking_per_household"] = (rng.min, rng.max)
    if "assessed_land_price" in entering_attrs:
        parts.append(work[["assessed_land_price"]].astype(float))
        labels["assessed_land_price"] = "개별공시지가 (원/㎡)"
        rng = _continuous_range(work, "assessed_land_price")
        if rng:
            meta.continuous_ranges["assessed_land_price"] = (rng.min, rng.max)
    if "structure_group" in entering_attrs:
        _add_structure_dummies(work, meta, labels, parts, warnings)
    if "asset_type" in entering_attrs:
        _add_asset_type_dummies(work, meta, labels, parts, warnings)
        _warn_type_floor_split(work, warnings)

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


def _meta_to_predict_options(meta: RegressionDesignMeta, req: CollectiveRegressionRequest) -> CollectivePredictOptions:
    opts = CollectivePredictOptions(floor_mode=meta.floor_mode, max_floor=meta.max_floor)
    opts.contract_period_reference = meta.time_reference
    opts.contract_periods = sorted(set(([meta.time_reference] if meta.time_reference else [])
        + [c.removeprefix("time_") for c in meta.column_labels if c.startswith("time_")]))

    if req.variables.exclusive_area and "exclusive_area" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["exclusive_area"]
        opts.exclusive_area = ContinuousRange(name="exclusive_area", min=lo, max=hi)
    if req.variables.building_age and "building_age" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["building_age"]
        opts.building_age = ContinuousRange(name="building_age", min=lo, max=hi)
    if req.variables.floor and "floor" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["floor"]
        opts.floor = ContinuousRange(name="floor", min=lo, max=hi)

    if req.variables.dong and (meta.dong_categories or meta.dong_options):
        opts.dongs = [o.dong for o in meta.dong_options] if meta.dong_options else meta.dong_categories
        opts.dong_reference = meta.dong_reference
        opts.dong_options = list(meta.dong_options)

    if req.variables.housing_subtype and meta.housing_subtype_categories:
        opts.housing_subtypes = meta.housing_subtype_categories
        opts.housing_subtype_reference = meta.housing_subtype_reference

    if "households" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["households"]
        opts.households = ContinuousRange(name="households", min=lo, max=hi)
    if "parking_per_household" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["parking_per_household"]
        opts.parking_per_household = ContinuousRange(name="parking_per_household", min=lo, max=hi)
    if "assessed_land_price" in meta.continuous_ranges:
        lo, hi = meta.continuous_ranges["assessed_land_price"]
        opts.assessed_land_price = ContinuousRange(name="assessed_land_price", min=lo, max=hi)
    if meta.structure_dummy_cols or meta.structure_reference:
        opts.structure_reference = meta.structure_reference
        refs = [meta.structure_reference] if meta.structure_reference else []
        opts.structure_groups = refs + [
            c.replace("struct_", "", 1) for c in meta.structure_dummy_cols
        ]
    if meta.asset_type_dummy_cols or meta.asset_type_reference:
        opts.asset_type_reference = meta.asset_type_reference
        refs = [meta.asset_type_reference] if meta.asset_type_reference else []
        opts.asset_types = refs + [c.replace("atype_", "", 1) for c in meta.asset_type_dummy_cols]

    _set_floor_reference_option(opts, meta)

    if len(meta.building_counts) > 1:
        for bk, cnt in sorted(meta.building_counts.items(), key=lambda x: -x[1]):
            opts.buildings.append(
                BuildingFeOption(
                    building_key=bk,
                    display_name=meta.building_labels.get(bk, bk),
                    count=cnt,
                    is_reference=(bk == meta.building_reference_key),
                    has_fe=(bk in meta.building_fe_map),
                )
            )
    return opts


# C-03 자동 제외 우선순위 (D-084). 거래시점(반기)은 면적 바로 앞, 마지막까지 유지한다.
EXCLUSION_PRIORITY: tuple[str, ...] = (
    "building_age",
    "dong_unknown",
    "dong",
    "floor",
    "contract_period",
    "exclusive_area",
)


def _exclusion_group(col: str, meta: RegressionDesignMeta) -> str | None:
    from app.regression_missing import UNKNOWN

    if col == "building_age":
        return "building_age"
    if col == "exclusive_area":
        return "exclusive_area"
    if col.startswith("time_"):
        return "contract_period"
    unknown_cols = {f"dong_{UNKNOWN}"} | {
        c for (_bk, d), c in meta.dong_fe_map.items() if d == UNKNOWN
    }
    if col in unknown_cols:
        return "dong_unknown"
    if col.startswith("dong_"):
        return "dong"
    if col == "floor" or col in set(meta.floor_dummy_cols or []) or col.startswith("floor_"):
        return "floor"
    return None


def _exclusion_reason(
    group: str, label: str, work: pd.DataFrame | None, cohort_mode: bool, has_building_fe: bool = False
) -> tuple[str, str, str]:
    """(reason_code, 표시 라벨, 사유 문구) — 0단계 보고서 §C-03 초안."""
    if group == "building_age":
        lead = "코호트 단지의 준공연도가 같아" if cohort_mode and not has_building_fe else "한 단지 안에서는"
        return (
            "age_collinear_period",
            "연식",
            f"{lead} 연식이 거래 시점과 함께 움직여 따로 추정할 수 없습니다. 연식 효과는 거래시점 계수에 포함됩니다.",
        )
    if group == "exclusive_area":
        single = False
        if work is not None and "exclusive_area" in work.columns:
            single = pd.to_numeric(work["exclusive_area"], errors="coerce").round(2).nunique() <= 1
        if single:
            return ("area_single", "면적", "이 단지는 전용면적이 한 종류라 면적 효과를 추정하지 않았습니다.")
        return ("area_collinear", "면적", "전용면적이 다른 변수와 함께 움직여 면적 효과를 따로 추정할 수 없어 뺐습니다.")
    if group == "dong_unknown":
        return (
            "dong_unknown_collinear_period",
            "동 미상",
            "동이 아직 공개되지 않은 최근 거래가 많아 ‘동 미상’ 효과를 거래시점과 구분할 수 없어 뺐습니다.",
        )
    name = label.split(" (", 1)[0]
    if group == "dong":
        return ("dong_level_collinear", name, f"{name} 거래가 특정 시점에만 있어 효과를 따로 추정할 수 없어 뺐습니다.")
    if group == "floor":
        return ("floor_level_collinear", name, f"{name} 거래가 특정 시점에만 있어 효과를 따로 추정할 수 없어 뺐습니다.")
    return ("period_level_collinear", name, f"{name} 효과를 다른 변수와 구분할 수 없어 뺐습니다.")


def auto_exclude_nonidentifiable(
    y_fit: pd.Series,
    X_const: pd.DataFrame,
    labels: dict[str, str],
    meta: RegressionDesignMeta,
    *,
    work: pd.DataFrame | None = None,
    cohort_mode: bool = False,
) -> tuple[pd.DataFrame, list[dict], dict | None]:
    """C-03 — 식별 불가 열을 우선순위대로 한 열씩 빼고 rank를 다시 본다.

    식별 불가 열이 속한 그룹 중 우선순위가 가장 높은 그룹의 열 하나를 뺀다.
    우선순위 밖 열(단지 FE·속성 등)만 남으면 멈춘다(기존 식별 경고 유지).
    식별 가능 설계는 그대로 돌려준다(identifiability=None).
    """
    from app.regression_identifiability import design_rank, lstsq_r_squared, nonidentifiable_columns

    yv = pd.to_numeric(y_fit, errors="coerce").to_numpy(dtype=float)
    mask = np.isfinite(yv) & np.isfinite(X_const.to_numpy(dtype=float)).all(axis=1)
    cur = X_const
    arr = cur.to_numpy(dtype=float)[mask]
    rank0 = design_rank(arr)
    cols0 = cur.shape[1]
    if rank0 >= cols0:
        return X_const, [], None
    r2_before = lstsq_r_squared(yv[mask], arr)
    order = {g: i for i, g in enumerate(EXCLUSION_PRIORITY)}
    excluded: list[dict] = []
    for _ in range(cols0):
        arr = cur.to_numpy(dtype=float)[mask]
        bad = [c for c in nonidentifiable_columns(arr, [str(c) for c in cur.columns]) if c != "const"]
        if not bad:
            break
        ranked = sorted(
            (order[g], c, g) for c in bad if (g := _exclusion_group(c, meta)) is not None
        )
        if not ranked:
            break
        _o, col, group = ranked[0]
        code, lab, msg = _exclusion_reason(
            group, labels.get(col, col), work, cohort_mode, has_building_fe=bool(meta.building_fe_map)
        )
        excluded.append(dict(variable=group, label=lab, reason_code=code, message=msg, column=col))
        cur = cur.drop(columns=[col])
    arr = cur.to_numpy(dtype=float)[mask]
    ident = dict(
        rank_before=int(rank0),
        rank_after=int(design_rank(arr)),
        cols_before=int(cols0),
        cols_after=int(cur.shape[1]),
        r_squared_before=r2_before,
        r_squared_after=lstsq_r_squared(yv[mask], arr),
    )
    return cur, excluded, ident


R2_TOLERANCE = 1e-6

# 임대(rent)는 같은 엔진을 쓰지만 집합 1단계 범위 밖이라 자동 제외를 끈다(별도 결정 전까지 현행 유지).
_AUTO_EXCLUDE: ContextVar[bool] = ContextVar("collective_auto_exclude", default=True)


@contextmanager
def auto_exclusion_disabled():
    token = _AUTO_EXCLUDE.set(False)
    try:
        yield
    finally:
        _AUTO_EXCLUDE.reset(token)


def _fit_regression(
    y: pd.Series,
    X: pd.DataFrame,
    labels: dict[str, str],
    meta: RegressionDesignMeta,
    req: CollectiveRegressionRequest,
    base_warnings: list[str],
    *, observations: pd.DataFrame | None = None,
    cohort_mode: bool = False,
) -> tuple[sm.regression.linear_model.RegressionResultsWrapper | None, CollectiveRegressionResponse]:
    if X.empty:
        return None, CollectiveRegressionResponse(
            building_key="",
            display_name="",
            n=len(y),
            warnings=base_warnings + ["선택 변수 없음"],
        )

    X_const = sm.add_constant(X, has_constant="add")
    model_type = req.model_type
    if model_type == "log" and (y <= 0).any():
        base_warnings = base_warnings + ["price≤0 거래가 있어 선형모델로 대체"]
        model_type = "linear"
    y_fit = np.log(y) if model_type == "log" else y
    excluded: list[dict] = []
    ident: dict | None = None
    if _AUTO_EXCLUDE.get():
        X_const, excluded, ident = auto_exclude_nonidentifiable(
            y_fit, X_const, labels, meta, work=observations, cohort_mode=cohort_mode
        )
    X = X_const.drop(columns=["const"], errors="ignore")
    try:
        model = sm.OLS(y_fit, X_const, missing="drop").fit()
    except Exception as exc:
        return None, CollectiveRegressionResponse(
            building_key="",
            display_name="",
            n=len(y),
            warnings=base_warnings + [f"회귀 실패: {exc}"],
        )

    from app.regression_sample_judge import blank_unidentified_effects, judge_exog, sample_notes

    warnings = list(base_warnings)
    if ident is not None:
        r0, r1 = ident.get("r_squared_before"), ident.get("r_squared_after")
        if r0 is not None and r1 is not None and abs(r0 - r1) > R2_TOLERANCE:
            warnings.append(f"자동 제외 전후 R²가 다릅니다({r0:.6f} → {r1:.6f}). 제외 결과를 확인해 주세요.")
    verdict = judge_exog(model.model.exog)
    notes = sample_notes(verdict)
    if verdict.tier == "blocked":
        return None, CollectiveRegressionResponse(
            building_key="",
            display_name="",
            n=int(model.nobs),
            warnings=warnings + notes,
        )
    warnings.extend(notes)

    metrics = fit_model_price_metrics(y, X_const, model, model_type, meta)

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
    comparison = _build_model_comparison(y, X_const, meta)
    from app.regression_contracts import build_analysis_context
    analysis_rows = pd.concat([y.rename("price"), X], axis=1).loc[model.model.data.row_labels]
    if observations is not None and "transaction_id" in observations.columns:
        analysis_rows["transaction_id"] = observations.loc[analysis_rows.index, "transaction_id"]
    return model, CollectiveRegressionResponse(
        analysis=build_analysis_context(request=req, rows=analysis_rows, coefficients=coefs,
            source_rows=observations.loc[analysis_rows.index] if observations is not None else None,
            variable_states=meta.variable_states,
            reference_categories={"동": meta.dong_reference, "권리유형": meta.housing_subtype_reference,
                "단지": meta.building_labels.get(meta.building_reference_key), "구조": meta.structure_reference,
                "유형": meta.asset_type_reference, "거래시점": meta.time_reference},
            observation_unit="transaction", target="price", target_unit="만원", response_scale=model_type,
            fit_n=int(model.nobs), exog=model.model.exog, source_n=len(y), metrics=[
                dict(key="mape", role="training", scale="price", value=metrics["in_sample_mape"], n=int(model.nobs), method="in_sample"),
                dict(key="mape", role="selection_validation", scale="price", value=metrics["cv_mape"],
                    n=int(model.nobs) if metrics["cv_mape"] is not None else None, method="random_kfold_5",
                    reason=metrics["cv_diagnostics"].get("reason"), validation=metrics["cv_diagnostics"]),
            ]),
        building_key="",
        display_name="",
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
        excluded_variables=excluded,
        identifiability=ident,
    )


def _extrapolation_warnings(
    meta: RegressionDesignMeta,
    inputs: CollectiveRegressionPredictInputs,
    model_columns: set[str] | None = None,
) -> list[str]:
    warns: list[str] = []
    for key, val in [
        ("exclusive_area", inputs.exclusive_area),
        ("building_age", inputs.building_age),
        ("floor", inputs.floor),
        ("households", inputs.households),
        ("parking_per_household", inputs.parking_per_household),
        ("assessed_land_price", inputs.assessed_land_price),
    ]:
        if val is None or key not in meta.continuous_ranges:
            continue
        if model_columns is not None and key not in model_columns:
            # A continuous range can remain in metadata after C-03 removed
            # the corresponding design column. Do not warn about a value
            # that the fitted model does not use. Floor dummy designs are
            # represented by floor_* columns rather than a literal floor
            # column, so retain their existing warning behavior.
            if key != "floor" or not any(c.startswith("floor") for c in model_columns):
                continue
        lo, hi = meta.continuous_ranges[key]
        if lo is not None and val < lo:
            warns.append(f"{key}={val} — 표본 하한({lo}) 미만 (외삽)")
        if hi is not None and val > hi:
            warns.append(f"{key}={val} — 표본 상한({hi}) 초과 (외삽)")
    return warns


def _inputs_to_x_row(
    X: pd.DataFrame,
    meta: RegressionDesignMeta,
    req: CollectiveRegressionRequest,
    inputs: CollectiveRegressionPredictInputs,
) -> pd.Series:
    options = _meta_to_predict_options(meta, req)
    scoped_dongs = [o.dong for o in options.dong_options
        if not o.building_key or o.building_key == (inputs.building_key or meta.building_reference_key)]
    categories = [("housing_subtype", options.housing_subtypes, "권리유형"),
        ("structure_group", options.structure_groups, "구조"),
        ("asset_type", options.asset_types, "유형"),
        ("dong", scoped_dongs or options.dongs, "동")]
    if meta.building_reference_key:
        categories.append(("building_key", [meta.building_reference_key, *meta.building_fe_map], "단지"))
    for name, allowed, label in categories:
        value = getattr(inputs, name)
        if name in ("dong", "housing_subtype"):
            shown = _as_category(value)
        else:
            shown = None if value is None else str(value).strip()
        if allowed and shown is not None and shown not in allowed:
            raise ValueError(f"모형에 포함된 {label} 값을 선택해 주세요.")
    row = {c: 0.0 for c in X.columns}
    if meta.time_reference:
        period = inputs.contract_period or meta.time_reference
        if period != meta.time_reference:
            column = f"time_{period}"
            if period not in options.contract_periods:
                raise ValueError("모형에 포함된 거래시점을 선택해 주세요.")
            if column in X.columns:
                row[column] = 1.0
    for name in ("exclusive_area", "building_age", "floor", "households", "parking_per_household", "assessed_land_price"):
        if name not in X.columns or name not in meta.continuous_ranges:
            continue
        value = getattr(inputs, name)
        if value is None or not np.isfinite(value):
            raise ValueError(f"{meta.column_labels.get(name, name)} 값을 입력해 주세요.")
        if name in ("exclusive_area", "assessed_land_price") and value <= 0:
            raise ValueError(f"{meta.column_labels.get(name, name)} 값은 0보다 커야 합니다.")
    if req.variables.exclusive_area and inputs.exclusive_area is not None:
        row["exclusive_area"] = float(inputs.exclusive_area)
    if req.variables.building_age and inputs.building_age is not None:
        row["building_age"] = float(inputs.building_age)

    floor_dummy_cols = meta.floor_dummy_cols
    if req.variables.floor and (floor_dummy_cols or meta.floor_trained_codes):
        bk = str(inputs.building_key) if inputs.building_key else ""
        mx = meta.max_floor_by_building.get(bk)
        if mx is None:
            mx = float(meta.max_floor or inputs.floor or 1)
        floor_vals = _floor_row_for_predict(
            inputs.floor, meta.floor_mode, mx, floor_dummy_cols,
            reference_code=meta.floor_reference_code, trained_codes=meta.floor_trained_codes,
        )
        for c, v in floor_vals.items():
            if c in row:
                row[c] = v

    if req.variables.dong and inputs.dong is not None:
        dong = _as_category(inputs.dong) or ""
        if meta.dong_fe_map:
            bk = str(inputs.building_key or meta.building_reference_key or "")
            ref = meta.dong_reference_by_building.get(bk)
            if dong != ref:
                col = meta.dong_fe_map.get((bk, dong))
                if col and col in row:
                    row[col] = 1.0
        elif meta.dong_reference and dong != meta.dong_reference:
            col = f"dong_{dong}"
            if col in row:
                row[col] = 1.0

    if req.variables.housing_subtype and inputs.housing_subtype is not None:
        hs = _as_category(inputs.housing_subtype) or ""
        if meta.housing_subtype_reference and hs != meta.housing_subtype_reference:
            col = f"rights_{hs}"
            if col in row:
                row[col] = 1.0

    if "households" in row and inputs.households is not None:
        row["households"] = float(inputs.households)
    if "parking_per_household" in row and inputs.parking_per_household is not None:
        row["parking_per_household"] = float(inputs.parking_per_household)
    if "assessed_land_price" in row and inputs.assessed_land_price is not None:
        row["assessed_land_price"] = float(inputs.assessed_land_price)

    if inputs.structure_group is not None and meta.structure_reference:
        sg = str(inputs.structure_group).strip()
        if sg != meta.structure_reference:
            col = f"struct_{sg}"
            if col in row:
                row[col] = 1.0

    if inputs.asset_type is not None and meta.asset_type_reference:
        at = str(inputs.asset_type).strip()
        if at != meta.asset_type_reference:
            col = f"atype_{at}"
            if col in row:
                row[col] = 1.0

    if inputs.building_key and meta.building_reference_key:
        bk = str(inputs.building_key)
        if bk != meta.building_reference_key and bk in meta.building_fe_map:
            col = meta.building_fe_map[bk]
            if col in row:
                row[col] = 1.0

    return pd.Series(row, index=X.columns)


def _categorical_drop_columns(variables) -> list[str]:
    cols: list[str] = []
    if variables.structure:
        cols.append("structure_group")
    if variables.dong:
        cols.append("dong")
    if variables.housing_subtype:
        cols.append("housing_subtype")
    if getattr(variables, "asset_type_dummy", False):
        cols.append("asset_type")
    return cols


def _without_categorical_missing(work: pd.DataFrame, req: CollectiveRegressionRequest) -> tuple[pd.DataFrame, int]:
    from app.regression_missing import drop_unknown_rows

    if req.categorical_missing != "drop":
        return work, 0
    return drop_unknown_rows(work, _categorical_drop_columns(req.variables))


def _run_regression_core(
    df: pd.DataFrame,
    req: CollectiveRegressionRequest,
    *,
    cohort_mode: bool = False,
    building_display_names: dict[str, str] | None = None,
) -> tuple[sm.regression.linear_model.RegressionResultsWrapper | None, pd.DataFrame, RegressionDesignMeta, CollectiveRegressionResponse]:
    if df.empty:
        resp = CollectiveRegressionResponse(
            building_key="",
            display_name="",
            n=0,
            warnings=["거래 표본 없음"],
        )
        return None, pd.DataFrame(), RegressionDesignMeta(), resp

    from app.regression_missing import treatment_label

    work = _prepare_work(df, req)
    work, n_excluded = _without_categorical_missing(work, req)
    n = len(work)
    if n < 5:
        resp = CollectiveRegressionResponse(
            building_key="",
            display_name="",
            n=n,
            warnings=[f"n={n} — 회귀 최소 표본 부족"],
        )
        return None, pd.DataFrame(), RegressionDesignMeta(), resp

    y, X, labels, meta, fe_warnings = _build_design_matrix(
        work,
        req,
        cohort_mode=cohort_mode,
        building_display_names=building_display_names,
    )
    model, resp = _fit_regression(y, X, labels, meta, req, fe_warnings, observations=work, cohort_mode=cohort_mode)
    if resp.analysis is not None:
        from app.regression_contracts import grouped_sample_details
        fitted_rows = work.loc[model.model.data.row_labels]
        resp.analysis.sample_groups = grouped_sample_details(df, fitted_rows, key="building_key",
            labels=meta.building_labels, reference=meta.building_reference_key, effects=meta.building_fe_map,
            attributes=("households", "parking_per_household", "assessed_land_price"))
        resp.analysis.source_n = len(df)
        resp.analysis.sample_steps = [dict(label="조회 조건에 맞는 입력 거래", n=len(df), excluded=0),
            dict(label="기본 값·이상치·범주 결측 확인 후", n=len(work), excluded=len(df)-len(work)),
            dict(label="단지·변수 자료 확인 후 적합", n=resp.n, excluded=len(work)-resp.n)]
    resp.categorical_missing = req.categorical_missing
    resp.n_excluded_missing = n_excluded
    resp.missing_treatment_label = treatment_label(req.categorical_missing, n_excluded)
    return model, X, meta, resp


def run_building_regression(
    df: pd.DataFrame,
    building_key: str,
    display_name: str,
    req: CollectiveRegressionRequest,
) -> CollectiveRegressionResponse:
    model, _, _, resp = _run_regression_core(df, req, cohort_mode=False)
    if model is not None:
        try:
            prepared = _prepare_work(df, req)
            prepared, _ = _without_categorical_missing(prepared, req)
            fitted_rows = prepared.loc[model.model.data.row_labels]
            resp.data_diagnostics = CollectiveDataDiagnostics.model_validate(
                _data_diagnostics(df, fitted_rows, model, req, resp.model_type)
            )
        except Exception:
            resp.data_diagnostics = None
    if resp.analysis is not None and model is not None and not resp.analysis.sample_groups:
        from app.regression_contracts import grouped_sample_details
        prepared = _prepare_work(df, req)
        resp.analysis.sample_groups = grouped_sample_details(df.assign(building_key=building_key),
            prepared.loc[model.model.data.row_labels].assign(building_key=building_key), key="building_key",
            labels={building_key: display_name}, attributes=("households", "parking_per_household", "assessed_land_price"))
    resp.building_key = building_key
    resp.display_name = display_name
    return _attach_model_candidates(resp, df, req, cohort_mode=False)


def _finite_xy(y: pd.Series, x: pd.DataFrame) -> tuple[pd.Series, pd.DataFrame]:
    mask = np.isfinite(y.to_numpy(dtype=float))
    if not x.empty:
        mask = mask & np.isfinite(x.to_numpy(dtype=float)).all(axis=1)
    return y.loc[mask], x.loc[mask]


def _price_mape(y: np.ndarray, pred: np.ndarray) -> float | None:
    yv = np.asarray(y, dtype=float)
    pv = np.asarray(pred, dtype=float)
    ok = np.isfinite(yv) & np.isfinite(pv) & (yv != 0)
    if int(ok.sum()) < 2:
        return None
    return round(float(np.mean(np.abs(yv[ok] - pv[ok]) / yv[ok])) * 100, 2)


def _predict_price(y_train: np.ndarray, x_train: np.ndarray, x_test: np.ndarray, model_type: str) -> np.ndarray:
    y_fit = np.log(y_train) if model_type == "log" else y_train
    model = sm.OLS(y_fit, x_train).fit()
    pred = np.asarray(model.predict(x_test), dtype=float)
    if model_type == "log":
        pred = np.exp(pred) * _duan_smearing(model.resid)
    return pred


def _with_const(x: pd.DataFrame) -> np.ndarray:
    arr = np.asarray(x, dtype=float)
    if arr.ndim != 2 or arr.shape[1] == 0:
        return np.ones((len(x), 1))
    return np.column_stack([np.ones(len(arr)), arr])


def _subject_pair_mape(
    y_before: pd.Series,
    x_before: pd.DataFrame,
    y_after: pd.Series,
    x_after: pd.DataFrame,
    subject_index: pd.Index,
    model_type: str,
) -> tuple[float | None, float | None, str]:
    """기준 단지 행만 점수로 쓴다. 검증이 가능하면 그 행의 5-fold, 아니면 표본 안."""
    common = subject_index.intersection(y_before.index).intersection(y_after.index)
    if len(common) < 5:
        return None, None, "insample"
    yb, xb = _finite_xy(y_before.loc[common], x_before.loc[common])
    ya, xa = _finite_xy(y_after.loc[yb.index], x_after.loc[yb.index])
    yb, xb = yb.loc[ya.index], xb.loc[ya.index]
    if len(yb) < 5:
        return None, None, "insample"
    xb_m = _with_const(xb)
    xa_m = _with_const(xa)
    yv = yb.to_numpy(dtype=float)
    if len(yb) < CV_MIN_N:
        pred_b = _predict_price(yv, xb_m, xb_m, model_type)
        # 이후 모형은 인근 거래를 학습에 넣고, 점수는 기준 단지 행만.
        y_all, x_all = _finite_xy(y_after, x_after)
        train_x = _with_const(x_all)
        train_y = y_all.to_numpy(dtype=float)
        pred_a = _predict_price(train_y, train_x, xa_m, model_type)
        return _price_mape(yv, pred_b), _price_mape(yv, pred_a), "insample"

    from app.regression_sample_judge import rows_are_identified

    idx = np.arange(len(yb))
    rng = np.random.default_rng(42)
    rng.shuffle(idx)
    folds = np.array_split(idx, 5)
    pred_b = np.full(len(yb), np.nan)
    pred_a = np.full(len(yb), np.nan)
    y_all, x_all = _finite_xy(y_after, x_after)
    neighbor = x_all.index.difference(yb.index)
    for fold in folds:
        if fold.size == 0:
            continue
        train_pos = np.setdiff1d(idx, fold, assume_unique=False)
        if train_pos.size <= xb_m.shape[1] + 1:
            continue
        if not rows_are_identified(xb_m[train_pos], xb_m[fold]):
            continue
        try:
            pred_b[fold] = _predict_price(yv[train_pos], xb_m[train_pos], xb_m[fold], model_type)
        except Exception:
            continue
        hold = yb.index[fold]
        after_train_idx = y_all.index.difference(hold)
        if neighbor.empty:
            after_train_idx = yb.index[train_pos]
        x_tr = x_all.loc[after_train_idx.intersection(x_all.index)]
        y_tr = y_all.loc[x_tr.index]
        if len(y_tr) <= xa_m.shape[1] + 1:
            continue
        train_after = _with_const(x_tr)
        if not rows_are_identified(train_after, xa_m[fold]):
            continue
        try:
            pred_a[fold] = _predict_price(
                y_tr.to_numpy(dtype=float),
                train_after,
                xa_m[fold],
                model_type,
            )
        except Exception:
            continue
    if not np.isfinite(pred_b).all() or not np.isfinite(pred_a).all():
        return None, None, "cv"
    return _price_mape(yv, pred_b), _price_mape(yv, pred_a), "cv"


def _slope_family(name: str) -> str | None:
    if name == "exclusive_area":
        return "area"
    if name == "floor" or name.startswith("floor_"):
        return "floor"
    if name.startswith("time_"):
        return "time"
    return None


def _coef_lookup(coefs: list[RegressionCoeff]) -> dict[str, RegressionCoeff]:
    return {c.name: c for c in coefs}


def _cohort_augmentation(
    df: pd.DataFrame,
    req: CollectiveRegressionRequest,
    subject_key: str,
    after_coefs: list[RegressionCoeff],
    *,
    model_type: str,
    building_display_names: dict[str, str] | None = None,
) -> CohortAugmentation | None:
    """단지 고정효과 모형에서, 기준 단지 거래의 전후만 비교한다."""
    work = _prepare_work(df, req)
    work, _ = _without_categorical_missing(work, req)
    if work.empty or "building_key" not in work.columns:
        return None
    keys = work["building_key"].astype(str)
    subject_mask = keys == str(subject_key)
    subject_n = int(subject_mask.sum())
    added_n = int((~subject_mask).sum())
    if subject_n < 5 or added_n < 1:
        return None
    _, entering = _resolve_entering_attrs(work.copy(), req, [])
    if entering:
        return None

    subject = work.loc[subject_mask].copy()
    y_b, x_b, labels_b, meta_b, _ = _build_design_matrix(subject, req, cohort_mode=False)
    y_a, x_a, labels_a, meta_a, _ = _build_design_matrix(
        work.copy(),
        req,
        cohort_mode=True,
        building_display_names=building_display_names,
    )
    if x_b.empty or x_a.empty:
        return None
    _, resp_b = _fit_regression(y_b, x_b, labels_b, meta_b, req, [])
    before = _coef_lookup(resp_b.coefficients)
    after = _coef_lookup(after_coefs)
    notes = ["점수는 기준 단지 거래만 사용합니다."]
    names: list[str] = []
    if "exclusive_area" in before and "exclusive_area" in after:
        names.append("exclusive_area")
    floor_b = sorted(n for n in before if _slope_family(n) == "floor")
    floor_a = sorted(n for n in after if _slope_family(n) == "floor")
    if floor_b and floor_b == floor_a:
        names.extend(floor_b)
    elif floor_b or floor_a:
        notes.append("층 구간의 기준이 달라 층 계수는 비교에서 뺐습니다.")
    if meta_b.time_reference and meta_b.time_reference == meta_a.time_reference:
        names.extend(sorted(n for n in before if n.startswith("time_") and n in after))
    elif meta_b.time_reference or meta_a.time_reference:
        notes.append("거래시점의 기준 반기가 달라 시점 계수는 비교에서 뺐습니다.")

    slopes: list[CohortSlopeShift] = []
    for name in names:
        b = before.get(name)
        a = after.get(name)
        label = (a.label if a else None) or (b.label if b else None) or name
        slopes.append(
            CohortSlopeShift(
                name=name,
                label=label,
                coef_before=None if b is None else b.coef,
                se_before=None if b is None else b.se,
                coef_after=None if a is None else a.coef,
                se_after=None if a is None else a.se,
            )
        )
    score_type = model_type if model_type in ("linear", "log") else "linear"
    mape_b, mape_a, basis = _subject_pair_mape(y_b, x_b, y_a, x_a, subject.index, score_type)
    return CohortAugmentation(
        subject_n=subject_n,
        added_n=added_n,
        mape_before=mape_b,
        mape_after=mape_a,
        metric_basis=basis,  # type: ignore[arg-type]
        slopes=slopes,
        note=" ".join(notes),
    )


def run_cohort_regression(
    df: pd.DataFrame,
    building_keys: list[str],
    display_label: str,
    req: CollectiveRegressionRequest,
    *,
    building_display_names: dict[str, str] | None = None,
) -> CollectiveRegressionResponse:
    names = building_display_names or {}
    if not names and "display_name" in df.columns and "building_key" in df.columns:
        for _, row in df.drop_duplicates("building_key").iterrows():
            names[str(row["building_key"])] = str(row.get("display_name") or row["building_key"])

    _, _, _, resp = _run_regression_core(
        df,
        req,
        cohort_mode=True,
        building_display_names=names,
    )
    if len(building_keys) > 1 and resp.n > 0 and not any("단지 FE" in w for w in resp.warnings):
        resp.warnings.insert(0, f"코호트 {len(building_keys)}개 단지 — 단지 고정효과 적용")
    resp.building_key = building_keys[0] if building_keys else ""
    resp.display_name = display_label
    if len(building_keys) > 1 and resp.n > 0 and not any("단지 FE 생략" in w for w in resp.warnings):
        try:
            resp.augmentation = _cohort_augmentation(
                df,
                req,
                building_keys[0],
                resp.coefficients,
                model_type=resp.model_type,
                building_display_names=names,
            )
        except Exception:
            resp.warnings.append("인근 단지 추가 전후 비교를 마치지 못했습니다")
    return _attach_model_candidates(
        resp,
        df,
        req,
        cohort_mode=True,
        building_display_names=names,
    )


_SEARCH_FLAGS = (
    "exclusive_area",
    "building_age",
    "floor",
    "dong",
    "housing_subtype",
    "contract_period",
    "households",
    "parking",
    "assessed_land_price",
    "structure",
    "asset_type_dummy",
)


def recommendation_pool(req: CollectiveRegressionRequest, *, cohort_mode: bool) -> list[str]:
    """모형 추천 변수 풀.

    면적·층·시점·동·연식은 사용자가 끈 변수도 후보에 넣는다.
    세대수·주차·공시지가·구조·유형은 고급에서 켠 것만 후보에 넣는다.
    """
    asset = req.asset_type
    fields = ["exclusive_area", "floor", "contract_period"]
    if asset != "presale":
        fields.insert(1, "building_age")
    if asset in ("apartment", "rowhouse"):
        fields.append("dong")
    if asset == "presale":
        fields.append("housing_subtype")
    if cohort_mode:
        v = req.variables
        for flag in ("households", "parking", "assessed_land_price", "structure", "asset_type_dummy"):
            if getattr(v, flag, False):
                fields.append(flag)
    return fields


def _spec_for_blocks(req: CollectiveRegressionRequest, blocks: list[str]) -> CollectiveRegressionSpec:
    update = {name: False for name in _SEARCH_FLAGS}
    update["floor_mode"] = req.variables.floor_mode
    for name in blocks:
        if name in update:
            update[name] = True
    return req.variables.model_copy(update=update)


def suggest_collective_regression(
    df: pd.DataFrame,
    req: CollectiveRegressionRequest,
    *,
    cohort_mode: bool = False,
    building_display_names: dict[str, str] | None = None,
) -> list[CollectiveModelCandidate]:
    """고른 거래 행은 유지하고, 변수 풀 × 선형/로그를 탐색한다."""
    from app.collective.regression.recommend import search_block_models

    pool = recommendation_pool(req, cohort_mode=cohort_mode)
    work = _prepare_work(df, req)
    if len(work) < 5:
        return []

    def build_xy(blocks: list[str]):
        variables = _spec_for_blocks(req, blocks)
        candidate_req = req.model_copy(update={"variables": variables, "model_type": "linear"})
        frame, _excluded = _without_categorical_missing(work, candidate_req)
        y, x, _labels, _meta, _warnings = _build_design_matrix(
            frame,
            candidate_req,
            cohort_mode=cohort_mode,
            building_display_names=building_display_names,
        )
        if x.empty or len(y) < 5:
            return None
        return y, x

    found = search_block_models(pool, build_xy, observations=work)
    out: list[CollectiveModelCandidate] = []
    for row in found:
        out.append(
            CollectiveModelCandidate(
                comparison=row.get("comparison"), cv_diagnostics=row.get("cv_diagnostics"),
                rank=row["rank"],
                purpose=row["purpose"],
                blocks=row["blocks"],
                variables=_spec_for_blocks(req, row["blocks"]),
                model_type=row["model_type"],
                n=row["n"],
                adj_r_squared=row.get("adj_r_squared"),
                mape=row.get("mape"),
                cv_mape=row.get("cv_mape"),
            )
        )
    return out


def _attach_model_candidates(
    resp: CollectiveRegressionResponse,
    df: pd.DataFrame,
    req: CollectiveRegressionRequest,
    *,
    cohort_mode: bool,
    building_display_names: dict[str, str] | None = None,
) -> CollectiveRegressionResponse:
    if resp.n < 5:
        return resp
    try:
        resp.model_candidates = suggest_collective_regression(
            df,
            req,
            cohort_mode=cohort_mode,
            building_display_names=building_display_names,
        )
        if not resp.model_candidates:
            resp.warnings.append("공통 유효 표본에서 비교 가능한 모형 후보를 확보하지 못했습니다.")
    except Exception:
        resp.warnings.append("모형 추천 탐색을 마치지 못했습니다")
    return resp


def _input_selects_excluded_column(
    excluded: ExcludedVariable,
    meta: RegressionDesignMeta,
    inputs: CollectiveRegressionPredictInputs,
) -> bool:
    """Return whether the supplied categorical input maps to the removed design column."""
    column = excluded.column
    if not column:
        return False
    if excluded.variable == "contract_period":
        return inputs.contract_period is not None and column == f"time_{inputs.contract_period}"
    if excluded.variable in ("dong", "dong_unknown"):
        dong = _as_category(inputs.dong)
        if dong is None:
            return False
        if meta.dong_fe_map:
            building_key = str(inputs.building_key or meta.building_reference_key or "")
            return meta.dong_fe_map.get((building_key, dong)) == column
        return column == f"dong_{dong}"
    if excluded.variable == "floor":
        if column == "floor":
            return inputs.floor is not None
        building_key = str(inputs.building_key) if inputs.building_key else ""
        max_floor = meta.max_floor_by_building.get(building_key)
        if max_floor is None:
            max_floor = float(meta.max_floor or inputs.floor or 1)
        selected = _floor_row_for_predict(
            inputs.floor,
            meta.floor_mode,
            max_floor,
            meta.floor_dummy_cols,
            reference_code=meta.floor_reference_code,
            trained_codes=meta.floor_trained_codes,
        )
        return selected.get(column, 0.0) != 0.0
    return False


def _excluded_input_notes(
    fit_resp: CollectiveRegressionResponse,
    meta: RegressionDesignMeta,
    inputs: CollectiveRegressionPredictInputs,
) -> list[str]:
    """C-03 — 자동 제외된 변수에 입력값이 있으면 반영하지 않았다고 알린다."""
    notes: list[str] = []
    for ex in fit_resp.excluded_variables or []:
        if ex.variable in ("building_age", "exclusive_area"):
            if getattr(inputs, ex.variable, None) is not None:
                notes.append(f"{ex.label} 입력은 반영하지 않았습니다 — {ex.message}")
        elif _input_selects_excluded_column(ex, meta, inputs):
            notes.append(f"{ex.label}은(는) 모형에서 제외되어 기준 범주로 계산했습니다 — {ex.message}")
    return notes


def predict_regression(
    df: pd.DataFrame,
    req: CollectiveRegressionRequest,
    inputs: CollectiveRegressionPredictInputs,
    *,
    cohort_mode: bool = False,
    building_display_names: dict[str, str] | None = None,
) -> dict:
    model, X, meta, fit_resp = _run_regression_core(
        df,
        req,
        cohort_mode=cohort_mode,
        building_display_names=building_display_names,
    )
    if model is None or X.empty:
        raise ValueError("; ".join(fit_resp.warnings) or "예측 불가 — 회귀 미추정")

    from app.regression_contracts import require_model_signature
    require_model_signature(getattr(req, "expected_model_signature", None),
        fit_resp.analysis.model_signature if fit_resp.analysis else None)

    model_columns = [name for name in model.params.index if name != "const"]
    x_row = _inputs_to_x_row(X.reindex(columns=model_columns), meta, req, inputs)
    vals: dict[str, float] = {"const": 1.0}
    vals.update(x_row.to_dict())
    x_df = pd.DataFrame([vals]).reindex(columns=model.params.index, fill_value=0.0)

    from app.regression_sample_judge import identification_note, judge_exog, prediction_is_identified, provision_note

    if not prediction_is_identified(model.model.exog, x_df.iloc[0].to_numpy()):
        raise ValueError("이 조건은 계수가 한 값으로 정해지지 않아 예측하지 않습니다.")
    interval_level = 0.95 if getattr(req, "interval_level", None) is None else float(req.interval_level)
    frame = model.get_prediction(x_df).summary_frame(alpha=1.0 - interval_level)
    row = frame.iloc[0]

    warnings = _extrapolation_warnings(meta, inputs, set(model.params.index))
    warnings.extend(_excluded_input_notes(fit_resp, meta, inputs))
    predict_verdict = judge_exog(model.model.exog)
    if predict_verdict.tier == "caution":
        warnings.insert(0, f"{provision_note(predict_verdict)} · 예측구간 넓음")
    predict_ident = identification_note(predict_verdict)
    if predict_ident:
        warnings.insert(1 if predict_verdict.tier == "caution" else 0, predict_ident)

    model_type = fit_resp.model_type
    if model_type == "log":
        # 로그모델: 평균·평균CI는 Duan smearing 보정, 예측구간(PI)은 분위수 환산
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

    exclusive = inputs.exclusive_area
    unit_hat = round(y_hat / float(exclusive), 2) if exclusive and float(exclusive) > 0 else None

    return {
        "n": fit_resp.n,
        "applied_contract_period": inputs.contract_period or meta.time_reference,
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
