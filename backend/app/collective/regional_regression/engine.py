"""집합 지역회귀 엔진 — building_stats ⋈ building_attributes, 단지 1행.

주거 단지 그레인 전용. 비주거(도로명 cluster)는 단지속성이 달라 이 모달을 쓰지 않는다.
속성이 있으면 출처(K-apt·표제부)로 빼지 않는다. 구조·시공사 결측은 미상 더미이고, 미상은 기준범주가 아니다.
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
import pandas as pd
import statsmodels.api as sm
from sqlalchemy import text
from sqlalchemy.engine import Connection
from app.regression_contracts import build_analysis_context, observation_signature, signature
from app.structure_labels import structure_display

from app.collective.asset_scope import (
    RESIDENTIAL_ASSET_TYPES,
    includes_presale,
    parse_asset_types,
    without_presale_asset_param,
)
from app.collective.building_stats_query import (
    _mart_has_addr5,
    _mart_region_where,
    latest_mart_snapshot,
    stats_as_of_label,
)
from app.collective.danji_attributes import ATTRIBUTES_TABLE, TIER_META
from app.collective.regional_regression.schemas import (
    BlockContribution,
    FittedBuildingRow,
    FunnelReason,
    FunnelStep,
    NewBuildAge0Gap,
    RegionalModelCandidate,
    RegionalRegressionPredictInputs,
    RegionalRegressionRunRequest,
    RegionalRegressionRunResponse,
    RegionalRegressionVariables,
    SampleBreakdown,
)
from app.collective.regression.engine import _duan_smearing
from app.collective.regression.presentation import enrich_regression_response
from app.collective.schemas import RegressionCoeff

# 값이 있으면 출처(K-apt vs 표제부)로 빼지 않는다. E는 이름 오탐 위험, Z·공란은 속성 없음.
USABLE_TIERS = frozenset({"A", "B", "C", "D", "F", "T", "P"})
TITLE_USABLE_TIERS = USABLE_TIERS  # 아파트·연립·오피 동일. 예전 연립 전용 별칭.
MIN_FIT_N = 20
MIN_TX = 5
WEIGHT_N0 = 10.0
HOLD_FRAC = 0.25
HOLD_MIN_N = 40
DUMMY_MIN = 5
FITTED_CAP = 400
NEWBUILD_AGE_MAX = 3.0
NEWBUILD_GAP_THIN_N = 10
ASSET_TYPE_ORDER = ("apartment", "rowhouse", "officetel")
ASSET_TYPE_LABELS = {
    "apartment": "아파트",
    "rowhouse": "연립·다세대",
    "officetel": "오피스텔",
    "presale": "분양권",
}
WEAK_NOTE = {
    "structure": "구조는 144개 시군구 실측에서 예측을 개선하지 못했습니다.",
    "builder": "시공사는 144개 시군구 실측에서 예측을 개선하지 못했습니다.",
}
LABELS = {
    "const": "절편",
    "households": "세대수",
    "max_floor": "최고층",
    "building_age": "연식",
    "parking_per_household": "세대당 주차",
    "assessed_land_price": "개별공시지가 (원/㎡, 최신 대표 필지)",
}

ModelType = Literal["linear", "log"]
WeightMode = Literal["equal", "tx"]


def _regression_asset_param(asset_type: str | None) -> str | None:
    """분양권 제외. 분양권만이면 None."""
    raw = (asset_type or "apartment").strip() or "apartment"
    return without_presale_asset_param(raw)


def _selected_regression_types(asset_type: str | None) -> list[str]:
    param = _regression_asset_param(asset_type)
    if not param:
        return []
    parsed = parse_asset_types(param, allowed=RESIDENTIAL_ASSET_TYPES)
    if parsed is None:
        return [t for t in ASSET_TYPE_ORDER]
    return [t for t in ASSET_TYPE_ORDER if t in parsed]


def _is_unified_types(types: list[str]) -> bool:
    return len(types) >= 2


KAPT_SAME_PNU_RULE = "kapt_same_pnu"


def _opt_num(v: Any) -> float | None:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(n):
        return None
    return n


def _opt_str(v: Any) -> str | None:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    s = str(v).strip()
    return s or None


def _is_usable_tier(asset_type: Any, match_tier: Any, match_rule: Any = None) -> bool:
    del asset_type  # 유형과 무관. 시그니처는 테스트·호출부 호환.
    rule = "" if match_rule is None or (isinstance(match_rule, float) and np.isnan(match_rule)) else str(match_rule).strip()
    if rule == KAPT_SAME_PNU_RULE:
        return False
    t = "" if match_tier is None or (isinstance(match_tier, float) and np.isnan(match_tier)) else str(match_tier).strip()
    if not t:
        return False
    return t in USABLE_TIERS


def _usable_tier_mask(df: pd.DataFrame) -> pd.Series:
    if df.empty or "match_tier" not in df.columns:
        return pd.Series(dtype=bool, index=df.index)
    rules = df["match_rule"] if "match_rule" in df.columns else pd.Series([None] * len(df), index=df.index)
    if "asset_type" not in df.columns:
        vals = [
            _is_usable_tier(None, t, r) for t, r in zip(df["match_tier"], rules)
        ]
        return pd.Series(vals, index=df.index)
    vals = [
        _is_usable_tier(at, t, r)
        for at, t, r in zip(df["asset_type"], df["match_tier"], rules)
    ]
    return pd.Series(vals, index=df.index)


def _tx_weights(n_tx: pd.Series) -> np.ndarray:
    n = pd.to_numeric(n_tx, errors="coerce").fillna(0).clip(lower=0).astype(float)
    w = (n / (n + WEIGHT_N0)).to_numpy()
    return np.where(np.isfinite(w) & (w > 0), w, 1e-6)


def _row_weights(work: pd.DataFrame, weight_mode: WeightMode) -> np.ndarray | None:
    if weight_mode != "tx":
        return None
    if "n_tx" not in work.columns:
        return np.ones(len(work), dtype=float)
    return _tx_weights(work["n_tx"])


def _duan_smearing_w(resid: Any, weights: np.ndarray | None) -> float:
    if weights is None:
        return _duan_smearing(resid)
    arr = np.asarray(resid, dtype=float)
    w = np.asarray(weights, dtype=float)
    m = np.isfinite(arr) & np.isfinite(w) & (w > 0)
    if not m.any():
        return 1.0
    return float(np.sum(w[m] * np.exp(arr[m])) / np.sum(w[m]))


def _orig_scale_metrics_w(
    y_price: np.ndarray,
    y_pred: np.ndarray,
    k_params: int,
    weights: np.ndarray | None,
) -> tuple[float | None, float | None, float | None]:
    y = np.asarray(y_price, dtype=float)
    p = np.asarray(y_pred, dtype=float)
    w = np.ones(y.shape, dtype=float) if weights is None else np.asarray(weights, dtype=float)
    mask = np.isfinite(y) & np.isfinite(p) & np.isfinite(w) & (w > 0)
    y, p, w = y[mask], p[mask], w[mask]
    n = y.size
    if n < 2:
        return None, None, None
    err = y - p
    wsum = float(np.sum(w))
    ybar = float(np.sum(w * y) / wsum)
    ss_res = float(np.sum(w * err**2))
    ss_tot = float(np.sum(w * (y - ybar) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else None
    adj = r2
    if r2 is not None and n - k_params - 1 > 0:
        adj = 1.0 - (1.0 - r2) * (n - 1) / (n - k_params - 1)
    nz = y != 0
    mape = (
        float(np.sum(w[nz] * np.abs(err[nz]) / y[nz]) / np.sum(w[nz])) * 100 if nz.any() else None
    )
    rmse = float(np.sqrt(np.sum(w * err**2) / wsum))
    return (
        round(adj, 5) if adj is not None else None,
        round(mape, 2) if mape is not None else None,
        round(rmse, 1) if rmse is not None else None,
    )


def _latest_snapshot_ym(conn: Connection) -> str | None:
    row = conn.execute(text(f"SELECT MAX(snapshot_ym) FROM {ATTRIBUTES_TABLE}")).scalar()
    return str(row) if row else None


def _flags(raw: Any) -> set[str]:
    if raw is None or (isinstance(raw, float) and np.isnan(raw)):
        return set()
    return {p.strip() for p in str(raw).split(",") if p.strip()}


def load_danji_frame(
    conn: Connection,
    req: RegionalRegressionRunRequest,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    as_of, _ = latest_mart_snapshot(conn)
    snap = _latest_snapshot_ym(conn)
    if as_of is None:
        raise RuntimeError("collective_building_stats 스냅샷이 없습니다")
    if not snap:
        raise RuntimeError("collective_building_attributes 스냅샷이 없습니다")

    asset_param = _regression_asset_param(req.asset_type)
    empty_cols = [
        "building_key",
        "display_name",
        "median",
        "n_tx",
        "building_year",
        "asset_type",
        "match_tier",
        "match_rule",
        "households",
        "max_floor",
        "parking_per_household",
        "approved_year",
        "structure_group",
        "builder_group",
        "attr_quality_flags",
        "assessed_land_price",
        "assessed_land_price_year",
        "assessed_land_price_pnu",
    ]
    if not asset_param:
        meta = {
            "as_of_month": as_of.isoformat(),
            "as_of_label": stats_as_of_label(as_of),
            "snapshot_ym": snap,
            "scope_label": _scope_label(req),
            "presale_only": True,
            "dropped_presale": True,
        }
        return pd.DataFrame(columns=empty_cols), meta

    region_sql, params = _mart_region_where(
        conn,
        asset_type=asset_param,
        addr1=req.addr1,
        addr2=req.addr2,
        addr3=None,
        addr3_list=req.addr3_list or None,
        addr4_list=req.addr4_list or None,
        region_codes=req.region_codes or None,
        region_code_level=req.region_code_level,
        region_addrs=req.region_addrs or None,
        emd_code_col=None,
    )
    params["as_of"] = as_of
    params["window_years"] = int(req.window_years)
    params["snap"] = snap
    land_price_select, land_price_join = _assessed_land_price_sql(conn)
    addr5_sql = "m.addr5" if _mart_has_addr5(conn) else "NULL::varchar AS addr5"

    rows = conn.execute(
        text(
            f"""
            SELECT m.building_key, m.display_name, m.median, m.count AS n_tx,
                   m.building_year, m.addr1, m.addr2, m.addr3, m.addr4, {addr5_sql}, m.asset_type,
                   a.match_tier, a.match_rule, a.households, a.max_floor, a.parking_per_household,
                   a.approved_year, a.structure_group, a.builder_group,
                   a.attr_quality_flags,
                   {land_price_select}
            FROM collective_building_stats m
            LEFT JOIN {ATTRIBUTES_TABLE} a
              ON a.building_key = m.building_key
             AND a.asset_type = m.asset_type
             AND a.snapshot_ym = :snap
            {land_price_join}
            WHERE m.as_of_month = :as_of
              AND m.window_years = :window_years
              AND {region_sql}
            """
        ),
        params,
    ).mappings().all()

    df = pd.DataFrame(rows)
    if df.empty:
        df = pd.DataFrame(columns=empty_cols)
    else:
        as_of_year = int(as_of.year)
        appr = pd.to_numeric(df["approved_year"], errors="coerce")
        by = pd.to_numeric(df["building_year"], errors="coerce")
        vintage = appr.fillna(by)
        df["building_age"] = as_of_year - vintage
        df.loc[(df["building_age"] < 0) | (df["building_age"] > 80), "building_age"] = np.nan
        for col in (
            "households",
            "max_floor",
            "parking_per_household",
            "assessed_land_price",
            "median",
        ):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["n_tx"] = pd.to_numeric(df["n_tx"], errors="coerce").fillna(0)
        df["asset_type"] = df["asset_type"].fillna("apartment").astype(str)
        df["households_raw"] = df["households"]
        df["max_floor_raw"] = df["max_floor"]
        df["parking_raw"] = df["parking_per_household"]
        flags = df["attr_quality_flags"].map(_flags)
        df["quality_flags"] = flags
        df.loc[flags.map(lambda s: "hh_zero" in s or "scale_inconsistent" in s), "households"] = np.nan
        df.loc[flags.map(lambda s: "floor_implausible" in s or "scale_inconsistent" in s), "max_floor"] = np.nan
        df.loc[flags.map(lambda s: "parking_implausible" in s), "parking_per_household"] = np.nan
        df.loc[df["households"] <= 0, "households"] = np.nan
        df.loc[df["max_floor"] <= 0, "max_floor"] = np.nan
        df.loc[df["parking_per_household"] < 0, "parking_per_household"] = np.nan

        # SQL 조회 순서와 무관하게 같은 단지가 같은 학습·검증 표본에 들어가야 한다.
        # 기본회귀·추천·예측 재적합이 공유하는 입구에서 유형별 고유 키로 고정한다.
        df = df.sort_values(["asset_type", "building_key"], kind="stable").reset_index(drop=True)

    selected = _selected_regression_types(req.asset_type)
    dropped_presale = includes_presale(req.asset_type or "apartment")

    meta = {
        "as_of_month": as_of.isoformat(),
        "as_of_label": stats_as_of_label(as_of),
        "snapshot_ym": snap,
        "scope_label": _scope_label(req),
        "presale_only": False,
        "dropped_presale": dropped_presale,
        "regression_types": selected,
    }
    return df, meta


def _assessed_land_price_sql(conn: Connection) -> tuple[str, str]:
    """공시지가 mart가 아직 없는 환경에서도 기존 회귀를 계속 동작시킨다."""
    exists = conn.execute(
        text("SELECT to_regclass(:table_name)"),
        {"table_name": "public.collective_building_assessed_land_price"},
    ).scalar()
    if not exists:
        return (
            "NULL::numeric AS assessed_land_price, "
            "NULL::smallint AS assessed_land_price_year, "
            "NULL::char(19) AS assessed_land_price_pnu",
            "",
        )
    return (
        "lp.assessed_land_price, lp.assessed_land_price_year, "
        "lp.representative_pnu AS assessed_land_price_pnu",
        """
            LEFT JOIN collective_building_assessed_land_price lp
              ON lp.building_key = m.building_key
             AND lp.asset_type = m.asset_type
        """,
    )


def _scope_label(req: RegionalRegressionRunRequest) -> str:
    bits = [req.addr1, req.addr2]
    if req.addr3_list:
        bits.append("·".join(req.addr3_list[:4]) + ("…" if len(req.addr3_list) > 4 else ""))
    if req.addr4_list:
        bits.append(f"읍면동 {len(req.addr4_list)}곳")
    if req.region_codes:
        bits.append(f"인접 {len(req.region_codes)}곳")
    elif req.region_addrs:
        n_addr = len([a for a in req.region_addrs if str(a).strip()])
        if n_addr:
            bits.append(f"선택 읍면동 {n_addr}곳")
    types = _selected_regression_types(req.asset_type)
    if types:
        bits.append("·".join(ASSET_TYPE_LABELS.get(t, t) for t in types))
    bits.append(f"{req.window_years}년 창")
    return " · ".join(b for b in bits if b)


def _collapse_dummy(series: pd.Series, *, min_n: int = DUMMY_MIN) -> pd.Series:
    from app.regression_missing import normalize_categories

    s = normalize_categories(series)
    counts = s.value_counts()
    rare = set(counts[counts < min_n].index) - {"미상"}
    if rare:
        s = s.where(~s.isin(rare), "기타")
    return s


def _pick_dummy_ref(raw: pd.Series) -> str:
    """기준 = 가장 많은 실제 범주. 미상은 기준이 되지 않는다. 실제 범주가 없으면 미상."""
    from app.regression_missing import pick_reference

    ref = pick_reference(raw)
    if ref:
        return ref
    return "미상" if (raw.astype(str) == "미상").any() else ""


class _CategorySupport:
    """학습 표본에서 한 번 정한 범주. 검증·선택 목록·예측이 같은 목록을 쓴다."""

    def __init__(
        self,
        *,
        structure_levels: tuple[str, ...] | None = None,
        structure_ref: str | None = None,
        builder_levels: tuple[str, ...] | None = None,
        builder_ref: str | None = None,
        type_levels: tuple[str, ...] | None = None,
        type_ref: str | None = None,
        region_levels: tuple[str, ...] | None = None,
        region_ref: str | None = None,
    ) -> None:
        self.structure_levels = structure_levels
        self.structure_ref = structure_ref
        self.builder_levels = builder_levels
        self.builder_ref = builder_ref
        self.type_levels = type_levels
        self.type_ref = type_ref
        self.region_levels = region_levels
        self.region_ref = region_ref

    def design_kwargs(self) -> dict[str, Any]:
        kw: dict[str, Any] = {}
        if self.structure_levels is not None:
            kw["struct_levels"] = list(self.structure_levels)
            kw["struct_ref"] = self.structure_ref
        if self.builder_levels is not None:
            kw["builder_levels"] = list(self.builder_levels)
            kw["builder_ref"] = self.builder_ref
        if self.type_levels is not None:
            kw["type_levels"] = list(self.type_levels)
            kw["type_ref"] = self.type_ref
        if self.region_levels and self.region_ref:
            kw["region_levels"] = list(self.region_levels)
            kw["region_ref"] = self.region_ref
        return kw


def _category_support(
    train: pd.DataFrame,
    v: RegionalRegressionVariables,
    *,
    region_levels: list[str] | None,
    region_ref: str | None,
) -> _CategorySupport:
    """희소 구조·시공사는 학습 건수로만 ‘기타’에 묶는다. 지역·유형은 학습에 있는 값만 남긴다."""
    structure_levels = structure_ref = None
    if v.structure and "structure_group" in train.columns:
        raw = _collapse_dummy(train["structure_group"])
        structure_levels = tuple(sorted({str(value) for value in raw.unique()}))
        structure_ref = _pick_dummy_ref(raw) or None
    builder_levels = builder_ref = None
    if v.builder and "builder_group" in train.columns:
        raw = _collapse_dummy(train["builder_group"])
        builder_levels = tuple(sorted({str(value) for value in raw.unique()}))
        builder_ref = _pick_dummy_ref(raw) or None
    type_levels = type_ref = None
    if v.asset_type_dummy and "asset_type" in train.columns:
        present = {
            str(value).strip()
            for value in train["asset_type"].dropna().unique()
            if str(value).strip() and str(value).strip() not in {"nan", "None"}
        }
        levels = [t for t in ASSET_TYPE_ORDER if t in present]
        levels.extend(sorted(t for t in present if t not in levels))
        type_levels = tuple(levels)
        type_ref = _asset_type_ref(levels) if levels else None
    kept_regions = region_kept_ref = None
    if region_levels and region_ref and "region_group" in train.columns:
        present = set(train["region_group"].fillna("").astype(str).str.strip())
        kept = [lv for lv in region_levels if lv == region_ref or lv in present]
        kept_regions = tuple(kept)
        region_kept_ref = region_ref
    return _CategorySupport(
        structure_levels=structure_levels,
        structure_ref=structure_ref,
        builder_levels=builder_levels,
        builder_ref=builder_ref,
        type_levels=type_levels,
        type_ref=type_ref,
        region_levels=kept_regions,
        region_ref=region_kept_ref,
    )


def _holdout_unseen_reason(
    work: pd.DataFrame,
    hold_idx: pd.Index,
    support: _CategorySupport,
) -> str | None:
    """검증에만 있는 범주를 학습 규칙으로 채점한 사실. 오차 계산 자체는 막지 않는다."""
    if len(hold_idx) == 0:
        return None
    hold = work.loc[hold_idx]
    from app.regression_missing import normalize_categories

    flagged = pd.Series(False, index=hold.index)
    parts: list[str] = []

    def take(mask: pd.Series, noun: str, treatment: str) -> None:
        nonlocal flagged
        count = int(mask.sum())
        if count <= 0:
            return
        flagged = flagged | mask.reindex(hold.index, fill_value=False)
        parts.append(f"{noun} {count}곳은 {treatment}로")

    if support.structure_levels is not None and "structure_group" in hold.columns:
        learned = set(support.structure_levels)
        outside = ~normalize_categories(hold["structure_group"]).isin(learned)
        treatment = "'기타'" if "기타" in learned else f"기준 구조({support.structure_ref or '기준'})"
        take(outside, "구조", treatment)
    if support.builder_levels is not None and "builder_group" in hold.columns:
        learned = set(support.builder_levels)
        outside = ~normalize_categories(hold["builder_group"]).isin(learned)
        treatment = "'기타'" if "기타" in learned else f"기준 시공사({support.builder_ref or '기준'})"
        take(outside, "시공사", treatment)
    if support.type_levels is not None and "asset_type" in hold.columns:
        learned = set(support.type_levels)
        raw = hold["asset_type"].fillna("").astype(str).str.strip()
        outside = ~raw.isin(learned)
        label = ASSET_TYPE_LABELS.get(support.type_ref or "", support.type_ref or "기준")
        take(outside, "유형", f"기준 유형({label})")
    if support.region_levels is not None and "region_group" in hold.columns:
        learned = set(support.region_levels)
        raw = hold["region_group"].fillna("").astype(str).str.strip()
        outside = ~raw.isin(learned)
        take(outside, "지역", f"기준 지역({_region_label(support.region_ref or '')})")
    unseen = int(flagged.sum())
    if unseen <= 0:
        return None
    eligible = len(hold)
    percent = round(100 * unseen / eligible)
    return (
        f"검증 {eligible}곳 중 {unseen}곳({percent}%)은 학습하지 않은 범주입니다. "
        + ", ".join(parts)
        + " 채점했습니다."
    )


MATCH_REASON_ORDER = (
    "no_attr",
    "tier_Z",
    "tier_E",
    "kapt_same_pnu",
    "tier_P",
    "tier_T",
    "tier_D",
    "tier_F",
)
VAR_REASON_ORDER = (
    "no_price",
    "households_flag",
    "households_missing",
    "max_floor_flag",
    "max_floor_missing",
    "building_age_missing",
    "parking_flag",
    "parking_missing",
    "assessed_land_price_missing",
    "structure_missing",
    "builder_missing",
    "other",
)


def _tier_drop_reason(tier: Any) -> tuple[str, str]:
    t = "" if tier is None or (isinstance(tier, float) and np.isnan(tier)) else str(tier).strip()
    if not t:
        return "no_attr", "단지정보 없음 (K-apt 미연결)"
    meta = TIER_META.get(t, {})
    label = meta.get("label") or f"매칭 {t}"
    return f"tier_{t}", f"매칭 {t} · {label}"


def _drop_reason_for_row(row: pd.Series) -> tuple[str, str]:
    rule = row.get("match_rule")
    r = "" if rule is None or (isinstance(rule, float) and pd.isna(rule)) else str(rule).strip()
    if r == KAPT_SAME_PNU_RULE:
        return "kapt_same_pnu", "같은 지번 K-apt 공유 · 단지 전체 세대수"
    return _tier_drop_reason(row.get("match_tier"))


def _var_drop_reason(row: pd.Series, v: RegionalRegressionVariables) -> tuple[str, str]:
    """사용 가능 매칭인데 적합에서 빠진 한 행의 첫 사유. 한 행은 한 칸만 탄다."""
    flags: set[str] = row["quality_flags"] if isinstance(row.get("quality_flags"), set) else _flags(row.get("attr_quality_flags"))
    median = row.get("median")
    if pd.isna(median):
        return "no_price", "단가 없음"
    try:
        if float(median) <= 0:
            return "no_price", "단가 없음"
    except (TypeError, ValueError):
        return "no_price", "단가 없음"

    if v.households:
        if "hh_zero" in flags:
            return "households_flag", "세대수 0 (원본 이상값)"
        if "scale_inconsistent" in flags:
            return "households_flag", "세대수·동수·층수 불일치 (원본 이상값)"
        if pd.isna(row.get("households")):
            return "households_missing", "세대수 결측"

    if v.max_floor:
        if "floor_implausible" in flags:
            return "max_floor_flag", "최고층 이상값"
        if "scale_inconsistent" in flags:
            return "max_floor_flag", "세대수·동수·층수 불일치 (원본 이상값)"
        if pd.isna(row.get("max_floor")):
            return "max_floor_missing", "최고층 결측"

    if v.building_age and pd.isna(row.get("building_age")):
        return "building_age_missing", "연식 결측"

    if v.parking:
        if "parking_implausible" in flags:
            return "parking_flag", "세대당 주차 이상값"
        if pd.isna(row.get("parking_per_household")):
            return "parking_missing", "세대당 주차 결측"

    if v.assessed_land_price and pd.isna(row.get("assessed_land_price")):
        return "assessed_land_price_missing", "개별공시지가 미매칭"

    return "other", "기타"


def _count_reasons(
    pairs: list[tuple[str, str]],
    *,
    preferred: tuple[str, ...] = (),
) -> list[FunnelReason]:
    labels: dict[str, str] = {}
    counts: dict[str, int] = {}
    seen: list[str] = []
    for code, label in pairs:
        if code not in counts:
            seen.append(code)
            labels[code] = label
            counts[code] = 0
        counts[code] += 1
    ordered = [c for c in preferred if c in counts] + [c for c in seen if c not in preferred]
    return [FunnelReason(code=c, label=labels[c], n=counts[c]) for c in ordered]


def _category_unknown_mask(df: pd.DataFrame, columns: list[str]) -> pd.Series:
    from app.regression_missing import UNKNOWN, normalize_categories

    if df.empty or not columns:
        return pd.Series(False, index=df.index)
    unknown = pd.Series(False, index=df.index)
    for column in columns:
        if column not in df.columns:
            continue
        unknown = unknown | (normalize_categories(df[column]) == UNKNOWN)
    return unknown


def build_sample_funnel(
    df: pd.DataFrame,
    v: RegionalRegressionVariables,
    *,
    train_idx: pd.Index,
    hold_idx: pd.Index,
    min_tx: int = MIN_TX,
    categorical_missing: str = "keep_unknown",
    category_columns: list[str] | None = None,
) -> SampleBreakdown:
    """원본 단지 → 매칭 → 숫자·범주 결측 → 최종 분석 표본 → 학습/hold. hold 는 탈락이 아니다."""
    n_pool = int(len(df))
    if n_pool == 0 or "match_tier" not in df.columns:
        empty = SampleBreakdown(
            n_pool=n_pool,
            n_with_attributes=0,
            n_usable_tier=0,
            n_analysis=0,
            n_fit=int(len(train_idx)),
            n_hold=int(len(hold_idx)),
            n_missing_attr=0,
            n_weak_tier=0,
            n_no_price=0,
            funnel=[FunnelStep(code="pool", label="원본 단지", n=n_pool, kind="remain")],
        )
        return empty

    has_attr = df["match_tier"].notna()
    usable = _usable_tier_mask(df)
    elig = _eligible_mask(df, v, min_tx=min_tx)
    n_usable = int(usable.sum())
    n_fit = int(len(train_idx))
    n_hold = int(len(hold_idx))

    n_tx = pd.to_numeric(df["n_tx"], errors="coerce").fillna(0) if "n_tx" in df.columns else pd.Series(0, index=df.index)
    thin = usable & (n_tx < min_tx)
    n_thin = int(thin.sum())
    after_thin = usable & ~thin
    var_drop_mask = after_thin & ~elig
    n_var_drop = int(var_drop_mask.sum())
    cat_cols = category_columns or []
    unknown = (
        _category_unknown_mask(df, cat_cols)
        if categorical_missing == "drop"
        else pd.Series(False, index=df.index)
    )
    cat_mask = elig & unknown
    n_cat = int(cat_mask.sum())
    overlap = int((var_drop_mask & unknown).sum()) if categorical_missing == "drop" else 0
    n_analysis = int((elig & ~cat_mask).sum())

    match_pairs = [_drop_reason_for_row(row) for _, row in df.loc[~usable].iterrows()]
    var_pairs = [_var_drop_reason(row, v) for _, row in df.loc[var_drop_mask].iterrows()]
    cat_pairs = [("cat_unknown", "범주 미상")] * n_cat
    thin_pairs: list[tuple[str, str]] = []
    if n_thin:
        if "asset_type" in df.columns:
            for at, cnt in df.loc[thin, "asset_type"].fillna("apartment").astype(str).value_counts().items():
                label = ASSET_TYPE_LABELS.get(at, at)
                thin_pairs.extend([(f"thin_{at}", label)] * int(cnt))
        else:
            thin_pairs.append(("thin_tx", f"거래 {min_tx}건 미만"))

    funnel = [
        FunnelStep(code="pool", label="원본 단지", n=n_pool, kind="remain"),
        FunnelStep(code="usable", label=_usable_funnel_label(df), n=n_usable, kind="remain"),
        FunnelStep(
            code="match_drop",
            label="매칭 불확실·불가",
            n=n_pool - n_usable,
            kind="drop",
            note=_match_drop_note(df),
            reasons=_count_reasons(match_pairs, preferred=MATCH_REASON_ORDER),
        ),
        FunnelStep(
            code="thin_tx",
            label=f"최소 거래수 미달(<{min_tx})",
            n=n_thin,
            kind="drop",
            note="창 중앙값을 단지 시세로 보기 어렵습니다. 유형과 관계없이 제외합니다.",
            reasons=_count_reasons(thin_pairs),
        ),
        FunnelStep(
            code="var_drop",
            label="숫자 결측 제외",
            n=n_var_drop,
            kind="drop",
            note=_numeric_drop_note(categorical_missing, overlap),
            reasons=_count_reasons(var_pairs, preferred=VAR_REASON_ORDER),
        ),
    ]
    if n_cat:
        funnel.append(
            FunnelStep(
                code="cat_drop",
                label="범주 결측 제외",
                n=n_cat,
                kind="drop",
                note="결측 단지 제외를 켜서, 선택한 범주가 미상인 단지를 뺐습니다.",
                reasons=_count_reasons(cat_pairs),
            )
        )
    funnel.extend(
        [
            FunnelStep(
            code="analysis",
            label="최종 분석 표본",
            n=n_analysis,
            kind="remain",
            note="학습과 hold 를 나눈 전체입니다. hold 는 탈락이 아닙니다.",
        ),
        FunnelStep(code="train", label="학습", n=n_fit, kind="split"),
        FunnelStep(code="hold", label="Holdout", n=n_hold, kind="split"),
        ]
    )

    return SampleBreakdown(
        n_pool=n_pool,
        n_with_attributes=int(has_attr.sum()),
        n_usable_tier=n_usable,
        n_analysis=n_analysis,
        n_fit=n_fit,
        n_hold=n_hold,
        n_missing_attr=int((~has_attr).sum()),
        n_weak_tier=int((has_attr & ~usable).sum()),
        n_no_price=int((pd.to_numeric(df["median"], errors="coerce").fillna(0) <= 0).sum()),
        funnel=funnel,
    )


def _numeric_drop_note(categorical_missing: str, overlap: int) -> str:
    note = "켠 숫자 변수에 값이 없는 단지입니다. 개별공시지가를 켜면 그 결측도 여기 포함됩니다."
    if categorical_missing != "drop":
        note += " 구조·시공사 결측은 미상 범주로 남고 여기서는 빠지지 않습니다."
    if overlap:
        note += f" 이 중 범주 미상도 있는 단지 {overlap}곳은 여기서 한 번만 셉니다."
    return note


def _usable_funnel_label(df: pd.DataFrame) -> str:
    del df
    return "속성 연결됨"


def _match_drop_note(df: pd.DataFrame) -> str:
    del df
    return (
        "세대수·층·구조 등 속성이 연결된 단지(K-apt A·B·C·D·F, 표제부 T, PNU 유일 P)를 넣습니다. "
        "E(이름 부분일치 오탐 위험)·Z·단지정보 없음, "
        "같은 지번 오피스텔 K-apt 공유(kapt_same_pnu, 단지 전체 세대수)는 제외합니다."
    )


def _needed_columns(v: RegionalRegressionVariables) -> list[str]:
    cols: list[str] = ["median"]
    if v.households:
        cols.append("households")
    if v.max_floor:
        cols.append("max_floor")
    if v.building_age:
        cols.append("building_age")
    if v.parking:
        cols.append("parking_per_household")
    if v.assessed_land_price:
        cols.append("assessed_land_price")
    return cols


def _region_key(addr1: str, addr2: str, leaf: str) -> str:
    return f"{addr1}|{addr2}|{leaf}"


def _leaf_names_match(leaf: str, names: set[str]) -> bool:
    cands = {leaf}
    if leaf.endswith("읍") and len(leaf) >= 2:
        cands.add(leaf[:-1] + "면")
    elif leaf.endswith("면") and len(leaf) >= 2:
        cands.add(leaf[:-1] + "읍")
    return bool(cands & names)


def assign_region_groups(df: pd.DataFrame, keys: list[str]) -> pd.Series:
    """요청한 읍면동 키로 각 행을 묶는다. 안 맞으면 첫 키(기준 지역)에 둔다."""
    from app.flat_sido_region import is_flat_sido_addr2
    from app.region_scope import parse_region_addr_keys

    triples = parse_region_addr_keys(keys)
    if not triples or df.empty:
        return pd.Series("", index=df.index, dtype=object)
    ref = _region_key(*triples[0])
    addr1 = df["addr1"].fillna("").astype(str).str.strip() if "addr1" in df.columns else pd.Series("", index=df.index)
    addr2 = df["addr2"].fillna("").astype(str).str.strip() if "addr2" in df.columns else pd.Series("", index=df.index)
    addr3 = df["addr3"].fillna("").astype(str).str.strip() if "addr3" in df.columns else pd.Series("", index=df.index)
    addr4 = df["addr4"].fillna("").astype(str).str.strip() if "addr4" in df.columns else pd.Series("", index=df.index)
    addr5 = df["addr5"].fillna("").astype(str).str.strip() if "addr5" in df.columns else pd.Series("", index=df.index)
    out: list[str] = []
    for i in df.index:
        names = {addr3.at[i], addr4.at[i], addr5.at[i]} - {""}
        hit = ref
        for a1, a2, leaf in triples:
            if addr1.at[i] != a1:
                continue
            if not is_flat_sido_addr2(a2) and addr2.at[i] != a2:
                continue
            if _leaf_names_match(leaf, names):
                hit = _region_key(a1, a2, leaf)
                break
        out.append(hit)
    return pd.Series(out, index=df.index, dtype=object)


def _region_label(key: str) -> str:
    return " ".join(part for part in str(key).split("|") if part and part != "__FLAT_SIDO__")


def _prepare_region_dummy(
    work: pd.DataFrame,
    req: RegionalRegressionRunRequest,
) -> tuple[list[str], str | None, list[str]]:
    """지역 더미를 쓸 때 기준 키와 수준, 경고를 만든다. work['region_group'] 을 채운다."""
    if not req.region_dummy:
        return [], None, []
    keys = [str(k).strip() for k in req.region_addrs if str(k).strip()]
    from app.region_scope import parse_region_addr_keys

    triples = parse_region_addr_keys(keys)
    if len(triples) < 2:
        return [], None, ["지역 더미는 읍면동이 둘 이상일 때만 넣습니다. 이번 식에는 넣지 않았습니다."]
    if work.empty or "addr1" not in work.columns:
        return [], None, ["지역을 나눌 주소가 없어 지역 더미를 넣지 않았습니다."]
    grouped = assign_region_groups(work, keys)
    work["region_group"] = grouped
    ref = _region_key(*triples[0])
    levels = [_region_key(*t) for t in triples]
    warnings: list[str] = []
    counts = grouped.value_counts()
    n_ref = int(counts.get(ref, 0))
    if n_ref < DUMMY_MIN:
        warnings.append(
            f"기준 읍면동 적합 단지가 {n_ref}곳이라 그 지역 절편이 얇습니다."
        )
    present = [lv for lv in levels if int(counts.get(lv, 0)) > 0 and lv != ref]
    if not present:
        work.drop(columns=["region_group"], inplace=True)
        return [], None, ["고른 지역에 적합 단지가 없어 지역 더미를 넣지 않았습니다."]
    for lv in levels:
        if lv == ref:
            continue
        n_lv = int(counts.get(lv, 0))
        if n_lv == 0:
            warnings.append(f"{_region_label(lv)} 적합 단지가 없어 그 지역 절편은 빠집니다.")
        elif n_lv < DUMMY_MIN:
            warnings.append(f"{_region_label(lv)} 적합 단지가 {n_lv}곳이라 그 지역 절편이 얇습니다.")
    return [lv for lv in levels if lv == ref or int(counts.get(lv, 0)) > 0], ref, warnings


def _design(
    work: pd.DataFrame,
    v: RegionalRegressionVariables,
    *,
    struct_levels: list[str] | None = None,
    builder_levels: list[str] | None = None,
    struct_ref: str | None = None,
    builder_ref: str | None = None,
    type_levels: list[str] | None = None,
    type_ref: str | None = None,
    region_levels: list[str] | None = None,
    region_ref: str | None = None,
) -> tuple[pd.DataFrame, dict[str, str], list[str]]:
    """X (no const), name→label, warnings."""
    from app.regression_missing import normalize_categories

    x = pd.DataFrame(index=work.index)
    labels: dict[str, str] = {}
    warnings: list[str] = []

    if v.households:
        x["households"] = work["households"].astype(float)
        labels["households"] = LABELS["households"]
    if v.max_floor:
        x["max_floor"] = work["max_floor"].astype(float)
        labels["max_floor"] = LABELS["max_floor"]
    if v.building_age:
        x["building_age"] = work["building_age"].astype(float)
        labels["building_age"] = LABELS["building_age"]
    if v.parking:
        x["parking_per_household"] = work["parking_per_household"].astype(float)
        labels["parking_per_household"] = LABELS["parking_per_household"]
    if v.assessed_land_price:
        x["assessed_land_price"] = work["assessed_land_price"].astype(float)
        labels["assessed_land_price"] = LABELS["assessed_land_price"]

    if region_levels and region_ref and "region_group" in work.columns:
        raw_region = work["region_group"].fillna("").astype(str).str.strip()
        raw_region = raw_region.where(raw_region.isin(region_levels), region_ref)
        region_used = 0
        for lv in region_levels:
            if lv == region_ref:
                continue
            region_used += 1
            col = f"region_{region_used}"
            x[col] = (raw_region == lv).astype(float)
            labels[col] = f"지역 {_region_label(lv)} (기준 대비)"
        if region_used:
            labels["_region_ref"] = _region_label(region_ref)
            labels["_region_ref_key"] = region_ref

    if v.asset_type_dummy and "asset_type" in work.columns:
        raw = work["asset_type"].fillna("").astype(str).str.strip()
        if type_levels is not None:
            levels = [lv for lv in type_levels if lv]
            fallback = type_ref if type_ref in levels else (levels[0] if levels else "")
            raw = raw.where(raw.isin(levels), fallback if fallback else raw)
        else:
            present = set(raw.unique())
            levels = [t for t in ASSET_TYPE_ORDER if t in present]
            levels.extend(sorted(t for t in present if t and t not in levels))
        if len(levels) >= 2:
            ref = type_ref if type_ref is not None else _asset_type_ref(levels)
            used = 0
            counts = raw.value_counts()
            for lv in levels:
                if lv == ref:
                    continue
                col = f"atype_{lv}"
                x[col] = (raw == lv).astype(float)
                labels[col] = f"유형 {ASSET_TYPE_LABELS.get(lv, lv)} (기준 대비)"
                used += 1
                n_lv = int(counts.get(lv, 0))
                if n_lv < DUMMY_MIN:
                    warnings.append(
                        f"{ASSET_TYPE_LABELS.get(lv, lv)} 표본이 {n_lv}곳뿐입니다. "
                        "유형 더미가 불안정할 수 있습니다."
                    )
            if used:
                labels["_atype_ref"] = ref
        # 한 유형만 남으면 더미를 조용히 생략 (아파트 기본값에서 경고가 나지 않게)

    if v.structure:
        if struct_levels is not None:
            raw = normalize_categories(work["structure_group"])
            raw = raw.where(raw.isin(struct_levels), "기타")
            levels = struct_levels
        else:
            raw = _collapse_dummy(work["structure_group"])
            levels = sorted(raw.unique())
        ref = struct_ref if struct_ref is not None else _pick_dummy_ref(raw)
        used = 0
        for lv in levels:
            if lv == ref:
                continue
            col = f"struct_{lv}"
            x[col] = (raw == lv).astype(float)
            labels[col] = f"구조 {structure_display(lv)} (기준 대비)"
            used += 1
        if used == 0:
            warnings.append("구조 범주가 한 종류뿐이라 더미를 넣지 않았습니다.")
        else:
            labels["_struct_ref"] = ref

    if v.builder:
        if builder_levels is not None:
            raw = normalize_categories(work["builder_group"])
            raw = raw.where(raw.isin(builder_levels), "기타")
            levels = builder_levels
        else:
            raw = _collapse_dummy(work["builder_group"])
            levels = sorted(raw.unique())
        ref = builder_ref if builder_ref is not None else _pick_dummy_ref(raw)
        used = 0
        for lv in levels:
            if lv == ref:
                continue
            col = f"builder_{lv}"
            x[col] = (raw == lv).astype(float)
            labels[col] = f"시공사 {lv} (기준 대비)"
            used += 1
        if used == 0:
            warnings.append("시공사군이 한 종류뿐이라 더미를 넣지 않았습니다.")
        else:
            labels["_builder_ref"] = ref

    return x, labels, warnings


def _asset_type_ref(levels: list[str]) -> str:
    for t in ASSET_TYPE_ORDER:
        if t in levels:
            return t
    return levels[0] if levels else "apartment"


def _reference_categories(labels: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if labels.get("_struct_ref"):
        out["structure_group"] = labels["_struct_ref"]
    if labels.get("_builder_ref"):
        out["builder_group"] = labels["_builder_ref"]
    if labels.get("_atype_ref"):
        out["asset_type"] = labels["_atype_ref"]
    if labels.get("_region_ref"):
        out["region"] = labels["_region_ref"]
    return out


def _fit_ols(
    work: pd.DataFrame,
    x: pd.DataFrame,
    *,
    model_type: ModelType,
    weight_mode: WeightMode = "equal",
    train_idx: pd.Index | None = None,
    hold_idx: pd.Index | None = None,
    category_support: _CategorySupport | None = None,
) -> dict[str, Any] | None:
    y_price_all = work["median"].astype(float)
    ok = y_price_all > 0
    work = work.loc[ok]
    x = x.loc[ok]
    if train_idx is None:
        train_idx = work.index
    else:
        train_idx = train_idx.intersection(work.index)
    train = work.loc[train_idx]
    x_train = x.loc[train_idx]
    y_price = train["median"].astype(float).to_numpy()
    if len(train) < MIN_FIT_N or x_train.shape[1] == 0:
        return None
    y_fit = np.log(y_price) if model_type == "log" else y_price
    x_const = sm.add_constant(x_train, has_constant="add")
    keep = [c for c in x_const.columns if c == "const" or float(x_const[c].std(ddof=0) or 0) > 0]
    x_const = x_const[keep]
    if x_const.shape[1] <= 1:
        return None
    w_train = _row_weights(train, weight_mode)
    try:
        if w_train is None:
            model = sm.OLS(y_fit, x_const, missing="drop").fit()
        else:
            model = sm.WLS(y_fit, x_const, weights=w_train, missing="drop").fit()
    except Exception:
        return None

    fitted_price = np.asarray(model.predict(x_const), dtype=float)
    smear = 1.0
    if model_type == "log":
        smear = _duan_smearing_w(model.resid, w_train)
        fitted_price = np.exp(fitted_price) * smear

    k = int(model.df_model)
    adj, mape, rmse = _orig_scale_metrics_w(y_price, fitted_price, k, w_train)
    r2 = float(model.rsquared) if np.isfinite(model.rsquared) else None

    hold_mape = None
    validation = dict(method="random_holdout", observation_unit="complex", status="not_run",
        requested_folds=1, attempted_folds=0, completed_folds=0, eligible_n=0, evaluated_n=0,
        reason_code="not_requested", reason="이 적합에서는 별도 평가를 요청하지 않았습니다.", failures=[])
    if hold_idx is not None:
        hold_idx = hold_idx.intersection(work.index)
        validation.update(status="unavailable", eligible_n=len(hold_idx), reason_code="insufficient_evaluation_sample",
            reason=f"별도 평가 단지 {len(hold_idx)}곳으로 최소 5곳에 못 미칩니다.")
        if len(hold_idx) == 0 and len(work) < HOLD_MIN_N:
            validation.update(reason_code="insufficient_sample",
                reason=f"유효 단지 {len(work)}곳으로 분리 검증을 구성하는 기준 {HOLD_MIN_N}곳에 못 미칩니다.")
        if len(hold_idx) >= 5:
            validation["attempted_folds"] = 1
            try:
                xh = sm.add_constant(x.reindex(hold_idx), has_constant="add").reindex(
                    columns=x_const.columns, fill_value=0)
                ph = np.asarray(model.predict(xh), dtype=float)
                if model_type == "log":
                    ph = np.exp(ph) * smear
                yh = work.loc[hold_idx, "median"].astype(float).to_numpy()
                w_hold = _row_weights(work.loc[hold_idx], weight_mode)
                if ph.shape != yh.shape or not np.isfinite(ph).all() or not np.isfinite(yh).all():
                    validation.update(reason_code="invalid_prediction", reason="평가 단지 전체의 유한한 예측값을 확보하지 못했습니다.")
                else:
                    _, hold_mape, _ = _orig_scale_metrics_w(yh, ph, k, w_hold)
                    if hold_mape is not None and np.isfinite(hold_mape):
                        validation.update(status="available", completed_folds=1, evaluated_n=len(hold_idx), reason_code=None, reason=None)
                        unseen = (
                            _holdout_unseen_reason(work, hold_idx, category_support)
                            if category_support is not None else None
                        )
                        if unseen:
                            validation.update(status="partial", reason_code="unseen_category", reason=unseen)
                    else:
                        hold_mape = None
                        validation.update(reason_code="invalid_metric", reason="분리 평가의 유한한 오차율을 계산하지 못했습니다.")
            except Exception:
                validation.update(reason_code="prediction_failure", reason="별도 평가 단지의 예측이 실패했습니다.")
            if validation["status"] != "available":
                validation["failures"] = [dict(fold=1, code=validation["reason_code"], reason=validation["reason"])]

    coefs: list[RegressionCoeff] = []
    for name in x_const.columns:
        coefs.append(
            RegressionCoeff(
                name="const" if name == "const" else name,
                label=LABELS.get(name, name),
                coef=float(model.params[name]),
                se=float(model.bse[name]) if name in model.bse else None,
                t=float(model.tvalues[name]) if name in model.tvalues else None,
                p=float(model.pvalues[name]) if name in model.pvalues else None,
            )
        )
    fp = None
    try:
        fp = float(model.f_pvalue) if model.f_pvalue is not None else None
    except Exception:
        fp = None
    n_eff = float(np.sum(w_train)) if w_train is not None else float(len(train))
    from app.regression_sample_judge import judge_exog, sample_notes

    verdict = judge_exog(model.model.exog)
    notes = sample_notes(verdict, unit="곳")
    return {
        "model": model,
        "x_cols": list(x_const.columns),
        "smear": smear,
        "y_hat": fitted_price,
        "work_index": train.index,
        "adj_r_squared": adj,
        "r_squared": round(r2, 5) if r2 is not None else None,
        "mape": mape,
        "hold_mape": hold_mape,
        "validation": validation,
        "rmse": rmse,
        "f_p_value": round(fp, 5) if fp is not None and np.isfinite(fp) else None,
        "coefficients": coefs,
        "n": int(len(train)),
        "n_effective": round(n_eff, 1),
        "weight_mode": weight_mode,
        "computable": verdict.tier != "blocked",
        "sample_notes": notes,
    }


def _eligible_mask(
    df: pd.DataFrame,
    v: RegionalRegressionVariables,
    *,
    min_tx: int = MIN_TX,
) -> pd.Series:
    if df.empty:
        return pd.Series(dtype=bool, index=df.index)
    n_tx = pd.to_numeric(df["n_tx"], errors="coerce").fillna(0) if "n_tx" in df.columns else pd.Series(0, index=df.index)
    m = (
        df["median"].notna()
        & (df["median"] > 0)
        & _usable_tier_mask(df)
        & (n_tx >= min_tx)
    )
    for col in _needed_columns(v):
        if col == "median":
            continue
        m = m & df[col].notna()
    return m


def _split_hold(index: pd.Index, *, seed: int = 42) -> tuple[pd.Index, pd.Index]:
    n = len(index)
    if n < HOLD_MIN_N:
        return index, index[:0]
    rng = np.random.default_rng(seed)
    perm = rng.permutation(n)
    n_hold = max(int(round(n * HOLD_FRAC)), 8)
    hold = index[perm[:n_hold]]
    train = index[perm[n_hold:]]
    if len(train) < MIN_FIT_N:
        return index, index[:0]
    return train, hold


def _newbuild_age0_gap(
    work: pd.DataFrame,
    x: pd.DataFrame,
    fitted: dict[str, Any],
    *,
    model_type: ModelType,
) -> NewBuildAge0Gap | None:
    """현재 적합식에 연식=0을 넣은 예측 vs 이 표본 0~3년 실제. 보정용이 아님.

    hold 분할과 무관하게 적격 단지 전부에 식을 적용한다(식 계수는 train).
    연식 변수가 식에 없으면 None.
    """
    if "building_age" not in x.columns:
        return None
    idx = work.index.intersection(x.index)
    if len(idx) == 0:
        return NewBuildAge0Gap(n_0_3=0, n_0_1=0, thin=True)
    x0 = x.loc[idx].copy()
    x0["building_age"] = 0.0
    x0c = sm.add_constant(x0, has_constant="add").reindex(columns=fitted["x_cols"], fill_value=0.0)
    raw0 = np.asarray(fitted["model"].predict(x0c), dtype=float)
    smear = float(fitted.get("smear") or 1.0)
    yhat0 = np.exp(raw0) * smear if model_type == "log" else raw0
    y = pd.to_numeric(work.loc[idx, "median"], errors="coerce").to_numpy(dtype=float)
    age = pd.to_numeric(work.loc[idx, "building_age"], errors="coerce").to_numpy(dtype=float)
    ok = np.isfinite(y) & (y > 0) & np.isfinite(yhat0) & (yhat0 > 0) & np.isfinite(age)
    y, yhat0, age = y[ok], yhat0[ok], age[ok]
    m03 = age <= NEWBUILD_AGE_MAX
    n03 = int(m03.sum())
    n01 = int((age <= 1).sum())
    if n03 == 0:
        return NewBuildAge0Gap(n_0_3=0, n_0_1=n01, thin=True)
    yy, zz = y[m03], yhat0[m03]
    err0 = (yy - zz) / yy
    return NewBuildAge0Gap(
        n_0_3=n03,
        n_0_1=n01,
        median_residual_pct=round(float(np.median(err0) * 100), 1),
        mean_residual_pct=round(float(err0.mean() * 100), 1),
        underpred_share_pct=round(float((yy > zz).mean() * 100), 1),
        thin=n03 < NEWBUILD_GAP_THIN_N,
    )


def _price_intervals(
    model: Any,
    x1c: pd.DataFrame,
    *,
    model_type: ModelType,
    smear: float,
    interval_level: float = 0.95,
) -> tuple[float, float | None, float | None, float | None, float | None]:
    """원척도 점추정 + 선택 수준 평균 CI · 개별 PI. 로그식 평균 CI는 Duan smearing."""
    x_df = x1c.reindex(columns=model.params.index, fill_value=0.0)
    raw = float(np.asarray(model.predict(x_df), dtype=float)[0])
    y_hat = float(np.exp(raw) * smear) if model_type == "log" else raw
    try:
        row = model.get_prediction(x_df).summary_frame(alpha=1.0 - interval_level).iloc[0]
        if model_type == "log":
            ci_lo = float(np.exp(float(row["mean_ci_lower"])) * smear)
            ci_hi = float(np.exp(float(row["mean_ci_upper"])) * smear)
            pi_lo = float(np.exp(float(row["obs_ci_lower"])))
            pi_hi = float(np.exp(float(row["obs_ci_upper"])))
        else:
            ci_lo = float(row["mean_ci_lower"])
            ci_hi = float(row["mean_ci_upper"])
            pi_lo = float(row["obs_ci_lower"])
            pi_hi = float(row["obs_ci_upper"])
    except Exception:  # noqa: BLE001
        return y_hat, None, None, None, None
    vals = (ci_lo, ci_hi, pi_lo, pi_hi)
    if not all(np.isfinite(v) for v in vals):
        return y_hat, None, None, None, None
    return y_hat, ci_lo, ci_hi, pi_lo, pi_hi


def _extension_comparison(work: pd.DataFrame, req: RegionalRegressionRunRequest):
    """기존 지역의 같은 holdout을 양쪽 학습에서 제외한 별도 비교 실험."""
    if not req.evaluation_region_addrs:
        return None
    from app.collective.regional_regression.schemas import RegionalExtensionComparison
    from app.flat_sido_region import is_flat_sido_addr2
    from app.region_scope import parse_region_addr_keys
    from app.regression_contracts import comparison_context
    triples = parse_region_addr_keys(req.evaluation_region_addrs)
    mask = pd.Series(False, index=work.index)
    for a1, a2, leaf in triples:
        match = work["addr1"].eq(a1)
        if not is_flat_sido_addr2(a2):
            match &= work["addr2"].eq(a2)
        match &= work.apply(lambda row: _leaf_names_match(leaf, {
            str(row.get("addr3") or ""),
            str(row.get("addr4") or ""),
            str(row.get("addr5") or ""),
        }), axis=1)
        mask |= match
    base = work.loc[mask].copy()
    before_train, hold = _split_hold(base.index)
    after_train = work.index.difference(hold, sort=False)
    if not len(hold) or len(before_train) < MIN_FIT_N:
        return RegionalExtensionComparison(status="unavailable", fit_before_n=len(before_train),
            fit_after_n=len(after_train), reason="기존 지역에 검증용 단지를 따로 둘 표본이 부족합니다.")
    base_req = req.model_copy(update={"region_addrs": req.evaluation_region_addrs})
    levels_b, ref_b, _ = _prepare_region_dummy(base, base_req)
    expanded = work.copy()
    levels_a, ref_a, _ = _prepare_region_dummy(expanded, req)
    support_b = _category_support(base.loc[before_train], req.variables, region_levels=levels_b, region_ref=ref_b)
    support_a = _category_support(expanded.loc[after_train], req.variables, region_levels=levels_a, region_ref=ref_a)
    xb, _, _ = _design(base, req.variables, **support_b.design_kwargs())
    xa, _, _ = _design(expanded, req.variables, **support_a.design_kwargs())
    before = _fit_ols(base, xb, model_type=req.model_type, weight_mode=req.weight_mode,
        train_idx=before_train, hold_idx=hold, category_support=support_b)
    after = _fit_ols(expanded, xa, model_type=req.model_type, weight_mode=req.weight_mode,
        train_idx=after_train, hold_idx=hold, category_support=support_a)
    if (
        not before or not after or not before.get("computable") or not after.get("computable")
        or before["hold_mape"] is None or after["hold_mape"] is None
    ):
        return RegionalExtensionComparison(status="unavailable", evaluation_n=len(hold),
            fit_before_n=len(before_train), fit_after_n=len(after_train), reason="두 모형의 동일 대상 검증을 모두 완료하지 못했습니다.")
    proof = comparison_context(base.loc[hold], observation_unit="complex", fit_n=len(before_train),
        evaluation_n=len(hold), method=f"same_base_holdout_seed42_{req.weight_mode}",
        role="selection_validation", split=dict(hold=observation_signature(base.loc[hold], observation_unit="complex")))
    if not proof.evaluation_signature:
        return RegionalExtensionComparison(status="unavailable", reason="평가 대상 단지를 식별할 정보가 없습니다.")
    status, reason = _extension_limit(before, after)
    return RegionalExtensionComparison(status=status, reason=reason, evaluation_n=len(hold),
        evaluation_by_type=_hold_type_counts(base.loc[hold]), fit_before_n=before["n"],
        fit_after_n=after["n"], mape_before=before["hold_mape"], mape_after=after["hold_mape"],
        evaluation_signature=proof.evaluation_signature)


def _hold_type_counts(hold: pd.DataFrame) -> dict[str, int]:
    """검증 단지가 어느 유형인지. 홀드아웃 구성은 바꾸지 않는다."""
    if hold.empty or "asset_type" not in hold.columns:
        return {}
    raw = hold["asset_type"].fillna("").astype(str).str.strip()
    raw = raw[raw != ""]
    return {str(key): int(count) for key, count in raw.value_counts().items()}


def _extension_limit(before: dict, after: dict) -> tuple[str, str | None]:
    """부분 검증은 오차를 유지하고, 정상 제공으로 올리지 않는다."""
    reasons: list[str] = []
    for fit in (before, after):
        validation = fit.get("validation") or {}
        if validation.get("status") != "partial":
            continue
        reason = validation.get("reason")
        text = str(reason) if reason else "검증에 학습하지 않은 범주가 있어 비교가 제한됩니다."
        if text not in reasons:
            reasons.append(text)
    if not reasons:
        return "available", None
    return "partial", " ".join(reasons)


def _regional_vars(blocks: list[str]) -> RegionalRegressionVariables:
    chosen = set(blocks)
    return RegionalRegressionVariables(
        households="households" in chosen,
        max_floor="max_floor" in chosen,
        building_age="building_age" in chosen,
        parking="parking" in chosen,
        structure="structure" in chosen,
        builder="builder" in chosen,
        asset_type_dummy="asset_type_dummy" in chosen,
        assessed_land_price="assessed_land_price" in chosen,
    )


def suggest_regional_regression(
    df: pd.DataFrame,
    req: RegionalRegressionRunRequest,
    *,
    unified: bool,
) -> list[RegionalModelCandidate]:
    """고른 지역의 단지 행은 유지하고, 속성 블록 × 선형/로그를 탐색한다.

    창 길이·최소 거래수·가중·읍면동 더미는 요청값을 그대로 쓴다.
    """
    from app.collective.regression.recommend import iter_block_subsets

    if df is None or df.empty:
        return []
    pool = [
        "households",
        "max_floor",
        "building_age",
        "parking",
        "structure",
        "builder",
        "assessed_land_price",
    ]
    if unified:
        pool.append("asset_type_dummy")

    indexed: list[tuple[list[str], RegionalRegressionVariables, pd.Index]] = []
    for blocks in iter_block_subsets(pool):
        variables = _regional_vars(blocks)
        try:
            elig = _eligible_mask(df, variables, min_tx=int(req.min_tx))
            work = df.loc[elig].copy()
            if req.categorical_missing == "drop":
                from app.regression_missing import drop_unknown_rows
                columns = (["structure_group"] if variables.structure else []) + (["builder_group"] if variables.builder else [])
                work, _ = drop_unknown_rows(work, columns)
            if len(work) < MIN_FIT_N:
                continue
            if len(_split_hold(work.index)[0]) < MIN_FIT_N:
                continue
        except Exception:
            continue
        indexed.append((list(blocks), variables, work.index))
    # 여러 유형이면 주차 후보가 공통 표본을 자르지 않는다. 그 표본에 주차가 없는 행이 있으면 주차 후보는 비교에서 뺀다.
    defining = indexed
    if unified:
        without_parking = [row for row in indexed if "parking" not in row[0]]
        if without_parking:
            defining = without_parking
    common = None
    for _blocks, _variables, index in defining:
        common = index if common is None else common.intersection(index, sort=False)
    if common is None or len(_split_hold(common)[0]) < MIN_FIT_N:
        return []
    designs = [
        (blocks, variables)
        for blocks, variables, index in indexed
        if not (unified and "parking" in blocks and not bool(common.isin(index).all()))
    ]
    work = df.loc[common].copy()
    train_idx, hold_idx = _split_hold(work.index)
    region_levels, region_ref, _region_warns = _prepare_region_dummy(work, req)
    from app.regression_contracts import comparison_context
    comparison = comparison_context(work, observation_unit="complex", fit_n=len(train_idx),
        evaluation_n=len(hold_idx) if len(hold_idx) else None,
        method=f"random_holdout_seed42_{req.weight_mode}" if len(hold_idx) else f"in_sample_{req.weight_mode}",
        role="selection_validation" if len(hold_idx) else "training",
        split=dict(train=observation_signature(work.loc[train_idx], observation_unit="complex"),
            hold=observation_signature(work.loc[hold_idx], observation_unit="complex")))
    best: dict[tuple, dict] = {}
    for blocks, variables in designs:
        support = _category_support(
            work.loc[train_idx], variables, region_levels=region_levels, region_ref=region_ref,
        )
        x, _labels, _design_warns = _design(work, variables, **support.design_kwargs())
        if x is None or x.empty or x.shape[1] == 0:
            continue
        sig = tuple(sorted(str(col) for col in x.columns))
        if not sig:
            continue
        for model_type in ("linear", "log"):
            try:
                fitted = _fit_ols(
                    work,
                    x,
                    model_type=model_type,  # type: ignore[arg-type]
                    weight_mode=req.weight_mode,
                    train_idx=train_idx,
                    hold_idx=hold_idx,
                    category_support=support,
                )
            except Exception:
                fitted = None
            if not fitted or not fitted.get("computable"):
                continue
            row = {
                "blocks": list(blocks),
                "model_type": model_type,
                "n": int(len(work)),
                "adj_r_squared": fitted.get("adj_r_squared"),
                "mape": fitted.get("mape"),
                "hold_mape": fitted.get("hold_mape"),
                "validation": fitted.get("validation"),
            }
            key = (sig, model_type)
            prev = best.get(key)
            if prev is not None and len(prev["blocks"]) <= len(row["blocks"]):
                continue
            best[key] = row

    rows = list(best.values())
    if not rows:
        return []

    def mape_of(row: dict) -> float:
        mape = row.get("mape")
        return float(mape) if mape is not None else float("inf")

    def pred_key(row: dict):
        hold = row.get("hold_mape")
        status = (row.get("validation") or {}).get("status")
        if hold is not None and status == "available":
            return (0, float(hold), len(row["blocks"]), mape_of(row), tuple(row["blocks"]), row["model_type"])
        if hold is not None and status == "partial":
            return (1, float(hold), len(row["blocks"]), mape_of(row), tuple(row["blocks"]), row["model_type"])
        return (2, mape_of(row), len(row["blocks"]), tuple(row["blocks"]), row["model_type"])

    def expl_key(row: dict):
        adj = row.get("adj_r_squared")
        adj_v = float(adj) if adj is not None else float("-inf")
        return (-adj_v, mape_of(row), len(row["blocks"]), tuple(row["blocks"]), row["model_type"])

    out: list[RegionalModelCandidate] = []
    for purpose, ordered in (
        ("predictive", sorted(rows, key=pred_key)),
        ("explanatory", sorted(rows, key=expl_key)),
    ):
        for rank, row in enumerate(ordered[:3], start=1):
            out.append(
                RegionalModelCandidate(
                    comparison=comparison if row.get("hold_mape") is not None else comparison.model_copy(update={"role": "training", "method": f"in_sample_{req.weight_mode}", "evaluation_n": None, "evaluation_signature": None}),
                    rank=rank,
                    purpose=purpose,  # type: ignore[arg-type]
                    blocks=list(row["blocks"]),
                    model_type=row["model_type"],
                    n=row["n"],
                    adj_r_squared=row.get("adj_r_squared"),
                    mape=row.get("mape"),
                    hold_mape=row.get("hold_mape"), validation=row.get("validation"),
                )
            )
    return out


def _with_regional_recommendation(
    resp: RegionalRegressionRunResponse,
    df: pd.DataFrame,
    req: RegionalRegressionRunRequest,
    *,
    unified: bool,
    enabled: bool,
) -> RegionalRegressionRunResponse:
    if not enabled:
        return resp
    try:
        candidates = suggest_regional_regression(df, req, unified=unified)
    except Exception:
        return resp.model_copy(
            update={"warnings": [*resp.warnings, "모형 추천 탐색을 마치지 못했습니다"]}
        )
    return resp.model_copy(update={"model_candidates": candidates,
        "warnings": resp.warnings if candidates else [*resp.warnings, "공통 유효 표본에서 비교 가능한 모형 후보를 확보하지 못했습니다."]})


def run_regional_regression(
    conn: Connection,
    req: RegionalRegressionRunRequest,
    *,
    with_recommendation: bool = True,
) -> RegionalRegressionRunResponse:
    df, meta = load_danji_frame(conn, req)
    v = req.variables
    warnings: list[str] = []
    types = list(meta.get("regression_types") or _selected_regression_types(req.asset_type))
    unified = _is_unified_types(types)

    if meta.get("presale_only"):
        warnings.append("분양권만 선택되어 지역회귀를 돌릴 수 없습니다. 매매 유형을 함께 고르세요.")
    elif meta.get("dropped_presale"):
        warnings.append("분양권은 권리 가격이라 표본에서 뺐습니다.")

    if v.assessed_land_price:
        n_land_price = int(df["assessed_land_price"].notna().sum()) if not df.empty else 0
        if n_land_price == 0:
            warnings.append("이 지역에 연결된 개별공시지가가 없습니다.")
        elif n_land_price < len(df):
            warnings.append(
                f"개별공시지가가 연결된 단지는 {n_land_price}/{len(df)}곳입니다. "
                "미연결 단지는 깔때기에서 제외됩니다."
            )

    if v.structure:
        warnings.append(WEAK_NOTE["structure"])
    if v.builder:
        warnings.append(WEAK_NOTE["builder"])
        warnings.append("시공사 결측은 미상으로 두고 단지를 빼지 않습니다. 미상은 기준 범주가 아닙니다.")
    if v.parking and not df.empty:
        n_park_na = int(df["parking_per_household"].isna().sum())
        if n_park_na:
            warnings.append(
                f"세대당 주차 값이 없는 단지가 {n_park_na}곳입니다. "
                "표제부(T)에는 주차 칸이 없어 주차를 켜면 이 단지들은 빠집니다."
            )
    elif v.parking and unified:
        warnings.append("세대당 주차는 연립·오피스텔에 거의 없습니다. 켜면 그 유형이 결측으로 빠질 수 있습니다.")

    if unified and not v.asset_type_dummy:
        warnings.append(
            "여러 유형을 한 식에 넣었지만 유형 더미가 꺼져 있습니다. "
            "아파트·오피스텔 가격 수준 차이를 통제하지 않습니다."
        )

    min_tx = int(req.min_tx)
    if min_tx < MIN_TX and req.weight_mode == "equal":
        warnings.append(
            f"최소 거래수 {min_tx}건은 시세가 얇은 단지를 넣습니다. "
            "거래수 가중을 쓰면 거래가 많은 단지에 더 무게가 갑니다."
        )

    elig = _eligible_mask(df, v, min_tx=min_tx) if not df.empty else pd.Series(dtype=bool)
    work = df.loc[elig].copy() if not df.empty else df
    from app.regression_missing import drop_unknown_rows, treatment_label

    n_excluded = 0
    cat_cols: list[str] = []
    if req.variables.structure:
        cat_cols.append("structure_group")
    if req.variables.builder:
        cat_cols.append("builder_group")
    if req.categorical_missing == "drop" and not work.empty:
        work, n_excluded = drop_unknown_rows(work, cat_cols)
    if unified and v.asset_type_dummy and not work.empty and "asset_type" in work.columns:
        if work["asset_type"].astype(str).nunique() < 2:
            warnings.append(
                "기본통계는 여러 유형이지만 적합 표본에 한 유형만 남아 유형 더미를 넣지 않았습니다."
            )
    train_idx, hold_idx = _split_hold(work.index)

    sample = build_sample_funnel(
        df,
        v,
        train_idx=train_idx,
        hold_idx=hold_idx,
        min_tx=min_tx,
        categorical_missing=req.categorical_missing,
        category_columns=cat_cols,
    )

    if len(train_idx) < MIN_FIT_N:
        warnings.append(
            f"적합 단지가 {len(train_idx)}곳뿐입니다. 최소 {MIN_FIT_N}곳이 필요합니다. "
            "결측으로 빠지는 연속변수를 끄거나, 최소 거래수를 낮추거나, "
            "같은 시군구의 인접 읍·면·동을 추가해 보세요."
        )
        return _with_regional_recommendation(
            RegionalRegressionRunResponse(
                n=len(train_idx),
                model_type=req.model_type,
                weight_mode=req.weight_mode,
                warnings=warnings,
                sample=sample,
                as_of_month=meta.get("as_of_month"),
                snapshot_ym=meta.get("snapshot_ym"),
                scope_label=meta.get("scope_label"),
            ),
            df,
            req,
            unified=unified,
            enabled=with_recommendation,
        )

    region_levels, region_ref, region_warns = _prepare_region_dummy(work, req)
    warnings.extend(region_warns)
    support = _category_support(work.loc[train_idx], v, region_levels=region_levels, region_ref=region_ref)
    x, labels, d_warn = _design(work, v, **support.design_kwargs())
    warnings.extend(d_warn)
    fitted = _fit_ols(
        work,
        x,
        model_type=req.model_type,
        weight_mode=req.weight_mode,
        train_idx=train_idx,
        hold_idx=hold_idx,
        category_support=support,
    )
    if fitted is None:
        warnings.append("회귀를 적합하지 못했습니다. 변수가 서로 겹치거나 표본이 부족합니다.")
        return _with_regional_recommendation(
            RegionalRegressionRunResponse(
                n=len(train_idx),
                model_type=req.model_type,
                weight_mode=req.weight_mode,
                warnings=warnings,
                sample=sample,
                as_of_month=meta.get("as_of_month"),
                snapshot_ym=meta.get("snapshot_ym"),
                scope_label=meta.get("scope_label"),
            ),
            df,
            req,
            unified=unified,
            enabled=with_recommendation,
        )

    if not fitted["computable"]:
        warnings.extend(fitted["sample_notes"])
        return _with_regional_recommendation(
            RegionalRegressionRunResponse(
                n=fitted["n"],
                model_type=req.model_type,
                weight_mode=req.weight_mode,
                warnings=warnings,
                sample=sample,
                as_of_month=meta.get("as_of_month"),
                snapshot_ym=meta.get("snapshot_ym"),
                scope_label=meta.get("scope_label"),
            ),
            df,
            req,
            unified=unified,
            enabled=with_recommendation,
        )
    warnings[0:0] = fitted["sample_notes"]

    train = work.loc[fitted["work_index"]]
    if req.categorical_missing != "drop":
        from app.regression_missing import rare_unknown_warning

        rare = rare_unknown_warning(
            train,
            [(column, {"structure_group": "구조", "builder_group": "시공사"}[column]) for column in cat_cols],
            unit="곳",
        )
        if rare:
            warnings.append(rare)

    for c in fitted["coefficients"]:
        if c.name in labels:
            c.label = labels[c.name]
        elif c.name == "const":
            c.label = "절편"

    equation, enriched, price_adj = enrich_regression_response(
        fitted["coefficients"],
        target_label="단지 중앙단가", target_unit="만원/㎡",
        model_type=req.model_type,
        price_adj_r_squared=fitted["adj_r_squared"],
    )
    coeffs = [RegressionCoeff(**row) if isinstance(row, dict) else row for row in enriched]

    # 표본 내 예측 (train)
    y_hat_map = dict(zip(fitted["work_index"], fitted["y_hat"]))
    rows: list[FittedBuildingRow] = []
    for i, r in train.iterrows():
        yh = y_hat_map.get(i)
        if yh is None:
            continue
        y = float(r["median"])
        ape = abs(y - float(yh)) / y * 100 if y else None
        rows.append(
            FittedBuildingRow(
                building_key=str(r["building_key"]),
                display_name=str(r["display_name"] or ""),
                transaction_n=int(r["n_tx"]) if pd.notna(r.get("n_tx")) else None,
                address=" ".join(str(r[col]).strip() for col in ("addr1", "addr2", "addr3", "addr4")
                    if col in r and pd.notna(r[col]) and str(r[col]).strip()) or None,
                y=round(y, 1),
                y_hat=round(float(yh), 1),
                ape=round(ape, 1) if ape is not None else None,
                asset_type=str(r["asset_type"]) if "asset_type" in r and pd.notna(r["asset_type"]) else None,
                assessed_land_price=(
                    round(float(r["assessed_land_price"]), 1)
                    if "assessed_land_price" in r and pd.notna(r["assessed_land_price"])
                    else None
                ),
                households=_opt_num(r.get("households")),
                max_floor=_opt_num(r.get("max_floor")),
                building_age=_opt_num(r.get("building_age")),
                parking_per_household=_opt_num(r.get("parking_per_household")),
                structure_group=_opt_str(r.get("structure_group")),
                builder_group=_opt_str(r.get("builder_group")),
                region_group=_opt_str(r.get("region_group")) if req.region_dummy else None,
            )
        )
    rows.sort(key=lambda x: x.display_name)
    rows = rows[:FITTED_CAP]

    blocks = _block_contrib(
        work, train_idx, hold_idx, v, req.model_type, req.weight_mode,
        region_levels=region_levels or None, region_ref=region_ref,
    )
    age0_gap = _newbuild_age0_gap(work, x, fitted, model_type=req.model_type)

    struct_opts = list(support.structure_levels or [])
    builder_opts = list(support.builder_levels or [])
    type_opts = list(support.type_levels or [])

    if sample.n_missing_attr:
        warnings.append(
            f"단지 정보가 없는 행 {sample.n_missing_attr}곳은 식에서 빠집니다 "
            f"(풀 {sample.n_pool}곳 중 속성 {sample.n_with_attributes}곳)."
        )
    return _with_regional_recommendation(
        RegionalRegressionRunResponse(
        n=fitted["n"],
        extension_comparison=_extension_comparison(work, req),
        analysis=build_analysis_context(request=req, rows=work.loc[train_idx], coefficients=coeffs,
            reference_categories=_reference_categories(labels),
            observation_unit="complex", target="complex_median_unit_price", target_unit="만원/㎡",
            response_scale=req.model_type, fit_n=fitted["n"], exog=fitted["model"].model.exog,
            source_n=len(df), metrics=[
                dict(key="mape", role="training", scale="unit_price", value=fitted["mape"], n=len(train_idx), method="in_sample"),
                dict(key="mape", role="selection_validation", scale="unit_price", value=fitted["hold_mape"],
                    n=len(hold_idx) if len(hold_idx) else None, method="random_holdout_seed42",
                    evaluation_signature=signature(dict(train=observation_signature(work.loc[train_idx], observation_unit="complex"),
                        hold=observation_signature(work.loc[hold_idx], observation_unit="complex"), weight=req.weight_mode)) if len(hold_idx) else None,
                    reason=fitted["validation"].get("reason"), validation=fitted["validation"]),
            ]),
        model_type=req.model_type,
        weight_mode=req.weight_mode,
        n_effective=fitted.get("n_effective"),
        r_squared=fitted["r_squared"],
        model_adj_r_squared=float(fitted["model"].rsquared_adj),
        adj_r_squared=price_adj,
        mape=fitted["mape"],
        hold_mape=fitted["hold_mape"],
        rmse=fitted["rmse"],
        f_p_value=fitted["f_p_value"],
        equation=equation,
        coefficients=coeffs,
        warnings=warnings,
        sample=sample,
        blocks=blocks,
        fitted=rows,
        predict_options={
            "structure_group": struct_opts,
            "builder_group": builder_opts,
            "asset_type": type_opts,
        },
        reference_categories=_reference_categories(labels),
        categorical_missing=req.categorical_missing,
        n_excluded_missing=n_excluded,
        missing_treatment_label=treatment_label(req.categorical_missing, n_excluded, unit="단지"),
        as_of_month=meta.get("as_of_month"),
        snapshot_ym=meta.get("snapshot_ym"),
        scope_label=meta.get("scope_label"),
        newbuild_age0_gap=age0_gap,
        ),
        df,
        req,
        unified=unified,
        enabled=with_recommendation,
    )


def _block_contrib(
    work: pd.DataFrame,
    train_idx: pd.Index,
    hold_idx: pd.Index,
    v: RegionalRegressionVariables,
    model_type: ModelType,
    weight_mode: WeightMode,
    *,
    region_levels: list[str] | None = None,
    region_ref: str | None = None,
) -> list[BlockContribution]:
    out: list[BlockContribution] = []
    core = RegionalRegressionVariables(
        households=v.households,
        max_floor=v.max_floor,
        building_age=v.building_age,
        parking=v.parking,
        structure=False,
        builder=False,
        asset_type_dummy=v.asset_type_dummy,
        assessed_land_price=False,
    )
    train = work.loc[train_idx]
    core_support = _category_support(train, core, region_levels=region_levels, region_ref=region_ref)
    x_core, _, _ = _design(work, core, **core_support.design_kwargs())
    fit_core = _fit_ols(
        work,
        x_core,
        model_type=model_type,
        weight_mode=weight_mode,
        train_idx=train_idx,
        hold_idx=hold_idx,
        category_support=core_support,
    )
    core_hold = None
    if fit_core and fit_core.get("computable"):
        core_hold = fit_core.get("hold_mape")
        out.append(
            BlockContribution(
                block="core",
                label="규모·연식·주차",
                weak=False,
                hold_mape=core_hold,
                in_sample_mape=fit_core.get("mape"),
            )
        )

    for key, label, flag, weak, base_note in (
        (
            "assessed_land_price",
            "개별공시지가",
            v.assessed_land_price,
            False,
            "기존 핵심식에 최신 대표 필지 개별공시지가를 원값으로 추가한 비교입니다.",
        ),
        ("structure", "구조", v.structure, True, WEAK_NOTE["structure"]),
        ("builder", "시공사", v.builder, True, WEAK_NOTE["builder"]),
    ):
        if not flag:
            continue
        extra = core.model_copy(update={key: True})
        extra_support = _category_support(train, extra, region_levels=region_levels, region_ref=region_ref)
        x, _, _ = _design(work, extra, **extra_support.design_kwargs())
        fit = _fit_ols(
            work, x, model_type=model_type, weight_mode=weight_mode,
            train_idx=train_idx, hold_idx=hold_idx, category_support=extra_support,
        )
        if not fit or not fit.get("computable"):
            continue
        hm = fit.get("hold_mape")
        delta = None
        if hm is not None and core_hold is not None:
            delta = round(float(hm) - float(core_hold), 2)
        note = base_note
        if delta is not None and delta > 0:
            note = f"{note} 이 지역 hold MAPE가 핵심 블록 대비 {delta:.1f}%p 높아졌습니다."
        elif delta is not None and delta < 0:
            note = f"{note} 이 지역에서는 hold MAPE가 {abs(delta):.1f}%p 낮아졌습니다."
        out.append(
            BlockContribution(
                block=key,
                label=label,
                weak=weak,
                hold_mape=hm,
                in_sample_mape=fit.get("mape"),
                delta_mape_vs_core=delta,
                note=note,
            )
        )
    return out


def predict_regional(
    conn: Connection,
    req: RegionalRegressionRunRequest,
    inputs: RegionalRegressionPredictInputs,
) -> dict[str, Any]:
    """같은 스코프·변수로 다시 적합하고 입력 한 건을 예측한다. 표본이 작아 매번 재적합해도 부담이 없다."""
    result = run_regional_regression(conn, req, with_recommendation=False)
    from app.regression_contracts import require_model_signature
    require_model_signature(getattr(req, "expected_model_signature", None),
        result.analysis.model_signature if result.analysis else None)
    if result.n < MIN_FIT_N or not result.coefficients:
        raise ValueError(result.warnings[0] if result.warnings else "적합된 식이 없습니다")

    df, _ = load_danji_frame(conn, req)
    v = req.variables
    work = df.loc[_eligible_mask(df, v, min_tx=int(req.min_tx))].copy()
    if req.categorical_missing == "drop":
        from app.regression_missing import drop_unknown_rows
        cat_cols = (["structure_group"] if v.structure else []) + (["builder_group"] if v.builder else [])
        work, _ = drop_unknown_rows(work, cat_cols)
    train_idx, _hold = _split_hold(work.index)
    region_levels, region_ref, _region_warns = _prepare_region_dummy(work, req)
    support = _category_support(work.loc[train_idx], v, region_levels=region_levels, region_ref=region_ref)
    x, labels, _ = _design(work, v, **support.design_kwargs())
    fitted = _fit_ols(
        work, x, model_type=req.model_type, weight_mode=req.weight_mode,
        train_idx=train_idx, hold_idx=None, category_support=support,
    )
    if not fitted or not fitted.get("computable"):
        notes = (fitted or {}).get("sample_notes") or []
        raise ValueError(notes[0] if notes else "예측용 식을 적합하지 못했습니다")
    if getattr(req, "expected_model_signature", None) is not None:
        context = build_analysis_context(request={}, rows=work.loc[train_idx], coefficients=fitted["coefficients"],
            observation_unit="complex", target="complex_median_unit_price", target_unit="만원/㎡",
            response_scale=req.model_type, fit_n=fitted["n"])
        require_model_signature(req.expected_model_signature, context.model_signature)

    struct_ref = labels.get("_struct_ref")
    builder_ref = labels.get("_builder_ref")
    atype_ref = labels.get("_atype_ref")
    row = {
        "households": inputs.households,
        "max_floor": inputs.max_floor,
        "building_age": inputs.building_age,
        "parking_per_household": inputs.parking_per_household,
        "assessed_land_price": inputs.assessed_land_price,
        "structure_group": inputs.structure_group or struct_ref or "",
        "builder_group": inputs.builder_group or builder_ref or "",
        "asset_type": inputs.asset_type or atype_ref or "apartment",
        "region_group": inputs.region_group or region_ref or "",
        "median": 1.0,  # unused
        "n_tx": int(req.min_tx),
    }
    one = pd.DataFrame([row])
    struct_levels = list(support.structure_levels or [])
    builder_levels = list(support.builder_levels or [])
    type_levels = list(support.type_levels or [])
    region_levels = list(support.region_levels or [])
    for name in ("households", "max_floor", "building_age", "parking_per_household", "assessed_land_price"):
        if name not in fitted["x_cols"]:
            continue
        value = getattr(inputs, name)
        if value is None or not np.isfinite(value):
            raise ValueError(f"{LABELS.get(name, name)} 값을 입력해 주세요.")
        if value < 0 or (name in ("households", "max_floor", "assessed_land_price") and value == 0):
            raise ValueError(f"{LABELS.get(name, name)} 값의 범위를 확인해 주세요.")
    for name, allowed, label in (("structure_group", struct_levels, "구조"),
            ("builder_group", builder_levels, "건설사"),
            ("asset_type", type_levels, "유형"), ("region_group", region_levels, "지역")):
        value = getattr(inputs, name)
        if allowed and value is not None and value not in allowed:
            raise ValueError(f"모형에 포함된 {label} 값을 선택해 주세요.")
    x1, _, _ = _design(
        one,
        v,
        struct_levels=struct_levels or None,
        builder_levels=builder_levels or None,
        struct_ref=struct_ref,
        builder_ref=builder_ref,
        type_levels=type_levels or None,
        type_ref=atype_ref,
        region_levels=region_levels or None,
        region_ref=region_ref,
    )
    x1c = sm.add_constant(x1, has_constant="add").reindex(columns=fitted["x_cols"], fill_value=0)
    from app.regression_sample_judge import prediction_is_identified

    if not prediction_is_identified(fitted["model"].model.exog, x1c.iloc[0].to_numpy()):
        raise ValueError("이 조건은 계수가 한 값으로 정해지지 않아 예측하지 않습니다.")
    y_hat, ci_lo, ci_hi, pi_lo, pi_hi = _price_intervals(
        fitted["model"],
        x1c,
        model_type=req.model_type,
        smear=float(fitted.get("smear") or 1.0),
        interval_level=0.95 if getattr(req, "interval_level", None) is None else float(req.interval_level),
    )

    contrib: list[dict[str, Any]] = []
    params = fitted["model"].params
    for name in fitted["x_cols"]:
        val = float(x1c.iloc[0][name]) if name in x1c.columns else (1.0 if name == "const" else 0.0)
        coef = float(params[name])
        contrib.append(
            {
                "name": name,
                "label": labels.get(name, LABELS.get(name, name)),
                "value": val,
                "coef": coef,
                "product": coef * val,
            }
        )
    warnings = list(result.warnings)
    for i, text in enumerate(warnings):
        if text.startswith("분석 제공 기준") and "예측구간" not in text:
            warnings[i] = f"{text} · 예측구간 넓음"
            break
    return {
        "n": result.n,
        "model_type": req.model_type,
        "weight_mode": req.weight_mode,
        "y_hat": round(y_hat, 1),
        "unit": "만원/㎡",
        "ci_lower": round(ci_lo, 1) if ci_lo is not None else None,
        "ci_upper": round(ci_hi, 1) if ci_hi is not None else None,
        "pi_lower": round(pi_lo, 1) if pi_lo is not None else None,
        "pi_upper": round(pi_hi, 1) if pi_hi is not None else None,
        "interval_level": 0.95 if getattr(req, "interval_level", None) is None else float(req.interval_level),
        "warnings": warnings,
        "contributions": contrib,
    }
