"""
유료 동적 분석 API 라우터
- 복수 지역 단위(beopjungri / eupmyeondong / sigungu)·다중 조건 필터
- 매트릭스 특정 칸: 계약연도별 평균 단가(만원/㎡) 추이

핫패스 지역 조건·롤링 버킷: docs/LAND_LEDGER_QUERY_PERF.md
(`beopjungri_code = ANY` 금지 · 롤링은 원장 1회 조회 후 메모리 버킷팅)
"""

from __future__ import annotations

import hashlib
import csv
import io
import json
import logging
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.land_stats_snapshot import latest_land_stats_publication
from app.ledger_region_sql import (
    EXPAND_FILTER_YEARS_FLAG,
    beopjungri_eq_or_in,
    execute_expanding,
)
from app.v2_stats_windows import default_as_of_month_for_service, stats_ui_reference_date


def _paid_execute(db: Session, sql: str, params: dict):
    """paid 동적 SQL — region_codes / filter_years expanding IN 지원."""
    return execute_expanding(db, sql, params)

from app.analysis_base_cache import has_valid_analysis_base_cache
from app.map.selectability import load_active_beopjungri_codes
from app.feature_gates import (
    LAND_LEDGER_LINK,
    LAND_REGRESSION,
    ensure_feature,
    feature_enabled,
    gate_profile,
    require_feature,
)
from app.routers.upper_stats import _region_name
from app.matrix_rolling_buckets import (
    chart_bucket_labels_old_first_for_ref_month,
    iter_rolling_year_buckets_old_first,
)
from app.config import settings
from app.db import get_db
from app.population_query import attach_population_year_end
from app.region_canonical import expand_to_ledger_codes
from app.schemas import (
    HistogramBin,
    MatrixCell,
    MatrixCellHistogramRequest,
    MatrixCellHistogramResponse,
    LandRegressionPredictRequest,
    LandRegressionPredictResponse,
    LandRegressionRequest,
    LandRegressionResponse,
    LandRegressionSuggestResponse,
    MatrixCellTransactionItem,
    MatrixCellTransactionsExportRequest,
    MatrixCellTransactionsRequest,
    MatrixCellTransactionsResponse,
    LongTermTrendPoint,
    LongTermTrendRequest,
    LongTermTrendResponse,
    LongTermTrendSeries,
    MatrixYearlyRequest,
    MatrixYearlyResponse,
    MatrixYearlyStat,
    PaidAnalysisRequest,
    PaidAnalysisResponse,
    RegionSelectionUnit,
    StatsResult,
    YearlyTradeStat,
)
from app.stats_utils import (
    compute_stats,
    outlier_keep_mask,
    remove_outliers,
    stats_dict_from_sql_aggregates,
)

router = APIRouter(prefix="/paid", tags=["유료 분석"])

MAX_MATRIX_CELL_TX_EXPORT = 50_000

log = logging.getLogger(__name__)

CACHE_TTL_HOURS = 24


def _make_cache_key(
    req: PaidAnalysisRequest,
    *,
    as_of: date | None,
    published_at: datetime | None = None,
    gate: str = "",
) -> str:
    """`gate` = 켜진 기능 스위치(D-085). 권한별 응답이 섞이지 않게 키를 나눈다.
    빈 값(사용자 기본)은 예전 키와 같게 둬 기존 캐시를 버리지 않는다."""
    body = {
        "request": _request_stable_payload(req.model_dump(mode="json")),
        "as_of_month": as_of.isoformat() if as_of else None,
        "published_at": published_at.isoformat() if published_at else None,
    }
    if gate:
        body["feature_gate"] = gate
    payload = json.dumps(body, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _effective_paid_request(req: PaidAnalysisRequest) -> PaidAnalysisRequest:
    """
    - 연도 칩(`years` 비어 있지 않음)이 있으면 year_from/year_to는 무시한다(과거 클라이언트가 둘 다 보내도 혼선 방지).
    - 면적 직접 범위(B 모드): area_sqm_min/max 중 하나라도 있으면 area_categories는 무시한다.
    """
    updates: dict = {}

    rps = req.rolling_matrix_period_start
    rpe = req.rolling_matrix_period_end
    if (rps is None) != (rpe is None):
        raise HTTPException(status_code=422, detail="롤링 시작일과 종료일을 함께 지정해야 합니다.")
    if rps is not None and rpe is not None:
        if rps > rpe:
            raise HTTPException(status_code=422, detail="롤링 시작일은 종료일 이하여야 합니다.")
        updates["years"] = None
        updates["year_from"] = None
        updates["year_to"] = None

    ys = req.years
    if (rps is None or rpe is None) and ys is not None and len(ys) > 0:
        updates["years"] = sorted({int(y) for y in ys})
        updates["year_from"] = None
        updates["year_to"] = None

    if req.area_sqm_min is not None or req.area_sqm_max is not None:
        if req.area_categories:
            updates["area_categories"] = None

    if not updates:
        return req
    return req.model_copy(update=updates)


def _request_stable_payload(d: dict) -> dict:
    """캐시 키·로그 일관화를 위해 선택 단위 순서 고정."""

    dc = dict(d)
    sel = dc.get("region_selections") or []
    if sel:
        dc["region_selections"] = sorted(
            sel, key=lambda x: (x.get("scope_type", ""), x.get("code", ""))
        )
    rc = dc.get("region_codes")
    if rc:
        dc["region_codes"] = sorted(set(rc))
    ys = dc.get("years")
    if ys:
        dc["years"] = sorted(set(int(y) for y in ys))
    return dc


def _normalize_region_units(req: PaidAnalysisRequest) -> list[RegionSelectionUnit]:
    selections: list[RegionSelectionUnit] = []
    if req.region_selections:
        selections.extend(req.region_selections)
    if req.region_codes:
        selections.extend(
            RegionSelectionUnit(scope_type="beopjungri", code=c.strip())
            for c in req.region_codes
            if isinstance(c, str) and c.strip()
        )

    unit_key: set[tuple[str, str]] = set()
    deduped: list[RegionSelectionUnit] = []
    for u in selections:
        c = u.code.strip()
        if not c:
            continue
        k = (u.scope_type, c)
        if k in unit_key:
            continue
        unit_key.add(k)
        deduped.append(RegionSelectionUnit(scope_type=k[0], code=c))

    if not deduped:
        raise HTTPException(status_code=400, detail="지역 범위가 비어 있습니다.")
    return deduped


def expand_region_units(selections: list[RegionSelectionUnit], db: Session) -> list[str]:
    agg: set[str] = set()
    missing: list[str] = []

    beopjungri_units = [
        u.code.strip()
        for u in selections
        if u.scope_type == "beopjungri" and u.code.strip()
    ]
    if beopjungri_units:
        found = load_active_beopjungri_codes(db, beopjungri_units)
        agg.update(found)
        unresolved_beop = [c for c in sorted(set(beopjungri_units)) if c not in found]
        if unresolved_beop:
            # 8자리 읍·면·동(세종 행정동 등)이 beopjungri 로 잘못 넘어온 경우 접두/읍면동 코드로 확장
            fb_rows = db.execute(
                text(
                    """
                    SELECT DISTINCT btrim(cast(beopjungri_code AS text)) AS code,
                           LEFT(btrim(cast(beopjungri_code AS text)), 8) AS p8,
                           btrim(cast(eupmyeondong_code AS text)) AS eup
                    FROM region_codes
                    WHERE (
                        LEFT(btrim(cast(beopjungri_code AS text)), 8) = ANY(:codes)
                        OR btrim(cast(eupmyeondong_code AS text)) = ANY(:codes)
                    )
                      AND COALESCE(is_active, TRUE)
                    """
                ),
                {"codes": unresolved_beop},
            ).fetchall()
            resolved_inputs: set[str] = set()
            for r in fb_rows:
                bc = str(r._mapping["code"]).strip()
                agg.add(bc)
                p8 = str(r._mapping["p8"]).strip()
                eup = str(r._mapping["eup"]).strip()
                if p8 in unresolved_beop:
                    resolved_inputs.add(p8)
                if eup in unresolved_beop:
                    resolved_inputs.add(eup)
            for code in unresolved_beop:
                if code not in resolved_inputs:
                    missing.append(f"beopjungri:{code}")

    for u in selections:
        if u.scope_type == "beopjungri":
            continue

        code = u.code.strip()
        if not code:
            continue

        if u.scope_type == "eupmyeondong":
            rows = db.execute(
                text(
                    """
                    SELECT DISTINCT btrim(cast(beopjungri_code AS text)) AS code
                    FROM region_codes
                    WHERE btrim(cast(eupmyeondong_code AS text)) = :c
                      AND COALESCE(is_active, TRUE)
                    """
                ),
                {"c": code},
            ).fetchall()
        elif u.scope_type == "sigungu":
            rows = db.execute(
                text(
                    """
                    SELECT DISTINCT btrim(cast(beopjungri_code AS text)) AS code
                    FROM region_codes
                    WHERE btrim(cast(sigungu_code AS text)) = :c
                      AND COALESCE(is_active, TRUE)
                    """
                ),
                {"c": code},
            ).fetchall()
        else:
            raise HTTPException(
                status_code=400,
                detail=f"지원하지 않는 지역 단위입니다: {u.scope_type}",
            )

        if not rows:
            missing.append(f"{u.scope_type}:{code}")
            continue
        for r in rows:
            agg.add(str(r._mapping["code"]).strip())

    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"알 수 없거나 비활성인 행정구역 코드: {missing}",
        )
    return sorted(agg)


def _normalize_matrix_yearly_req(req_body: MatrixYearlyRequest) -> PaidAnalysisRequest:
    r = PaidAnalysisRequest(
        region_selections=req_body.region_selections,
        region_codes=req_body.region_codes,
        year_from=req_body.year_from,
        year_to=req_body.year_to,
        years=req_body.years,
        base_cache_key=req_body.base_cache_key,
        road_conditions=req_body.road_conditions,
        area_categories=req_body.area_categories,
        land_categories=req_body.land_categories,
        zone_types=req_body.zone_types,
        deal_types=req_body.deal_types,
        exclude_partial=req_body.exclude_partial,
        exclude_outlier=req_body.exclude_outlier,
        outlier_iqr_multiplier=req_body.outlier_iqr_multiplier,
        area_sqm_min=req_body.area_sqm_min,
        area_sqm_max=req_body.area_sqm_max,
        rolling_matrix_period_start=req_body.rolling_matrix_period_start,
        rolling_matrix_period_end=req_body.rolling_matrix_period_end,
        rolling_bucket_count=req_body.rolling_bucket_count,
        rolling_stats_reference_date=req_body.rolling_stats_reference_date,
    )
    return _effective_paid_request(r)


def _matrix_cell_merged_where(body: MatrixYearlyRequest, db: Session) -> tuple[str, dict]:
    """land_transactions lt 에 대해 매트릭스 한 칸(용도×지목)까지 적용한 WHERE 절과 바인딩."""
    base_req = _normalize_matrix_yearly_req(body)
    units = _normalize_region_units(base_req)
    resolved_codes = expand_region_units(units, db)
    base_cache_key = (
        body.base_cache_key
        if has_valid_analysis_base_cache(db, body.base_cache_key)
        else None
    )
    roll_ps = base_req.rolling_matrix_period_start
    roll_pe = base_req.rolling_matrix_period_end
    yf, yt, ylst = base_req.year_from, base_req.year_to, base_req.years
    if roll_ps is not None and roll_pe is not None:
        yf = None
        yt = None
        ylst = None

    base_parts, params = _build_conditions(
        resolved_codes,
        yf,
        yt,
        ylst,
        base_cache_key,
        base_req.road_conditions,
        base_req.area_categories,
        base_req.land_categories,
        base_req.zone_types,
        base_req.exclude_partial,
        base_req.deal_types,
        base_req.area_sqm_min,
        base_req.area_sqm_max,
        rolling_contract_ps=roll_ps,
        rolling_contract_pe=roll_pe,
        db=db,
    )
    mtx_sql, mtx_par = _matrix_dimension_sql(
        "lt",
        body.zone_type.strip(),
        body.land_category.strip(),
        matrix_mode=getattr(body, "matrix_mode", None) or "category",
        basic_stats_cell=body.basic_stats_cell,
        row_axis=getattr(body, "row_axis", None),
    )
    merged_params = dict(params)
    merged_params.update(mtx_par)
    merged_where = " AND ".join(base_parts + [mtx_sql])
    return merged_where, merged_params


def _matrix_dimension_sql(
    alias: str,
    zone_display: str,
    land_display: str,
    *,
    matrix_mode: str = "category",
    basic_stats_cell: bool = False,
    row_axis: str | None = None,
) -> tuple[str, dict]:
    """매트릭스 헤더 표시용 키(미지정/기타)와 DB 행 연결.

    용도군 행(`row_axis=zone_group`)이면 칸 조건은 "그 군의 용도지역 목록에 포함"이다.
    기타군은 다른 군 어디에도 없는 값(빈 값·NULL 포함)이다.
    """
    from app.jimok_group import matrix_mode_to_col_axis, normalize_group_key
    from app.zone_group import is_zone_group, normalize_zone_group_key, zone_group_sql

    param: dict = {}
    zs: list[str] = []

    zd = (zone_display or "").strip()
    if is_zone_group(row_axis):
        param["mtx_zone"] = normalize_zone_group_key(zd)
        zs.append(f"{zone_group_sql(f'{alias}.zone_type_resolved')} = :mtx_zone")
    else:
        zone_sql, param["mtx_zone"] = _matrix_label_match(
            f"{alias}.zone_type_resolved", zd, "mtx_zone", "미지정", basic_stats_cell
        )
        zs.append(zone_sql)

    ld = (land_display or "").strip()
    if matrix_mode_to_col_axis(matrix_mode) == "group":
        if ld in ("기타", "other", ""):
            zs.append(
                f"COALESCE(NULLIF(BTRIM({alias}.jimok_group_code::text), ''), 'other') = 'other'"
            )
        else:
            param["mtx_land"] = normalize_group_key(ld)
            zs.append(
                f"COALESCE(NULLIF(BTRIM({alias}.jimok_group_code::text), ''), 'other') = :mtx_land"
            )
    else:
        land_sql, param["mtx_land"] = _matrix_label_match(
            f"{alias}.land_category_resolved", ld, "mtx_land", "기타", basic_stats_cell
        )
        zs.append(land_sql)

    return " AND ".join(zs), param


def _matrix_label_match(
    column: str, label: str, key: str, missing_label: str, basic_stats_cell: bool,
) -> tuple[str, str]:
    value = f"BTRIM({column}::text)"
    if basic_stats_cell:
        # 기본 사전집계의 실제 '기타'는 빈 지목과 별개다. 원장 폴백은 빈 값을 UNKNOWN으로 묶는다.
        if label == "UNKNOWN":
            return f"COALESCE(NULLIF({value}, ''), 'UNKNOWN') = :{key}", label
        if label in ("None", "nan"):
            return f"({column} IS NULL OR {value} = :{key})", label
        return f"{value} = :{key}", label
    if label in ("", missing_label):
        return f"COALESCE(NULLIF({value}, ''), :{key}) = :{key}", missing_label
    return f"{value} = :{key}", label


def _build_conditions(
    beopjungri_codes: list[str],
    year_from: Optional[int],
    year_to: Optional[int],
    years: Optional[list[int]],
    base_cache_key: Optional[str],
    road_conditions: Optional[list[str]],
    area_categories: Optional[list[str]],
    land_categories: Optional[list[str]],
    zone_types: Optional[list[str]],
    exclude_partial: bool,
    deal_types: Optional[list[str]] = None,
    area_sqm_min: Optional[float] = None,
    area_sqm_max: Optional[float] = None,
    rolling_contract_ps: Optional[date] = None,
    rolling_contract_pe: Optional[date] = None,
    db: Session | None = None,
) -> tuple[list[str], dict]:
    conditions = [
        "lt.is_valid = TRUE",
        "lt.is_cancelled = FALSE",
        "lt.unit_price_per_sqm IS NOT NULL",
    ]
    params: dict = {}

    base_key = (base_cache_key or "").strip()
    if base_key:
        conditions.append(
            """
            lt.id IN (
                SELECT unnest(row_ids)
                FROM analysis_base_cache
                WHERE cache_key = :base_cache_key
                  AND expires_at > NOW()
            )
            """
        )
        params["base_cache_key"] = base_key
    else:
        # D-028: GIS/canonical 코드 → Master historical 포함 확장
        # (수태리 4377025626 선택 시 원장 4377034026 거래도 목록·분석에 포함)
        ledger_codes = list(beopjungri_codes)
        if db is not None and ledger_codes:
            ledger_codes = expand_to_ledger_codes(db, ledger_codes) or ledger_codes
        pred, pred_params = beopjungri_eq_or_in(
            ledger_codes, column="lt.beopjungri_code"
        )
        conditions.append(pred)
        params.update(pred_params)

    if rolling_contract_ps is not None and rolling_contract_pe is not None:
        conditions.append("lt.contract_date IS NOT NULL")
        conditions.append("lt.contract_date >= :rolling_ps")
        conditions.append("lt.contract_date <= :rolling_pe")
        params["rolling_ps"] = rolling_contract_ps
        params["rolling_pe"] = rolling_contract_pe
    elif years is not None and len(years) > 0:
        ys = sorted({int(y) for y in years})
        if len(ys) == 1:
            conditions.append("lt.contract_year = :filter_year")
            params["filter_year"] = ys[0]
        else:
            conditions.append("lt.contract_year IN :filter_years")
            params["filter_years"] = ys
            params[EXPAND_FILTER_YEARS_FLAG] = True
    else:
        if year_from is not None:
            conditions.append("lt.contract_year >= :year_from")
            params["year_from"] = year_from
        if year_to is not None:
            conditions.append("lt.contract_year <= :year_to")
            params["year_to"] = year_to
    if road_conditions:
        conditions.append("lt.road_condition = ANY(:road_conditions)")
        params["road_conditions"] = road_conditions

    use_area_span = area_sqm_min is not None or area_sqm_max is not None
    if use_area_span:
        if area_sqm_min is not None:
            conditions.append("lt.area_sqm >= :area_sqm_min")
            params["area_sqm_min"] = float(area_sqm_min)
        if area_sqm_max is not None:
            conditions.append("lt.area_sqm <= :area_sqm_max")
            params["area_sqm_max"] = float(area_sqm_max)
    elif area_categories:
        conditions.append("lt.area_category = ANY(:area_categories)")
        params["area_categories"] = area_categories

    if land_categories:
        conditions.append("lt.land_category_resolved = ANY(:land_categories)")
        params["land_categories"] = land_categories
    if zone_types:
        conditions.append("lt.zone_type_resolved = ANY(:zone_types)")
        params["zone_types"] = zone_types
    if deal_types:
        conditions.append(
            "COALESCE(NULLIF(TRIM(BOTH FROM lt.deal_type::text), ''), '중개거래') "
            "= ANY(:deal_types)"
        )
        params["deal_types"] = deal_types
    if exclude_partial:
        conditions.append("lt.is_partial_ownership = FALSE")

    return conditions, params


def _matrix_land_select_expr(*, matrix_mode: str = "category") -> str:
    """매트릭스 열축 SELECT 식 (alias land_category)."""
    from app.jimok_group import matrix_mode_to_col_axis

    if matrix_mode_to_col_axis(matrix_mode) == "group":
        return "COALESCE(NULLIF(BTRIM(lt.jimok_group_code::text), ''), 'other')"
    return "lt.land_category_resolved"


def _select_full_query(where_sql: str, *, matrix_mode: str = "category") -> str:
    from app.region_canonical import canonical_select_expr

    land_expr = _matrix_land_select_expr(matrix_mode=matrix_mode)
    code_expr = canonical_select_expr("lt")
    return f"""
        SELECT ({code_expr}) AS beopjungri_code,
               lt.zone_type_resolved  AS zone_type,
               {land_expr} AS land_category,
               lt.road_condition,
               lt.unit_price_per_sqm,
               lt.contract_year::int AS contract_year,
               lt.total_price_10k::float8 AS total_price_10k,
               lt.area_sqm::float8 AS area_sqm
        FROM land_transactions_resolved lt
        WHERE {where_sql}
    """


def _cache_row_payload(row_payload: object) -> dict | None:
    """JSONB/문자열 → dict 안전 변환."""
    if row_payload is None:
        return None
    if isinstance(row_payload, dict):
        return row_payload
    if isinstance(row_payload, str):
        try:
            decoded = json.loads(row_payload)
        except json.JSONDecodeError:
            return None
        return decoded if isinstance(decoded, dict) else None
    return None


def _invalidate_cache_key(key: str, db: Session) -> None:
    try:
        db.execute(text("DELETE FROM analysis_cache WHERE cache_key = :key"), {"key": key})
        db.commit()
    except Exception:
        db.rollback()


def _get_cache(key: str, db: Session) -> dict | None:
    """캐시 테이블 누락·권한 오류 시 조회 없이 무시하고 None."""
    try:
        row = db.execute(
            text(
                "SELECT result_json FROM analysis_cache WHERE cache_key = :key AND expires_at > NOW()"
            ),
            {"key": key},
        ).fetchone()
        if not row:
            return None
        dc = _cache_row_payload(row[0])
        if dc is None:
            log.warning(
                "analysis_cache unreadable payload (%s…), deleting",
                key[:12],
            )
            _invalidate_cache_key(key, db)
            return None

        try:
            db.execute(
                text(
                    "UPDATE analysis_cache SET hit_count = hit_count + 1 WHERE cache_key = :key"
                ),
                {"key": key},
            )
            db.commit()
        except Exception as bump_err:
            log.debug("analysis_cache hit_count bump skipped: %s", bump_err)
            db.rollback()
        return dc
    except Exception as read_err:
        log.warning("analysis_cache read skipped: %s", read_err)
        try:
            db.rollback()
        except Exception:
            pass
        return None


def _set_cache(key: str, result: dict, db: Session) -> None:
    """쓰기 실패는 로그만 — 분석 결과는 그대로 응답."""
    # DECISIONS D-005 — UTC + tz-aware 통일. PostgreSQL TIMESTAMPTZ 와 비교 시 묵시 캐스팅 위험을 없앤다.
    expires = datetime.now(timezone.utc) + timedelta(hours=CACHE_TTL_HOURS)
    try:
        db.execute(
            text(
                """
                INSERT INTO analysis_cache (cache_key, result_json, expires_at)
                VALUES (:key, CAST(:result AS jsonb), :expires)
                ON CONFLICT (cache_key) DO UPDATE SET
                    result_json = EXCLUDED.result_json,
                    expires_at = EXCLUDED.expires_at,
                    hit_count = analysis_cache.hit_count + 1
            """
            ),
            {
                "key": key,
                "result": json.dumps(result, ensure_ascii=False, default=str),
                "expires": expires,
            },
        )
        db.commit()
    except Exception as write_err:
        log.warning("analysis_cache write skipped: %s", write_err)
        try:
            db.rollback()
        except Exception:
            pass


def _linear_percentiles(arr: np.ndarray, qs: list[float]) -> np.ndarray:
    """PostgreSQL percentile_cont 와 같은 선형 보간."""
    try:
        return np.asarray(np.percentile(arr, qs, method="linear"), dtype=float)
    except TypeError:
        return np.asarray(np.percentile(arr, qs, interpolation="linear"), dtype=float)


def bucket_unit_price_summary(
    prices: list[float],
) -> tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """같은 목록의 평균·25%·중앙값·75%. 소수 첫째 자리. 빈 목록은 모두 None."""
    if not prices:
        return None, None, None, None
    arr = np.asarray(prices, dtype=float)
    mean_v = round(float(arr.mean()), 1)
    p25, med, p75 = _linear_percentiles(arr, [25, 50, 75])
    return mean_v, round(float(p25), 1), round(float(med), 1), round(float(p75), 1)


def sample_price_box(prices: list[float]) -> tuple[float, float, float, float, float]:
    """히스토그램과 같은 목록의 최소·25%·중앙값·75%·최대. 소수 첫째 자리."""
    arr = np.asarray(prices, dtype=float)
    p25, med, p75 = _linear_percentiles(arr, [25, 50, 75])
    return (
        round(float(arr.min()), 1),
        round(float(p25), 1),
        round(float(med), 1),
        round(float(p75), 1),
        round(float(arr.max()), 1),
    )


def _prices_to_stats(
    prices: list[float],
    exclude_outlier: bool,
    *,
    iqr_multiplier: float,
) -> StatsResult:
    ps = prices
    if exclude_outlier:
        ps = remove_outliers(ps, iqr_multiplier=iqr_multiplier)
    s = compute_stats(ps)
    return StatsResult(**s)


# 집계에 쓰이는 단가 열(px) 기준 표현식 (CTE base 안에서만 사용)
_AGG_ON_PX = """COUNT(*)::bigint AS n,
  AVG(px)::float8 AS mean_v,
  STDDEV_SAMP(px)::float8 AS std_v,
  MIN(px)::float8 AS min_v,
  percentile_cont(0.25) WITHIN GROUP (ORDER BY px) AS p25_v,
  percentile_cont(0.5) WITHIN GROUP (ORDER BY px) AS med_v,
  percentile_cont(0.75) WITHIN GROUP (ORDER BY px) AS p75_v,
  MAX(px)::float8 AS max_v"""


def _json_obj_maybe(v):
    """psycopg2 가 dict 또는 str 등으로 줄 때 통일."""
    if v is None:
        return None
    if isinstance(v, dict):
        return v
    if isinstance(v, str):
        return json.loads(v)
    return dict(v)


def _json_list_maybe(v) -> list:
    if v is None:
        return []
    if isinstance(v, list):
        return v
    if isinstance(v, str):
        out = json.loads(v)
        return out if isinstance(out, list) else []
    return list(v) if v else []


def _stats_result_from_agg_row(m: dict) -> StatsResult:
    n_raw = m.get("n")
    try:
        n = int(n_raw or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return StatsResult(count=0)
    d = stats_dict_from_sql_aggregates(
        n,
        m.get("mean_v"),
        m.get("std_v"),
        m.get("min_v"),
        m.get("p25_v"),
        m.get("med_v"),
        m.get("p75_v"),
        m.get("max_v"),
    )
    return StatsResult(**d)


def _ordered_analysis_years(req: PaidAnalysisRequest) -> list[int]:
    if req.years is not None and len(req.years) > 0:
        return sorted({int(y) for y in req.years})
    if req.year_from is not None and req.year_to is not None:
        a, b = int(req.year_from), int(req.year_to)
        if a <= b:
            return list(range(a, b + 1))
    return []


def _parse_by_year_agg_json(rows: list, columns: list[int]) -> list[YearlyTradeStat]:
    m: dict[int, dict] = {}
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        yr = raw.get("yr")
        if yr is None:
            continue
        try:
            y = int(yr)
        except (TypeError, ValueError):
            continue
        m[y] = raw
    out: list[YearlyTradeStat] = []
    for y in columns:
        row = m.get(y)
        if not row:
            out.append(YearlyTradeStat(year=y, count=0))
            continue
        cnt = int(row.get("cnt") or 0)
        sp = float(row.get("sum_p") or 0.0)
        sa = float(row.get("sum_a") or 0.0)
        unit = (sp / sa) if sa > 0 else None
        out.append(
            YearlyTradeStat(
                year=y,
                count=cnt,
                total_price_10k_sum=sp,
                area_sqm_sum=sa,
                unit_price_per_sqm=unit,
            )
        )
    return out


def _by_year_trade_stats_materialized(
    bucket: dict[int, list[tuple[float, float, float]]],
    *,
    columns: list[int],
    iqr_multiplier: float,
) -> list[YearlyTradeStat]:
    """연도별 (단가·총액·면적) 행 목록으로 Tukey 마스크 후 금액·면적 합산."""

    out: list[YearlyTradeStat] = []
    k = float(iqr_multiplier)
    for y in columns:
        tup = bucket.get(y) or ()
        if not tup:
            out.append(YearlyTradeStat(year=y, count=0))
            continue
        prices = [t[0] for t in tup]
        mask = outlier_keep_mask(prices, iqr_multiplier=k)
        kept = [tup[i] for i in range(len(tup)) if mask[i]]
        cnt = len(kept)
        sp = sum(t[1] for t in kept)
        sa = sum(t[2] for t in kept)
        unit = (sp / sa) if sa > 0 else None
        out.append(
            YearlyTradeStat(
                year=y,
                count=cnt,
                total_price_10k_sum=sp,
                area_sqm_sum=sa,
                unit_price_per_sqm=unit,
            )
        )
    return out


def _infer_year_columns_from_items(items: list) -> list[int]:
    ys: list[int] = []
    for it in items:
        if isinstance(it, dict) and it.get("yr") is not None:
            try:
                ys.append(int(it["yr"]))
            except (TypeError, ValueError):
                continue
    return sorted(set(ys))


def _analyze_core_materialized_rows(
    req: PaidAnalysisRequest,
    *,
    resolved_codes: list[str],
    db: Session,
) -> PaidAnalysisResponse:
    """이상치 제외 시 행 전체를 읽어 그룹별 IQR 필터 (느림, 대용량에 부적합)."""
    parts, params = _build_conditions(
        resolved_codes,
        req.year_from,
        req.year_to,
        req.years,
        req.base_cache_key,
        req.road_conditions,
        req.area_categories,
        req.land_categories,
        req.zone_types,
        req.exclude_partial,
        req.deal_types,
        req.area_sqm_min,
        req.area_sqm_max,
        rolling_contract_ps=req.rolling_matrix_period_start,
        rolling_contract_pe=req.rolling_matrix_period_end,
        db=db,
    )

    from app.jimok_group import display_land_key
    from app.zone_group import (
        composition_label,
        is_zone_group,
        zone_group_key,
        zone_group_label,
    )

    matrix_mode = getattr(req, "matrix_mode", None) or "category"
    grouped_rows = is_zone_group(getattr(req, "row_axis", None))
    query = _select_full_query(" AND ".join(parts), matrix_mode=matrix_mode)
    rows = _paid_execute(db, query, dict(params)).fetchall()

    if not rows:
        raise HTTPException(status_code=404, detail="해당 조건의 거래 데이터가 없습니다.")

    all_prices: list[float] = []
    by_region: dict[str, list[float]] = defaultdict(list)
    matrix_prices: dict[tuple[str, str], list[float]] = defaultdict(list)
    # 용도군 모드: 칸 행과 같은 순서로 원래 용도지역을 둔다(이상치 제외 뒤 구성 건수).
    matrix_zones: dict[tuple[str, str], list[str]] = defaultdict(list)
    year_bucket: dict[int, list[tuple[float, float, float]]] = defaultdict(list)

    for r in rows:
        p = float(r.unit_price_per_sqm)
        all_prices.append(p)
        bc = (str(r.beopjungri_code) if r.beopjungri_code is not None else "").strip()
        if bc:
            by_region[bc].append(p)
        zraw = "" if r.zone_type is None else str(r.zone_type).strip()
        lraw = "" if r.land_category is None else str(r.land_category).strip()
        zt = zraw if zraw else "미지정"
        if grouped_rows:
            zt = zone_group_label(zone_group_key(zraw))
        lc_raw = lraw if lraw else "기타"
        lc = display_land_key(lc_raw, matrix_mode=matrix_mode) or "기타"
        matrix_prices[(zt, lc)].append(p)
        if grouped_rows:
            matrix_zones[(zt, lc)].append(composition_label(zraw))
        try:
            cy = int(r.contract_year)
        except (TypeError, ValueError):
            cy = None
        if cy is not None:
            tp = float(r.total_price_10k or 0)
            ar_sq = float(r.area_sqm or 0)
            year_bucket[cy].append((p, tp, ar_sq))

    k = float(req.outlier_iqr_multiplier)
    ycols = _ordered_analysis_years(req)
    if not ycols:
        ycols = sorted(year_bucket.keys())
    by_year_list = _by_year_trade_stats_materialized(
        year_bucket, columns=ycols, iqr_multiplier=k
    )
    by_year_list = attach_population_year_end(
        db, region_codes=resolved_codes, items=by_year_list
    )
    total = _prices_to_stats(all_prices, req.exclude_outlier, iqr_multiplier=k)
    matrix = [
        MatrixCell(
            zone_type=z,
            land_category=c,
            stats=_prices_to_stats(ps, req.exclude_outlier, iqr_multiplier=k),
        )
        for (z, c), ps in matrix_prices.items()
    ]
    zone_extras: dict = {}
    if grouped_rows:
        comp_by_cell: dict[tuple[str, str], dict[str, int]] = {}
        for key, ps in matrix_prices.items():
            zones_here = matrix_zones[key]
            if req.exclude_outlier:
                keep = outlier_keep_mask(ps, iqr_multiplier=k)
                zones_here = [zr for zr, ok in zip(zones_here, keep) if ok]
            comp_by_cell[key] = dict(Counter(zones_here))
        matrix = [
            cell.model_copy(
                update={"zone_composition": comp_by_cell[(cell.zone_type, cell.land_category)]}
            )
            for cell in matrix
        ]
        zone_extras = _zone_group_response_extras(comp_by_cell)

    return PaidAnalysisResponse(
        request=req,
        total=total,
        by_year=by_year_list,
        by_region={
            rk: _prices_to_stats(v, req.exclude_outlier, iqr_multiplier=k)
            for rk, v in by_region.items()
        },
        by_zone={},
        by_land_category={},
        by_road_condition={},
        matrix=matrix,
        response_ms=0,
        **zone_extras,
    )


def _zone_group_response_extras(
    comp_by_cell: dict[tuple[str, str], dict[str, int]],
) -> dict:
    """용도군 모드 응답 공통 필드: 군 목록 + 행(군 라벨)별 용도지역 건수."""
    from app.zone_group import zone_groups_payload

    rows: dict[str, Counter] = defaultdict(Counter)
    for (zt, _lc), comp in comp_by_cell.items():
        rows[zt].update(comp)
    return {
        "row_axis": "zone_group",
        "zone_groups": zone_groups_payload(),
        "zone_group_composition": {zt: dict(c) for zt, c in rows.items()},
    }


def _analyze_core_sql_aggregate(
    req: PaidAnalysisRequest,
    *,
    resolved_codes: list[str],
    db: Session,
) -> PaidAnalysisResponse:
    """
    이상치 미적용.
    현재 웹 화면은 매트릭스 + (복수 시) 법정별 통계만 쓰이므로, 용도·지목·도로 단독 차원 통계 집계는 생략한다.
    percentile 정렬이 work_mem 에 민감해 세션별 work_mem 상향.
    """
    parts, params = _build_conditions(
        resolved_codes,
        req.year_from,
        req.year_to,
        req.years,
        req.base_cache_key,
        req.road_conditions,
        req.area_categories,
        req.land_categories,
        req.zone_types,
        req.exclude_partial,
        req.deal_types,
        req.area_sqm_min,
        req.area_sqm_max,
        rolling_contract_ps=req.rolling_matrix_period_start,
        rolling_contract_pe=req.rolling_matrix_period_end,
        db=db,
    )
    from app.jimok_group import display_land_key
    from app.region_canonical import canonical_select_expr
    from app.zone_group import is_zone_group, zone_group_label, zone_group_sql

    where_sql = " AND ".join(parts)
    apx = _AGG_ON_PX
    matrix_mode = getattr(req, "matrix_mode", None) or "category"
    land_expr = _matrix_land_select_expr(matrix_mode=matrix_mode)
    code_expr = canonical_select_expr("lt")
    grouped_rows = is_zone_group(getattr(req, "row_axis", None))
    # 용도군 모드: 행 = 군 키, 원래 용도지역은 구성 건수용으로 따로 둔다.
    zone_select = (
        f"{zone_group_sql('lt.zone_type_resolved')} AS zone_type,\n"
        "            lt.zone_type_resolved AS zone_raw"
        if grouped_rows
        else "lt.zone_type_resolved  AS zone_type"
    )
    composition_sql = (
        """,
          (SELECT COALESCE(json_agg(row_to_json(x)), '[]'::json)
           FROM (
             SELECT
               zone_type AS zt,
               COALESCE(NULLIF(BTRIM(land_category::text), ''), '기타') AS lc,
               COALESCE(NULLIF(BTRIM(zone_raw::text), ''), '미지정') AS zr,
               COUNT(*)::bigint AS n
             FROM base
             GROUP BY 1, 2, 3
           ) x) AS composition_json"""
        if grouped_rows
        else ""
    )

    wm_mb = max(32, min(512, int(settings.paid_analyze_work_mem_mb)))
    db.execute(text(f"SET LOCAL work_mem = '{wm_mb}MB'"))

    bundle_sql = text(
        f"""
        WITH base AS MATERIALIZED (
          SELECT
            ({code_expr}) AS bc,
            {zone_select},
            {land_expr} AS land_category,
            lt.unit_price_per_sqm::float8 AS px
          FROM land_transactions_resolved lt
          WHERE {where_sql}
        )
        SELECT
          (SELECT row_to_json(t)
           FROM (SELECT {apx} FROM base) t) AS total_json,
          (SELECT COALESCE(json_agg(row_to_json(x)), '[]'::json)
           FROM (
             SELECT bc AS rk, {apx}
             FROM base
             GROUP BY bc
           ) x) AS by_region_json,
          (SELECT COALESCE(json_agg(row_to_json(x)), '[]'::json)
           FROM (
             SELECT
               COALESCE(NULLIF(BTRIM(zone_type::text), ''), '미지정') AS zt,
               COALESCE(NULLIF(BTRIM(land_category::text), ''), '기타') AS lc,
               {apx}
             FROM base
             GROUP BY 1, 2
           ) x) AS matrix_json,
          (SELECT COALESCE(json_agg(row_to_json(x)), '[]'::json)
           FROM (
             SELECT lt.contract_year::int AS yr,
                    COUNT(*)::bigint AS cnt,
                    COALESCE(SUM(lt.total_price_10k), 0)::float8 AS sum_p,
                    COALESCE(SUM(lt.area_sqm), 0)::float8 AS sum_a
             FROM land_transactions_resolved lt
             WHERE {where_sql}
             GROUP BY lt.contract_year
           ) x) AS by_year_json{composition_sql}
        """
    )

    bundle = _paid_execute(db, bundle_sql.text, dict(params)).mappings().one()

    total_d = _json_obj_maybe(bundle["total_json"])
    if not total_d or int(total_d.get("n") or 0) == 0:
        raise HTTPException(status_code=404, detail="해당 조건의 거래 데이터가 없습니다.")
    total = _stats_result_from_agg_row(total_d)

    by_region: dict[str, StatsResult] = {}
    for item in _json_list_maybe(bundle["by_region_json"]):
        if not isinstance(item, dict):
            continue
        k = (item.get("rk") or "").strip()
        if k:
            by_region[k] = _stats_result_from_agg_row(item)

    matrix: list[MatrixCell] = []
    for item in _json_list_maybe(bundle["matrix_json"]):
        if not isinstance(item, dict):
            continue
        zt = (item.get("zt") or "미지정").strip() or "미지정"
        if grouped_rows:
            zt = zone_group_label(zt)
        lc_raw = (item.get("lc") or "기타").strip() or "기타"
        lc = display_land_key(lc_raw, matrix_mode=matrix_mode) or "기타"
        matrix.append(
            MatrixCell(
                zone_type=zt,
                land_category=lc,
                stats=_stats_result_from_agg_row(item),
            )
        )

    zone_extras: dict = {}
    if grouped_rows:
        comp_by_cell: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
        for item in _json_list_maybe(bundle["composition_json"]):
            if not isinstance(item, dict):
                continue
            zt = zone_group_label((item.get("zt") or "").strip())
            lc_raw = (item.get("lc") or "기타").strip() or "기타"
            lc = display_land_key(lc_raw, matrix_mode=matrix_mode) or "기타"
            zr = (item.get("zr") or "미지정").strip() or "미지정"
            cell = comp_by_cell[(zt, lc)]
            cell[zr] = cell.get(zr, 0) + int(item.get("n") or 0)
        matrix = [
            cell.model_copy(
                update={
                    "zone_composition": dict(
                        comp_by_cell.get((cell.zone_type, cell.land_category), {})
                    )
                }
            )
            for cell in matrix
        ]
        zone_extras = _zone_group_response_extras(dict(comp_by_cell))

    by_year_items = _json_list_maybe(bundle["by_year_json"])
    ycols = _ordered_analysis_years(req)
    if not ycols:
        ycols = _infer_year_columns_from_items(by_year_items)
    by_year_list = _parse_by_year_agg_json(by_year_items, ycols)
    by_year_list = attach_population_year_end(
        db, region_codes=resolved_codes, items=by_year_list
    )

    return PaidAnalysisResponse(
        request=req,
        total=total,
        by_year=by_year_list,
        by_region=by_region,
        by_zone={},
        by_land_category={},
        by_road_condition={},
        matrix=matrix,
        response_ms=0,
        **zone_extras,
    )


def _analyze_core(
    req: PaidAnalysisRequest,
    *,
    resolved_codes: list[str],
    db: Session,
) -> PaidAnalysisResponse:
    if req.exclude_outlier:
        return _analyze_core_materialized_rows(
            req, resolved_codes=resolved_codes, db=db
        )
    return _analyze_core_sql_aggregate(req, resolved_codes=resolved_codes, db=db)


def _paid_v2_snapshot(db: Session) -> tuple[date | None, datetime | None]:
    pinned = settings.stats_v2_default_as_of_month
    if pinned is None and settings.stats_v2_assumed_today is not None:
        pinned = default_as_of_month_for_service(settings.stats_v2_assumed_today)
    publication = latest_land_stats_publication(db, as_of_month=pinned)
    if publication is not None:
        return publication
    if db.execute(text("SELECT to_regclass('public.land_basic_stats_v2')")).scalar() is None:
        return None, None
    month = db.execute(text("""
        SELECT MAX(as_of_month)
        FROM land_basic_stats_v2
        WHERE (:as_of IS NULL OR as_of_month = :as_of)
    """), {"as_of": pinned}).scalar()
    return month, None


def _log_usage(
    req: PaidAnalysisRequest,
    resolved_codes: list[str],
    result_count: int,
    response_ms: int,
    request: Request,
    db: Session,
) -> None:
    try:
        client_ip = request.client.host if request.client else None
        db.execute(
            text(
                """
                INSERT INTO paid_analysis_logs (
                    region_codes, year_from, year_to,
                    road_conditions, area_categories, land_categories, zone_types,
                    exclude_partial, exclude_outlier,
                    result_count, response_ms, ip_address
                ) VALUES (
                    :region_codes, :year_from, :year_to,
                    :road_conditions, :area_categories, :land_categories, :zone_types,
                    :exclude_partial, :exclude_outlier,
                    :result_count, :response_ms, :ip_address
                )
                """
            ),
            {
                "region_codes": resolved_codes,
                "year_from": req.year_from,
                "year_to": req.year_to,
                "road_conditions": req.road_conditions,
                "area_categories": req.area_categories,
                "land_categories": req.land_categories,
                "zone_types": req.zone_types,
                "exclude_partial": req.exclude_partial,
                "exclude_outlier": req.exclude_outlier,
                "result_count": result_count,
                "response_ms": response_ms,
                "ip_address": client_ip,
            },
        )
        db.commit()
    except Exception:
        db.rollback()


@router.post("/analyze", response_model=PaidAnalysisResponse, summary="유료 조건 분석")
def analyze(
    req: PaidAnalysisRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    복수 법정동·리·필터 기반 거래 원장(`land_transactions`) 집계.

    클라이언트는 시·도·시군구 등 상위 선택도 산하 `beopjungri_code` 목록으로 풀어서
    `region_codes`(또는 `region_selections`)로 넘긴다. 시·도 단일 코드 문자열만으로는
    이 엔드포인트에 전달하지 않는다(API는 영역 목록 또는 하위 행정 단위 선택을 기대).

    이상치 제외가 꺼져 있으면 DB 집계 쿼리만 사용한다(거래 행 전체 적재 안 함).
    이상치 제외가 켜져 있으면 행별 IQR 때문에 전체 결과를 불러오며 느릴 수 있다.
    """

    req0 = _effective_paid_request(req)
    units = _normalize_region_units(req0)
    resolved_codes = expand_region_units(units, db)
    base_cache_key = (
        req0.base_cache_key
        if has_valid_analysis_base_cache(db, req0.base_cache_key)
        else None
    )
    req_for_analysis = req0.model_copy(update={"base_cache_key": base_cache_key})
    req_for_cache = PaidAnalysisRequest(
        **req_for_analysis.model_dump()
        | {"region_selections": units, "region_codes": sorted(resolved_codes)}
    )

    # DECISIONS D-006 — 모든 응답 경로에서 같은 as_of/ref 를 단다.
    as_of, published_at = _paid_v2_snapshot(db)
    ref = stats_ui_reference_date(as_of) if as_of else None

    cache_key = _make_cache_key(
        req_for_cache, as_of=as_of, published_at=published_at, gate=gate_profile(request)
    )
    cached = _get_cache(cache_key, db)
    if cached is not None:
        try:
            resp = PaidAnalysisResponse.model_validate(cached)
            merged_y = attach_population_year_end(
                db, region_codes=resolved_codes, items=list(resp.by_year)
            )
            return resp.model_copy(
                update={
                    "by_year": merged_y,
                    "as_of_month": as_of,
                    "stats_reference_date": ref,
                }
            )
        except (ValidationError, TypeError, ValueError) as val_err:
            log.warning(
                "analysis_cache entry invalid (%s…), rebuilding: %s",
                cache_key[:12],
                val_err,
            )
            _invalidate_cache_key(cache_key, db)

    t0 = time.time()

    payload = _analyze_core(req_for_analysis, resolved_codes=resolved_codes, db=db)
    elapsed_ms = int((time.time() - t0) * 1000)
    result_count = int(payload.total.count)

    cached_req = PaidAnalysisResponse(
        request=req_for_cache,
        total=payload.total,
        by_year=payload.by_year,
        by_region=payload.by_region,
        by_zone=payload.by_zone,
        by_land_category=payload.by_land_category,
        by_road_condition=payload.by_road_condition,
        matrix=payload.matrix,
        response_ms=elapsed_ms,
        as_of_month=as_of,
        stats_reference_date=ref,
        row_axis=payload.row_axis,
        zone_groups=payload.zone_groups,
        zone_group_composition=payload.zone_group_composition,
    )

    dumped = cached_req.model_dump()
    dumped["response_ms"] = elapsed_ms

    _set_cache(cache_key, dumped, db)
    _log_usage(req_for_analysis, resolved_codes, result_count, elapsed_ms, request, db)

    return cached_req


@router.post(
    "/matrix-yearly",
    response_model=MatrixYearlyResponse,
    summary="매트릭스 칸 연도별 또는 롤링 12개월 구간별 평균·건수 추이",
)
def matrix_yearly(body: MatrixYearlyRequest, db: Session = Depends(get_db)):
    """
    - 기본(레거시): 계약연도별 산술평균.
    - `rolling_matrix_period_*` 와 `rolling_bucket_count` 가 모두 오면 매트릭스 V2와 동일 계약 구간 안에서
      12개월 롤링 버킷(과거→최근) 집계.
    """
    merged_where, merged_params = _matrix_cell_merged_where(body, db)

    rp_s = body.rolling_matrix_period_start
    rp_e = body.rolling_matrix_period_end
    rb_n = body.rolling_bucket_count
    rolling_mode = rp_s is not None and rp_e is not None and rb_n is not None

    if rolling_mode:
        bc = int(rb_n)
        if bc < 1 or bc > 10:
            raise HTTPException(status_code=422, detail="rolling_bucket_count 는 1~10 입니다.")

        buckets = iter_rolling_year_buckets_old_first(rp_e, bc)
        ref_d = body.rolling_stats_reference_date
        chart_labels = chart_bucket_labels_old_first_for_ref_month(ref_d, buckets)
        # 버킷마다 원장 재조회하면 ANY/SeqScan × N. 전체 기간 1회 조회 후 메모리 버킷팅.
        roll_sql = (
            "SELECT lt.contract_date AS d, lt.unit_price_per_sqm::float8 AS px "
            "FROM land_transactions_resolved lt "
            f"WHERE {merged_where}"
        )
        prow = _paid_execute(db, roll_sql, dict(merged_params)).fetchall()
        points = [
            (r.d, float(r.px))
            for r in prow
            if r.d is not None and r.px is not None
        ]
        if body.exclude_outlier:
            keep = outlier_keep_mask(
                [px for _, px in points], iqr_multiplier=float(body.outlier_iqr_multiplier)
            )
            points = [point for point, ok in zip(points, keep) if ok]
        stat_rows: list[MatrixYearlyStat] = []
        for bi, ((bs_raw, be_raw), chart_label) in enumerate(zip(buckets, chart_labels)):
            bs_eff = bs_raw if bs_raw >= rp_s else rp_s
            be_eff = be_raw if be_raw <= rp_e else rp_e
            if bs_eff > be_eff:
                stat_rows.append(
                    MatrixYearlyStat(
                        year=None,
                        bucket_index=bi,
                        period_start=bs_raw,
                        period_end=be_raw,
                        chart_label=chart_label,
                        count=0,
                        mean_unit_price_per_sqm=None,
                    )
                )
                continue
            prices_px = [px for d, px in points if bs_eff <= d <= be_eff]
            mean_v, p25_v, med_v, p75_v = bucket_unit_price_summary(prices_px)
            stat_rows.append(
                MatrixYearlyStat(
                    year=None,
                    bucket_index=bi,
                    period_start=bs_raw,
                    period_end=be_raw,
                    chart_label=chart_label,
                    count=len(prices_px),
                    mean_unit_price_per_sqm=mean_v,
                    median_unit_price_per_sqm=med_v,
                    p25_unit_price_per_sqm=p25_v,
                    p75_unit_price_per_sqm=p75_v,
                )
            )
        if not any(sr.count > 0 for sr in stat_rows):
            raise HTTPException(
                status_code=404, detail="해당 상세 칸에는 거래가 없습니다."
            )
        return MatrixYearlyResponse(
            zone_type=body.zone_type.strip(),
            land_category=body.land_category.strip(),
            rows=stat_rows,
        )

    cal_sql = f"""
        SELECT lt.contract_year AS y, lt.unit_price_per_sqm AS px
        FROM land_transactions_resolved lt
        WHERE {merged_where}
        ORDER BY lt.contract_year ASC
        """
    rows = _paid_execute(db, cal_sql, dict(merged_params)).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail="해당 상세 칸에는 거래가 없습니다.")

    years_px: list[int] = [int(r.y) for r in rows]
    prices_px: list[float] = [float(r.px) for r in rows]

    if body.exclude_outlier:
        keep = outlier_keep_mask(
            prices_px, iqr_multiplier=float(body.outlier_iqr_multiplier)
        )
        years_px = [y for y, ok in zip(years_px, keep) if ok]
        prices_px = [p for p, ok in zip(prices_px, keep) if ok]

    if not prices_px:
        raise HTTPException(status_code=404, detail="이상치 제외 후 남은 데이터가 없습니다.")

    out_map: defaultdict[int, list[float]] = defaultdict(list)
    for y, p in zip(years_px, prices_px):
        out_map[y].append(p)

    stat_rows_legacy = [
        MatrixYearlyStat(
            year=y,
            bucket_index=None,
            period_start=None,
            period_end=None,
            chart_label=None,
            count=len(out_map[y]),
            mean_unit_price_per_sqm=round(float(sum(out_map[y])) / len(out_map[y]), 1),
        )
        for y in sorted(out_map.keys())
    ]

    return MatrixYearlyResponse(
        zone_type=body.zone_type.strip(),
        land_category=body.land_category.strip(),
        rows=stat_rows_legacy,
    )


LONG_TERM_DISCLAIMER = (
    "장기 추세는 만년력 연도·용도×지목 기준입니다. "
    "도로·면적·이상치·지분 필터는 적용되지 않으며, 평균 모드에서는 "
    "지역별 선과 거래수 가중 통합선을 별도 칸으로 동시에 볼 수 있습니다. 중앙값 모드는 통합선 없음. "
    "행정구역 통·폐합·개명 지역은 코드 이력 remap 없이 현행 마트 기준이며, "
    "과거 연도와 현재 선택 지명이 같은 구역을 가리키지 않을 수 있습니다."
)
LONG_TERM_DISCLAIMER_GROUP = (
    "장기 추세는 만년력 연도·용도×지목군 기준입니다. "
    "도로·면적·이상치·지분 필터는 적용되지 않으며, 평균 모드에서는 "
    "지역별 선과 거래수 가중 통합선을 별도 칸으로 동시에 볼 수 있습니다. 중앙값 모드는 통합선 없음. "
    "행정구역 통·폐합·개명 지역은 코드 이력 remap 없이 현행 마트 기준이며, "
    "과거 연도와 현재 선택 지명이 같은 구역을 가리키지 않을 수 있습니다."
)
LONG_TERM_MIN_RELIABLE = 15
_UPPER_LEVELS = frozenset({"sido", "sigungu", "eupmyeondong", "city"})


def _long_term_land_key(land_display: str, *, matrix_mode: str) -> str:
    from app.jimok_group import matrix_mode_to_col_axis, normalize_group_key

    ld = (land_display or "").strip()
    if matrix_mode_to_col_axis(matrix_mode) != "group":
        return ld
    if ld in ("기타", "other", ""):
        return "other"
    return normalize_group_key(ld)


def _long_term_disclaimer(matrix_mode: str) -> str:
    from app.jimok_group import matrix_mode_to_col_axis

    if matrix_mode_to_col_axis(matrix_mode) == "group":
        return LONG_TERM_DISCLAIMER_GROUP
    return LONG_TERM_DISCLAIMER


def _infer_long_term_level(code: str) -> str:
    c = str(code).strip()
    if len(c) == 2:
        return "sido"
    if len(c) == 8:
        return "eupmyeondong"
    if len(c) == 10:
        return "beopjungri"
    if len(c) == 5:
        return "city" if c.endswith("0") else "sigungu"
    raise HTTPException(status_code=422, detail=f"지원하지 않는 region_code 길이: {c!r}")


def _normalize_long_term_targets(body: LongTermTrendRequest) -> list[tuple[str, str]]:
    raw: list[tuple[str, str]] = []
    if body.region_targets:
        for t in body.region_targets:
            lv = str(t.region_level).strip()
            rc = str(t.region_code).strip()
            if not rc:
                continue
            raw.append((lv, rc))
    else:
        for c in body.region_codes:
            rc = str(c).strip()
            if not rc:
                continue
            raw.append((_infer_long_term_level(rc), rc))

    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []
    for lv, rc in raw:
        key = (lv, rc)
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    out.sort(key=lambda x: (x[0], x[1]))
    if not out:
        raise HTTPException(status_code=400, detail="region_targets 가 비어 있습니다.")
    if len(out) > 10:
        raise HTTPException(status_code=400, detail="region_targets 는 최대 10개입니다.")
    return out


def _long_term_beop_codes(
    body: LongTermTrendRequest, targets: list[tuple[str, str]], db: Session
) -> list[str]:
    """법정동·리(10자) — explicit target + 필터 region_codes + 읍면동 하위 fallback."""
    codes: list[str] = []
    seen: set[str] = set()

    def add(code: str) -> None:
        c = str(code).strip()
        if len(c) != 10 or c in seen:
            return
        seen.add(c)
        codes.append(c)

    for lv, rc in targets:
        if lv == "beopjungri":
            add(rc)

    for rc in body.region_codes:
        add(str(rc).strip())

    for lv, rc in targets:
        if lv != "eupmyeondong":
            continue
        rows = db.execute(
            text(
                """
                SELECT DISTINCT btrim(beopjungri_code::text) AS bc
                FROM region_codes
                WHERE btrim(eupmyeondong_code::text) = :ec
                  AND btrim(beopjungri_code::text) <> ''
                """
            ),
            {"ec": rc.strip()},
        ).fetchall()
        for row in rows:
            add(str(row.bc))

    return codes[:10]


def _long_term_region_name(db: Session, level: str, code: str) -> str:
    if level == "beopjungri":
        row = db.execute(
            text(
                """
                SELECT beopjungri_name FROM region_codes
                WHERE btrim(beopjungri_code::text) = :c
                LIMIT 1
                """
            ),
            {"c": code},
        ).fetchone()
        return str(row[0]).strip() if row and row[0] else code
    if level in _UPPER_LEVELS:
        name = _region_name(db, level, code)  # type: ignore[arg-type]
        return name if name else code
    return code


@router.post(
    "/long-term-trend",
    response_model=LongTermTrendResponse,
    summary="장기 추세 — 연도별 사전집계 조회 (법정동·리 / 상위 행정)",
)
def long_term_trend(body: LongTermTrendRequest, db: Session = Depends(get_db)):
    from app.jimok_group import display_land_key, matrix_mode_to_col_axis

    targets = _normalize_long_term_targets(body)
    zt = body.zone_type.strip()
    matrix_mode = getattr(body, "matrix_mode", None) or "category"
    col_axis = matrix_mode_to_col_axis(matrix_mode)
    lc = _long_term_land_key(body.land_category, matrix_mode=matrix_mode)
    lc_display = display_land_key(lc, matrix_mode=matrix_mode) or lc

    beop_codes = _long_term_beop_codes(body, targets, db)
    upper_targets = [(lv, c) for lv, c in targets if lv in _UPPER_LEVELS]
    explicit_beop_targets = [c for lv, c in targets if lv == "beopjungri"]
    # 상위 행정(읍면동·시군구 등) 타겟이 있을 때는 하위 법정동별 시리즈를 생성하지 않음.
    # 집계 시리즈(land_annual_upper_stats)만 사용해 과다 시리즈 방지.
    show_beop_series = bool(explicit_beop_targets) or not upper_targets

    y_candidates: list[int] = []

    if beop_codes:
        b = db.execute(
            text(
                """
                SELECT MIN(calendar_year)::int AS y0, MAX(calendar_year)::int AS y1
                FROM land_annual_stats
                WHERE zone_type = :zt AND land_category = :lc
                  AND col_axis = :col_axis
                  AND beopjungri_code = ANY(:codes)
                """
            ),
            {"zt": zt, "lc": lc, "col_axis": col_axis, "codes": beop_codes},
        ).mappings().first()
        if b and b["y0"] is not None:
            y_candidates.extend([int(b["y0"]), int(b["y1"])])

    for lv, rc in upper_targets:
        b = db.execute(
            text(
                """
                SELECT MIN(calendar_year)::int AS y0, MAX(calendar_year)::int AS y1
                FROM land_annual_upper_stats
                WHERE zone_type = :zt AND land_category = :lc
                  AND col_axis = :col_axis
                  AND region_level = :lv AND region_code = :rc
                """
            ),
            {"zt": zt, "lc": lc, "col_axis": col_axis, "lv": lv, "rc": rc},
        ).mappings().first()
        if b and b["y0"] is not None:
            y_candidates.extend([int(b["y0"]), int(b["y1"])])

    if not y_candidates:
        raise HTTPException(status_code=404, detail="장기 추세 데이터가 없습니다.")

    y_from = body.year_from if body.year_from is not None else min(y_candidates)
    y_to = body.year_to if body.year_to is not None else max(y_candidates)
    if y_from > y_to:
        raise HTTPException(status_code=422, detail="year_from 은 year_to 이하여야 합니다.")

    series: list[LongTermTrendSeries] = []

    if beop_codes and show_beop_series:
        rows = db.execute(
            text(
                """
                SELECT
                    las.calendar_year AS y,
                    btrim(las.beopjungri_code::text) AS bc,
                    las.transaction_count AS cnt,
                    las.mean_unit_price::float8 AS mean_px,
                    las.median_unit_price::float8 AS med_px,
                    las.p25::float8 AS p25,
                    las.p75::float8 AS p75
                FROM land_annual_stats las
                WHERE las.zone_type = :zt
                  AND las.land_category = :lc
                  AND las.col_axis = :col_axis
                  AND las.beopjungri_code = ANY(:codes)
                  AND las.calendar_year >= :y0
                  AND las.calendar_year <= :y1
                ORDER BY las.beopjungri_code, las.calendar_year
                """
            ),
            {
                "zt": zt,
                "lc": lc,
                "col_axis": col_axis,
                "codes": beop_codes,
                "y0": y_from,
                "y1": y_to,
            },
        ).mappings().all()

        by_code: dict[str, list[LongTermTrendPoint]] = defaultdict(list)
        for r in rows:
            bc = str(r["bc"]).strip()
            cnt = int(r["cnt"] or 0)
            by_code[bc].append(
                LongTermTrendPoint(
                    year=int(r["y"]),
                    count=cnt,
                    mean=round(float(r["mean_px"]), 1) if r["mean_px"] is not None else None,
                    median=round(float(r["med_px"]), 1) if r["med_px"] is not None else None,
                    p25=round(float(r["p25"]), 1) if r["p25"] is not None else None,
                    p75=round(float(r["p75"]), 1) if r["p75"] is not None else None,
                    reference_only=cnt < LONG_TERM_MIN_RELIABLE,
                )
            )

        for bc in beop_codes:
            if bc not in by_code:
                continue
            series.append(
                LongTermTrendSeries(
                    region_level="beopjungri",
                    region_code=bc,
                    region_name=_long_term_region_name(db, "beopjungri", bc),
                    points=by_code[bc],
                )
            )

    for lv, rc in upper_targets:
        rows = db.execute(
            text(
                """
                SELECT
                    calendar_year AS y,
                    transaction_count AS cnt,
                    mean_unit_price::float8 AS mean_px,
                    median_unit_price::float8 AS med_px,
                    p25::float8 AS p25,
                    p75::float8 AS p75
                FROM land_annual_upper_stats
                WHERE zone_type = :zt
                  AND land_category = :lc
                  AND col_axis = :col_axis
                  AND region_level = :lv
                  AND region_code = :rc
                  AND calendar_year >= :y0
                  AND calendar_year <= :y1
                ORDER BY calendar_year
                """
            ),
            {
                "zt": zt,
                "lc": lc,
                "col_axis": col_axis,
                "lv": lv,
                "rc": rc,
                "y0": y_from,
                "y1": y_to,
            },
        ).mappings().all()
        if not rows:
            continue
        points: list[LongTermTrendPoint] = []
        for r in rows:
            cnt = int(r["cnt"] or 0)
            points.append(
                LongTermTrendPoint(
                    year=int(r["y"]),
                    count=cnt,
                    mean=round(float(r["mean_px"]), 1) if r["mean_px"] is not None else None,
                    median=round(float(r["med_px"]), 1) if r["med_px"] is not None else None,
                    p25=round(float(r["p25"]), 1) if r["p25"] is not None else None,
                    p75=round(float(r["p75"]), 1) if r["p75"] is not None else None,
                    reference_only=cnt < LONG_TERM_MIN_RELIABLE,
                )
            )
        series.append(
            LongTermTrendSeries(
                region_level=lv,
                region_code=rc,
                region_name=_long_term_region_name(db, lv, rc),
                points=points,
            )
        )

    series = [s for s in series if s.points]
    if not series:
        raise HTTPException(status_code=404, detail="해당 구간·셀에 장기 추세 데이터가 없습니다.")

    order = {(lv, rc): i for i, (lv, rc) in enumerate(targets)}
    series.sort(key=lambda s: order.get((s.region_level, s.region_code), 999))

    return LongTermTrendResponse(
        zone_type=zt,
        land_category=lc_display,
        matrix_mode="group" if col_axis == "group" else "category",
        year_from=y_from,
        year_to=y_to,
        disclaimer=_long_term_disclaimer(matrix_mode),
        series=series,
    )


@router.post(
    "/matrix-cell-histogram",
    response_model=MatrixCellHistogramResponse,
    summary="매트릭스 칸 단가 분포(히스토그램)",
)
def matrix_cell_histogram(
    body: MatrixCellHistogramRequest, db: Session = Depends(get_db)
):
    """
    matrix-yearly 와 동일 필터·이상치 정책으로 단가(만원/㎡) 표본을 만든 뒤
    구간별 건수와, 같은 표본의 최소·25%·중앙값·75%·최대를 반환한다.
    `histogram_scope=all` 이면 필터 연도 전체, `single` 이면 한 해·한 구간의 표본만 사용한다.
    """
    merged_where, merged_params = _matrix_cell_merged_where(body, db)
    hist_sql = f"""
        SELECT lt.contract_date AS cd,
               lt.contract_year AS y,
               lt.unit_price_per_sqm AS px
        FROM land_transactions_resolved lt
        WHERE {merged_where}
        ORDER BY lt.contract_year ASC
        """
    rows = _paid_execute(db, hist_sql, dict(merged_params)).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail="해당 상세 칸에는 거래가 없습니다.")

    cds = [r.cd for r in rows]
    years_px = [int(r.y) for r in rows]
    prices_px = [float(r.px) for r in rows]
    if body.exclude_outlier:
        keep = outlier_keep_mask(
            prices_px, iqr_multiplier=float(body.outlier_iqr_multiplier)
        )
    else:
        keep = [True] * len(prices_px)

    hist_ps: Optional[date] = None
    hist_pe: Optional[date] = None
    h_bucket_index: Optional[int] = None
    rolling_single = False

    rp_s = body.rolling_matrix_period_start
    rp_e = body.rolling_matrix_period_end
    rb_n = body.rolling_bucket_count

    if body.histogram_scope == "single":
        if rp_s is not None and rp_e is not None and rb_n is not None:
            rolling_single = True
            bi = int(body.histogram_bucket_index or 0)
            h_bucket_index = bi
            buckets = iter_rolling_year_buckets_old_first(rp_e, int(rb_n))
            if bi < 0 or bi >= len(buckets):
                raise HTTPException(
                    status_code=422, detail="histogram_bucket_index 범위를 벗어났습니다."
                )
            bs_raw, be_raw = buckets[bi]
            bs_eff = bs_raw if bs_raw >= rp_s else rp_s
            be_eff = be_raw if be_raw <= rp_e else rp_e
            hist_ps, hist_pe = bs_eff, be_eff
            combined = []
            for ok, cd in zip(keep, cds):
                if cd is None or ok is False:
                    combined.append(False)
                    continue
                if not isinstance(cd, date):
                    try:
                        cd = date.fromisoformat(str(cd)[:10])
                    except ValueError:
                        combined.append(False)
                        continue
                combined.append(ok and bs_eff <= cd <= be_eff)
        else:
            hy = int(body.histogram_year or 0)
            combined = [ok and y == hy for ok, y in zip(keep, years_px)]
    else:
        combined = list(keep)

    prices_f = [p for p, ok in zip(prices_px, combined) if ok]
    if not prices_f:
        raise HTTPException(
            status_code=404, detail="이상치·연도 조건 후 남은 단가 표본이 없습니다."
        )

    arr = np.asarray(prices_f, dtype=float)
    n = int(arr.size)
    req_bins = int(body.bin_count)
    if n == 1:
        v = float(arr[0])
        delta = 0.5 if v == 0 else abs(v) * 0.05
        edges = np.array([v - delta, v + delta], dtype=float)
        counts = np.array([1], dtype=int)
    else:
        n_bins = max(3, min(req_bins, n))
        counts, edges = np.histogram(arr, bins=n_bins)

    box_min, box_p25, box_med, box_p75, box_max = sample_price_box(prices_f)

    bins_out: list[HistogramBin] = []
    for i in range(int(counts.size)):
        bins_out.append(
            HistogramBin(
                bin_from=round(float(edges[i]), 4),
                bin_to=round(float(edges[i + 1]), 4),
                count=int(counts[i]),
            )
        )

    return MatrixCellHistogramResponse(
        zone_type=body.zone_type.strip(),
        land_category=body.land_category.strip(),
        n=n,
        exclude_outlier=bool(body.exclude_outlier),
        outlier_iqr_multiplier=float(body.outlier_iqr_multiplier),
        histogram_scope=body.histogram_scope,
        histogram_year=(
            int(body.histogram_year)
            if body.histogram_scope == "single" and not rolling_single
            else None
        ),
        histogram_bucket_index=h_bucket_index if rolling_single else None,
        histogram_period_start=hist_ps if rolling_single else None,
        histogram_period_end=hist_pe if rolling_single else None,
        bins=bins_out,
        min_unit_price_per_sqm=box_min,
        p25_unit_price_per_sqm=box_p25,
        median_unit_price_per_sqm=box_med,
        p75_unit_price_per_sqm=box_p75,
        max_unit_price_per_sqm=box_max,
    )


def _ledger_request_allowed(request: Request, wants_ledger: bool) -> bool:
    """D-085 `land_ledger_link`. 대장 값(공시지가 표시·CSV 열·회귀 변수)을 요청했는데 꺼져 있으면 403.
    요청하지 않았으면 통과하고, 응답에 대장 칸을 둘지(True/False)를 돌려준다.
    C-05 경고 모드(api_param_warn)와는 별개다 — 이쪽은 거절한다."""
    if wants_ledger:
        ensure_feature(request, LAND_LEDGER_LINK)
        return True
    return feature_enabled(request, LAND_LEDGER_LINK)


def _fetch_matrix_cell_filtered_transactions(
    body: MatrixYearlyRequest, db: Session, *, trait_enrich: bool = False
) -> list[dict]:
    """matrix-yearly 와 동일 필터·이상치 정책을 적용한 원거래 행(최신 계약 순)."""
    merged_where, merged_params = _matrix_cell_merged_where(body, db)
    from app.land_trait_link import item_fields
    from app.region_canonical import canonical_select_expr, region_codes_join_on_canonical
    from app.zone_group import is_zone_group

    # 용도군 모드: 거래 목록에 원래 용도지역 열을 둔다(기본 모드 행에는 키 없음).
    with_zone = is_zone_group(getattr(body, "row_axis", None))
    zone_sql = (
        ",\n               NULLIF(TRIM(BOTH FROM COALESCE(lt.zone_type_resolved::text, '')), '')"
        " AS zone_type"
        if with_zone
        else ""
    )
    code_expr = canonical_select_expr("lt")
    join_sql = region_codes_join_on_canonical("lt", "rc", active_only=False)
    trait_sql = ""
    trait_join = ""
    if trait_enrich:
        trait_sql = """,
               NULLIF(TRIM(BOTH FROM COALESCE(tl.link_status::text, '')), '') AS trait_link_status,
               NULLIF(TRIM(BOTH FROM COALESCE(tl.price_status::text, '')), '') AS trait_price_status,
               tl.official_price_won AS official_price_won,
               tl.price_year AS official_price_year,
               tl.trait_asof AS trait_asof,
               tl.unverified AS trait_unverified,
               NULLIF(btrim(tl.recovered_lot), '') AS recovered_lot"""
        trait_join = """
        LEFT JOIN land_transaction_trait_link tl
          ON tl.transaction_hash = lt.transaction_hash"""
    # IMP-036: 칸 행을 먼저 확정(MATERIALIZED)한 뒤 지역 이름을 붙인다. 합치면 플래너가 칸 행 수를
    # 1건으로 잘못 보고 칸 행마다 region_codes 전체를 훑는다(청주 칸 약 18초 → 0.3초).
    tx_sql = f"""
        WITH cell AS MATERIALIZED (
            SELECT lt.id, lt.contract_year, lt.contract_month, lt.contract_date,
                   lt.is_partial_ownership, lt.beopjungri_code, lt.lot_display,
                   lt.land_category_resolved, lt.zone_type_resolved,
                   lt.partial_ownership_label, lt.deal_type, lt.area_sqm,
                   lt.total_price_10k, lt.unit_price_per_sqm, lt.road_condition,
                   lt.transaction_hash
            FROM land_transactions_resolved lt
            WHERE {merged_where}
        )
        SELECT lt.id, lt.contract_year, lt.contract_month, lt.contract_date, lt.is_partial_ownership,
               ({code_expr}) AS beopjungri_code,
               TRIM(BOTH FROM COALESCE(rc.sigungu_name::text, '')) AS sigungu_name,
               TRIM(BOTH FROM COALESCE(rc.eupmyeondong_name::text, '')) AS eupmyeondong_name,
               TRIM(BOTH FROM COALESCE(rc.beopjungri_name::text, '')) AS beopjungri_name,
               NULLIF(TRIM(BOTH FROM COALESCE(lt.lot_display::text, '')), '') AS lot_display,
               NULLIF(TRIM(BOTH FROM COALESCE(lt.land_category_resolved::text, '')), '')
                   AS land_category,
               NULLIF(TRIM(BOTH FROM COALESCE(lt.partial_ownership_label::text, '')), '')
                   AS partial_ownership_label,
               NULLIF(TRIM(BOTH FROM COALESCE(lt.deal_type::text, '')), '') AS deal_type,
               lt.area_sqm::float8 AS area_sqm,
               lt.total_price_10k::float8 AS total_price_10k,
               lt.unit_price_per_sqm::float8 AS unit_price_per_sqm,
               TRIM(BOTH FROM COALESCE(lt.road_condition::text, '')) AS road_condition
               {zone_sql}
               {trait_sql}
        FROM cell lt
        {join_sql}
        {trait_join}
        ORDER BY lt.contract_year ASC, lt.contract_month ASC, lt.id ASC
        """
    rows = _paid_execute(db, tx_sql, dict(merged_params)).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail="해당 상세 칸에는 거래가 없습니다.")

    candidates: list[dict] = []
    prices_px: list[float] = []
    for row in rows:
        m = row._mapping
        px = m["unit_price_per_sqm"]
        if px is None:
            continue
        fv = float(px)
        nm = (m.get("beopjungri_name") or "").strip()
        sn = (m.get("sigungu_name") or "").strip()
        emn = (m.get("eupmyeondong_name") or "").strip()
        rd = (m.get("road_condition") or "").strip()
        candidates.append(
            {
                "id": int(m["id"]),
                "contract_year": int(m["contract_year"]),
                "contract_month": int(m["contract_month"]),
                "contract_date": m.get("contract_date"),
                "beopjungri_code": str(m["beopjungri_code"]).strip(),
                "sigungu_name": sn or None,
                "eupmyeondong_name": emn or None,
                "beopjungri_name": nm or None,
                "lot_display": (m.get("lot_display") or "").strip() or None,
                "land_category": (m.get("land_category") or "").strip() or None,
                "partial_ownership_label": (
                    (m.get("partial_ownership_label") or "").strip() or None
                ),
                "is_partial_ownership": bool(m.get("is_partial_ownership")),
                "deal_type": (m.get("deal_type") or "").strip() or None,
                "area_sqm": float(m["area_sqm"]) if m["area_sqm"] is not None else None,
                "total_price_10k": float(m["total_price_10k"]),
                "unit_price_per_sqm": fv,
                "road_condition": rd or None,
            }
        )
        if with_zone:
            candidates[-1]["zone_type"] = (m.get("zone_type") or "").strip() or "미지정"
        if trait_enrich:
            candidates[-1].update(
                item_fields(
                    {
                        "trait_link_status": m.get("trait_link_status"),
                        "trait_price_status": m.get("trait_price_status"),
                        "official_price_won": m.get("official_price_won"),
                        "official_price_year": m.get("official_price_year"),
                        "trait_asof": m.get("trait_asof"),
                        "trait_unverified": m.get("trait_unverified"),
                        "recovered_lot": m.get("recovered_lot"),
                    }
                )
            )
        prices_px.append(fv)

    if body.exclude_outlier:
        keep = outlier_keep_mask(
            prices_px, iqr_multiplier=float(body.outlier_iqr_multiplier)
        )
    else:
        keep = [True] * len(candidates)

    filtered = [c for c, ok in zip(candidates, keep) if ok]
    log.debug(
        "land matrix cell sample zone=%r land=%r after_query_filters=%d excluded_by_price_iqr=%d",
        body.zone_type, body.land_category, len(candidates), len(candidates) - len(filtered),
    )
    if not filtered:
        raise HTTPException(
            status_code=404, detail="이상치 제외 후 남은 거래가 없습니다."
        )

    filtered.sort(
        key=lambda x: (-x["contract_year"], -x["contract_month"], -x["id"])
    )
    return filtered


def _format_tx_contract_date_csv(row: dict) -> str:
    cd = row.get("contract_date")
    if cd is not None:
        if isinstance(cd, date):
            return cd.isoformat()
        return str(cd)[:10]
    return f"{row['contract_year']}.{row['contract_month']:02d}"


def _matrix_cell_transactions_csv_bytes(
    rows: list[dict],
    *,
    include_land_category: bool = False,
    include_trait: bool = False,
    include_zone_type: bool = False,
) -> bytes:
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\n")
    header = ["계약일", "시군구", "읍면동", "동리명", "지번"]
    if include_zone_type:
        header.append("용도지역")
    if include_land_category:
        header.append("지목")
    header.extend(["면적(㎡)", "금액(만원)", "단가(만원/㎡)", "도로", "지분", "유형"])
    if include_trait:
        from app.land_trait_link import TRAIT_CSV_HEADER

        header.extend(TRAIT_CSV_HEADER)
    writer.writerow(header)
    for c in rows:
        row = [
            _format_tx_contract_date_csv(c),
            c.get("sigungu_name") or "",
            c.get("eupmyeondong_name") or "",
            c.get("beopjungri_name") or "",
            c.get("lot_display") or "",
        ]
        if include_zone_type:
            row.append(c.get("zone_type") or "")
        if include_land_category:
            row.append(c.get("land_category") or "")
        row.extend(
            [
                "" if c.get("area_sqm") is None else c["area_sqm"],
                c["total_price_10k"],
                c["unit_price_per_sqm"],
                c.get("road_condition") or "",
                c.get("partial_ownership_label") or "",
                c.get("deal_type") or "",
            ]
        )
        if include_trait:
            from app.land_trait_link import csv_cells

            row.extend(csv_cells(c))
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


def _matrix_cell_export_filename(body: MatrixYearlyRequest) -> str:
    z = (body.zone_type or "zone").strip() or "zone"
    lc = (body.land_category or "land").strip() or "land"
    # HTTP 헤더는 latin-1만 허용 → ASCII 범위 문자만 남기고 나머지는 _ 치환.
    safe = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "_"
        for ch in f"{z}_{lc}"
    )
    ts = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"matrix_tx_{safe}_{ts}.csv"


@router.post(
    "/matrix-cell-transactions",
    response_model=MatrixCellTransactionsResponse,
    summary="매트릭스 칸 원거래 목록(페이지)",
)
def matrix_cell_transactions(
    body: MatrixCellTransactionsRequest, request: Request, db: Session = Depends(get_db)
):
    """
    matrix-yearly 와 동일 필터·이상치 정책을 적용한 뒤, 남은 행을 최신 계약 순으로 정렬해
    offset/limit 으로 잘라 반환한다.
    """
    from app.land_trait_link import TRAIT_ITEM_KEYS, table_ready

    ledger_ok = _ledger_request_allowed(request, body.trait_enrich)
    applied = bool(body.trait_enrich and ledger_ok and table_ready(db))
    filtered = _fetch_matrix_cell_filtered_transactions(body, db, trait_enrich=applied)
    total = len(filtered)
    off = int(body.offset)
    lim = int(body.limit)
    page = filtered[off : off + lim]
    items = [
        MatrixCellTransactionItem(
            id=c["id"],
            contract_year=c["contract_year"],
            contract_month=c["contract_month"],
            contract_date=c.get("contract_date"),
            beopjungri_code=c["beopjungri_code"],
            sigungu_name=c.get("sigungu_name"),
            eupmyeondong_name=c.get("eupmyeondong_name"),
            beopjungri_name=c["beopjungri_name"],
            lot_display=c.get("lot_display"),
            land_category=c.get("land_category"),
            partial_ownership_label=c.get("partial_ownership_label"),
            deal_type=c.get("deal_type"),
            area_sqm=c["area_sqm"],
            total_price_10k=c["total_price_10k"],
            unit_price_per_sqm=c["unit_price_per_sqm"],
            road_condition=c["road_condition"],
            zone_type=c.get("zone_type"),
            **{key: c[key] for key in TRAIT_ITEM_KEYS if key in c},
        )
        for c in page
    ]

    resp = MatrixCellTransactionsResponse(
        zone_type=body.zone_type.strip(),
        land_category=body.land_category.strip(),
        total=total,
        offset=off,
        limit=lim,
        exclude_outlier=bool(body.exclude_outlier),
        outlier_iqr_multiplier=float(body.outlier_iqr_multiplier),
        trait_enrich_applied=applied,
        items=items,
    )
    if ledger_ok:
        return resp
    # D-085: 대장 연결 칸(8칸)은 비관리자 응답에 키 자체를 두지 않는다.
    from fastapi.responses import JSONResponse

    return JSONResponse(
        resp.model_dump(mode="json", exclude={"items": {"__all__": set(TRAIT_ITEM_KEYS)}})
    )


@router.post(
    "/matrix-cell-transactions/export",
    summary="매트릭스 칸 원거래 목록 CSV 내보내기",
)
def matrix_cell_transactions_export(
    body: MatrixCellTransactionsExportRequest, request: Request, db: Session = Depends(get_db)
):
    """목록 API와 동일 필터·이상치 정책으로 전체 행을 CSV(UTF-8 BOM)로 반환한다."""
    from app.land_trait_link import table_ready

    ledger_ok = _ledger_request_allowed(request, body.trait_enrich)
    applied = bool(body.trait_enrich and ledger_ok and table_ready(db))
    filtered = _fetch_matrix_cell_filtered_transactions(body, db, trait_enrich=applied)
    if len(filtered) > MAX_MATRIX_CELL_TX_EXPORT:
        raise HTTPException(
            status_code=413,
            detail=(
                f"내보내기 상한({MAX_MATRIX_CELL_TX_EXPORT:,}건)을 초과했습니다. "
                "연도·지역 범위를 줄여 주세요."
            ),
        )
    from app.jimok_group import matrix_mode_to_col_axis
    from app.zone_group import is_zone_group

    include_jimok = matrix_mode_to_col_axis(
        getattr(body, "matrix_mode", None) or "category"
    ) == "group"
    payload = _matrix_cell_transactions_csv_bytes(
        filtered,
        include_land_category=include_jimok,
        include_trait=applied,
        include_zone_type=is_zone_group(getattr(body, "row_axis", None)),
    )
    filename = _matrix_cell_export_filename(body)
    return Response(
        content=payload,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/matrix-cell-transactions/regression",
    response_model=LandRegressionResponse,
    summary="매트릭스 칸 토지 단가 헤도닉 OLS 회귀",
    dependencies=[Depends(require_feature(LAND_REGRESSION))],
)
def matrix_cell_regression(
    body: LandRegressionRequest, request: Request, db: Session = Depends(get_db)
):
    """
    해당 용도×지목 칸의 원거래를 표본으로 단가(만원/㎡) 헤도닉 OLS 회귀 분석.
    - 종속변수: unit_price_per_sqm (log 또는 linear)
    - 독립변수: 면적(log/linear), 도로조건 더미, 거래유형 더미, 지분 더미, 연도 추세, 법정동 FE
    """
    from app.land_regression import run_land_regression
    from app.land_trait_link import table_ready

    want_price = bool(body.variables.assessed_land_price)
    _ledger_request_allowed(request, want_price)
    filtered = _fetch_matrix_cell_filtered_transactions(
        body, db, trait_enrich=want_price and table_ready(db)
    )
    return run_land_regression(filtered, body)


@router.post(
    "/matrix-cell-transactions/regression/suggest",
    response_model=LandRegressionSuggestResponse,
    summary="토지 회귀 후보모형 추천·비교",
    dependencies=[Depends(require_feature(LAND_REGRESSION))],
)
def matrix_cell_regression_suggest(
    body: LandRegressionRequest, db: Session = Depends(get_db)
):
    from app.land_regression import suggest_land_regression

    filtered = _fetch_matrix_cell_filtered_transactions(body, db)
    return suggest_land_regression(filtered, body)


@router.post(
    "/matrix-cell-transactions/regression/predict",
    response_model=LandRegressionPredictResponse,
    summary="매트릭스 칸 토지 단가 OLS 예측 (ŷ · 95% PI/CI)",
    dependencies=[Depends(require_feature(LAND_REGRESSION))],
)
def matrix_cell_regression_predict(
    body: LandRegressionPredictRequest, request: Request, db: Session = Depends(get_db)
):
    """
    동일 필터·변수 설정으로 OLS를 재적합 후 한 점 예측.
    단위: 단가(만원/㎡). log 모형은 exp 역변환.
    """
    from app.land_regression import predict_land_regression
    from app.land_trait_link import table_ready

    want_price = bool(body.variables.assessed_land_price)
    _ledger_request_allowed(request, want_price)
    filtered = _fetch_matrix_cell_filtered_transactions(
        body, db, trait_enrich=want_price and table_ready(db)
    )
    return predict_land_regression(filtered, body)
