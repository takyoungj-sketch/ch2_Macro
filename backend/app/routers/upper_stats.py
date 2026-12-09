"""
상위 행정구역 사전집계 조회 — `land_upper_stats_v2` 단건 (유료).

설계: docs/UPPER_STATS_DESIGN.md (D-009)
선행: db/010_land_upper_stats_v2.sql + pipeline/build_upper_stats_v2.py 적재

응답 구조는 FreeStatsV2Response 와 같다:
- total (ALL/ALL)
- by_zone / by_land_category / matrix : land_upper_stats_v2 의 zone×cat 행
- by_year : land_transactions 의 region_level/code 별 contract_year 집계
"""

from __future__ import annotations

from datetime import date
from itertools import product
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.jimok_group import display_land_key, matrix_mode_to_col_axis
from app.land_stats_snapshot import preferred_land_stats_month
from app.population_query import attach_population_year_end_for_upper_level
from app.region_canonical import expand_to_ledger_codes, resolve_to_canonical
from app.routers.free import _stats_dict_to_result
from app.ledger_region_sql import beopjungri_eq_or_in, execute_expanding
from app.routers.free_v2 import zone_group_bundle_from_ledger
from app.zone_group import is_zone_group
from app.schemas import (
    MatrixCell,
    RegionLevel,
    StatsResult,
    UpperStatsV2Response,
    YearlyTradeStat,
)
from app.stats_utils import compute_stats
from app.v2_stats_windows import (
    MAX_WINDOW_YEARS,
    default_as_of_month_for_service,
    period_bounds_for_window,
    stats_ui_reference_date,
)

router = APIRouter(prefix="/paid", tags=["상위 행정구역 통계 (유료)"])

_REGION_CODE_LEN: dict[RegionLevel, int] = {
    "sido": 2,
    "sigungu": 5,
    "eupmyeondong": 8,
    "city": 5,
}

# land_transactions region 필터 — eupmyeondong 은 beopjungri 8자 prefix.
# D-028: canonical eup 입력 시 historical prefix(43770340 등)도 ledger expand 로 포함.
_TX_PREFIX_LEN: dict[RegionLevel, int] = {
    "sido": 2,
    "sigungu": 5,
    "eupmyeondong": 8,
}


def _ledger_prefixes_for_level(
    db: Session, level: RegionLevel, code: str
) -> list[str]:
    canonical = (code or "").strip()
    if not canonical:
        return []
    expanded = expand_to_ledger_codes(db, [canonical]) or [canonical]
    n = _TX_PREFIX_LEN[level]
    prefixes: set[str] = set()
    for c in expanded:
        cc = str(c).strip()
        if len(cc) >= n:
            prefixes.add(cc[:n])
        elif cc:
            prefixes.add(cc)
    if len(canonical) >= n:
        prefixes.add(canonical[:n])
    else:
        prefixes.add(canonical)
    return sorted(prefixes)


def _tx_where_for_level(
    db: Session, level: RegionLevel, code: str
) -> tuple[str, dict[str, list[str]]]:
    codes = _ledger_prefixes_for_level(db, level, code)
    if level == "sido":
        return "sido_code = ANY(:tx_codes)", {"tx_codes": codes}
    if level == "sigungu":
        return "sigungu_code = ANY(:tx_codes)", {"tx_codes": codes}
    return "LEFT(beopjungri_code, 8) = ANY(:tx_codes)", {"tx_codes": codes}


def _ensure_upper_table(db: Session) -> None:
    reg = db.execute(
        text("SELECT to_regclass('public.land_upper_stats_v2')::text")
    ).scalar()
    if reg is None or str(reg).strip() == "":
        raise HTTPException(
            status_code=503,
            detail=(
                "land_upper_stats_v2 테이블이 없습니다. "
                "db/010_land_upper_stats_v2.sql 적용 후 다시 시도하세요."
            ),
        )


def _validate_code(level: RegionLevel, code: str) -> str:
    code = (code or "").strip()
    expected = _REGION_CODE_LEN[level]
    if not code.isdigit() or len(code) != expected:
        raise HTTPException(
            status_code=422,
            detail=f"region_code 는 {level} 레벨에서 {expected}자리 숫자여야 합니다.",
        )
    return code


def _sigungu_codes_for_city_bucket(db: Session, city_code: str) -> list[str]:
    """시군구코드 floor/10*10 버킷(5자리)에 속하는 모든 시군구(자치구 등)."""
    cc = (city_code or "").strip()
    if not cc.isdigit():
        return []
    rows = db.execute(
        text(
            """
            SELECT DISTINCT btrim(sigungu_code::text) AS sg
            FROM region_codes
            WHERE COALESCE(is_active, TRUE)
              AND btrim(sigungu_code::text) ~ '^[0-9]{5}$'
              AND (CAST(btrim(sigungu_code::text) AS INTEGER) / 10 * 10) = CAST(:cc AS INTEGER)
            """
        ),
        {"cc": int(cc)},
    ).fetchall()
    return sorted({str(r.sg).strip() for r in rows if r.sg})


def _region_name(db: Session, level: RegionLevel, code: str) -> str:
    """region_codes 에서 해당 레벨의 대표 이름을 가져온다."""
    if level == "city":
        sgs = _sigungu_codes_for_city_bucket(db, code)
        if not sgs:
            return ""
        row = db.execute(
            text(
                """
                SELECT sigungu_name
                FROM region_codes
                WHERE COALESCE(is_active, TRUE)
                  AND btrim(sigungu_code::text) = ANY(:sgs)
                LIMIT 1
                """
            ),
            {"sgs": sgs},
        ).fetchone()
        if not row or not row[0]:
            return ""
        parts = str(row[0]).split()
        if parts and parts[0].endswith("시"):
            return parts[0]
        return parts[0] if parts else ""
    if level == "sido":
        col_code, col_name = "sido_code", "sido_name"
    elif level == "sigungu":
        col_code, col_name = "sigungu_code", "sigungu_name"
    else:
        col_code, col_name = "eupmyeondong_code", "eupmyeondong_name"
    if level == "eupmyeondong":
        row = db.execute(
            text(
                f"""
                SELECT COALESCE(
                    NULLIF(MAX({col_name}), ''),
                    NULLIF(MAX(sigungu_name), '')
                ) AS name
                FROM region_codes
                WHERE btrim({col_code}::text) = :c
                  AND COALESCE(is_active, TRUE)
                """
            ),
            {"c": code},
        ).fetchone()
    else:
        row = db.execute(
            text(
                f"""
                SELECT MAX({col_name}) AS name
                FROM region_codes
                WHERE btrim({col_code}::text) = :c
                  AND COALESCE(is_active, TRUE)
                """
            ),
            {"c": code},
        ).fetchone()
    return str(row.name) if row and row.name else ""


def _region_code_in_catalog(db: Session, level: RegionLevel, code: str) -> bool:
    if level == "city":
        return bool(_sigungu_codes_for_city_bucket(db, code))
    col_map = {
        "sido": "sido_code",
        "sigungu": "sigungu_code",
        "eupmyeondong": "eupmyeondong_code",
    }
    col = col_map[level]
    row = db.execute(
        text(
            f"""
            SELECT 1
            FROM region_codes
            WHERE btrim({col}::text) = :c
              AND COALESCE(is_active, TRUE)
            LIMIT 1
            """
        ),
        {"c": code},
    ).fetchone()
    return row is not None


def _upper_ledger_region_pred(db: Session, *, level: RegionLevel, code: str) -> tuple[str, dict]:
    """IMP-016 용도군 원장 재집계의 지역 조건.

    상위 지역 산하 활성 법정동·리(region_codes) → 이력 코드 확장(`expand_to_ledger_codes`) 후
    법정코드 `=`/`IN`. 기본통계 bulk·필터 분석과 같은 규칙이다.
    기존 폴백(`_tx_where_for_level`)의 이력 접두 규칙은 분할된 시군구에서 옛 코드 전체를
    끌어온다(예: 화성시 만세구 41591 → 옛 화성시 41590 접두 전부). 그래서 여기서는 쓰지 않는다.
    """
    if level == "city":
        sgs = _sigungu_codes_for_city_bucket(db, code)
        col, keys = "sigungu_code", sgs
    else:
        col = {"sido": "sido_code", "sigungu": "sigungu_code", "eupmyeondong": "eupmyeondong_code"}[level]
        keys = [code]
    rows = db.execute(
        text(
            f"""
            SELECT DISTINCT btrim(beopjungri_code::text) AS bc
            FROM region_codes
            WHERE btrim({col}::text) = ANY(:keys)
              AND COALESCE(is_active, TRUE)
            """
        ),
        {"keys": list(keys)},
    ).fetchall()
    codes = sorted({str(r.bc).strip() for r in rows if r.bc})
    if not codes:
        return "FALSE", {}
    ledger = expand_to_ledger_codes(db, codes) or codes
    return beopjungri_eq_or_in(
        ledger,
        column="beopjungri_code",
        eq_key="region_code",
        in_key="codes",
        expand_flag="_expand_codes",
    )


def _fetch_tx_trips_for_upper(
    db: Session,
    *,
    level: RegionLevel,
    code: str,
    period_start: date,
    period_end: date,
    matrix_mode: str = "category",
) -> list[tuple[str, str, float]]:
    land_expr = (
        "COALESCE(jimok_group_code, 'other')"
        if matrix_mode_to_col_axis(matrix_mode) == "group"
        else "land_category_resolved"
    )
    if level == "city":
        sgs = _sigungu_codes_for_city_bucket(db, code)
        if not sgs:
            return []
        in_clause = ", ".join(f":c{i}" for i in range(len(sgs)))
        params: dict = {f"c{i}": s for i, s in enumerate(sgs)}
        params["ps"] = period_start
        params["pe"] = period_end
        where = f"sigungu_code IN ({in_clause})"
    else:
        where, tx_params = _tx_where_for_level(db, level, code)
        params = {**tx_params, "ps": period_start, "pe": period_end}

    rows = db.execute(
        text(
            f"""
            SELECT zone_type_resolved AS zone_type,
                   {land_expr} AS land_category,
                   unit_price_per_sqm::float8 AS up
            FROM land_transactions_resolved
            WHERE {where}
              AND is_valid IS TRUE
              AND is_cancelled IS FALSE
              AND unit_price_per_sqm IS NOT NULL
              AND contract_date IS NOT NULL
              AND contract_date >= :ps
              AND contract_date <= :pe
            """
        ),
        params,
    ).fetchall()
    trips: list[tuple[str, str, float]] = []
    for r in rows:
        zt = (r.zone_type or "").strip() or "UNKNOWN"
        lc = (r.land_category or "").strip() or "UNKNOWN"
        try:
            p = float(r.up)
        except (TypeError, ValueError):
            continue
        if p == p:
            trips.append((zt, lc, p))
    return trips


def _compute_upper_bundle_from_transactions(
    db: Session,
    *,
    level: RegionLevel,
    code: str,
    period_start: date,
    period_end: date,
    matrix_mode: str = "category",
) -> tuple[StatsResult, dict[str, StatsResult], dict[str, StatsResult], list[MatrixCell]]:
    trips = _fetch_tx_trips_for_upper(
        db,
        level=level,
        code=code,
        period_start=period_start,
        period_end=period_end,
        matrix_mode=matrix_mode,
    )
    if not trips:
        return StatsResult(count=0), {}, {}, []

    zones = sorted({t[0] for t in trips})
    cats_sorted = sorted({t[1] for t in trips})

    def prices_for(zone: str, cat: str) -> list[float]:
        return [
            p
            for zt, lc, p in trips
            if (zone == "ALL" or zt == zone) and (cat == "ALL" or lc == cat)
        ]

    total = _stats_dict_to_result(compute_stats(prices_for("ALL", "ALL")))
    by_zone = {
        zone: _stats_dict_to_result(compute_stats(prices_for(zone, "ALL")))
        for zone in zones
    }
    by_land_category = {
        lc: _stats_dict_to_result(compute_stats(prices_for("ALL", lc)))
        for lc in cats_sorted
    }
    matrix = [
        MatrixCell(
            zone_type=zone,
            land_category=cat,
            stats=_stats_dict_to_result(compute_stats(prices_for(zone, cat))),
        )
        for zone, cat in product(zones, cats_sorted)
    ]
    by_land_category, matrix = _relabel_upper_land_axis(
        by_land_category, matrix, matrix_mode=matrix_mode
    )
    return total, by_zone, by_land_category, matrix


def _relabel_upper_land_axis(
    by_land_category: dict[str, StatsResult],
    matrix: list[MatrixCell],
    *,
    matrix_mode: str,
) -> tuple[dict[str, StatsResult], list[MatrixCell]]:
    if matrix_mode_to_col_axis(matrix_mode) != "group":
        return by_land_category, matrix
    by_land = {
        display_land_key(k, matrix_mode=matrix_mode): v
        for k, v in by_land_category.items()
    }
    mtx = [
        MatrixCell(
            zone_type=c.zone_type,
            land_category=display_land_key(c.land_category, matrix_mode=matrix_mode),
            stats=c.stats,
        )
        for c in matrix
    ]
    return by_land, mtx


def _parse_preagg_rows(
    rows: list,
    *,
    matrix_mode: str = "category",
) -> tuple[StatsResult | None, dict[str, StatsResult], dict[str, StatsResult], list[MatrixCell]]:
    total: Optional[StatsResult] = None
    by_zone: dict[str, StatsResult] = {}
    by_land_category: dict[str, StatsResult] = {}
    matrix: list[MatrixCell] = []
    for r in rows:
        zt = (r.zone_type or "ALL").strip() or "ALL"
        lc = (r.land_category or "ALL").strip() or "ALL"
        stats = _row_to_stats(r)
        if zt == "ALL" and lc == "ALL":
            total = stats
        elif zt != "ALL" and lc == "ALL":
            by_zone[zt] = stats
        elif zt == "ALL" and lc != "ALL":
            by_land_category[lc] = stats
        else:
            matrix.append(MatrixCell(zone_type=zt, land_category=lc, stats=stats))
    by_land_category, matrix = _relabel_upper_land_axis(
        by_land_category, matrix, matrix_mode=matrix_mode
    )
    return total, by_zone, by_land_category, matrix


def _row_to_stats(r) -> StatsResult:
    return StatsResult(
        count=int(r.count),
        mean=float(r.mean) if r.mean is not None else None,
        std=float(r.std) if r.std is not None else None,
        ci_lower=float(r.ci_lower) if r.ci_lower is not None else None,
        ci_upper=float(r.ci_upper) if r.ci_upper is not None else None,
        min=float(r.p_min) if r.p_min is not None else None,
        p25=float(r.p25) if r.p25 is not None else None,
        median=float(r.median) if r.median is not None else None,
        p75=float(r.p75) if r.p75 is not None else None,
        max=float(r.p_max) if r.p_max is not None else None,
        is_reliable=int(r.count) >= 15,
    )


def _resolve_as_of(
    db: Session, *, explicit: date | None, level: RegionLevel, code: str,
    window_years: int, col_axis: str,
) -> date:
    preferred = preferred_land_stats_month(db, explicit)
    if preferred is not None:
        return preferred
    latest = db.execute(text("""
        SELECT as_of_month
        FROM land_upper_stats_v2
        WHERE region_level = :level AND region_code = :code
          AND window_years = :w AND col_axis = :axis
          AND zone_type = 'ALL' AND land_category = 'ALL'
        ORDER BY as_of_month DESC
        LIMIT 1
    """), {"level": level, "code": code, "w": window_years, "axis": col_axis}).scalar()
    if latest is not None:
        return latest
    # 이 지역의 사전집계가 없는 경우에도 최신 적재월 기준으로 원장 폴백.
    return db.execute(text("SELECT MAX(as_of_month) FROM land_upper_stats_v2")).scalar() or default_as_of_month_for_service()


def _fetch_zone_cat_rows(
    db: Session,
    *,
    level: RegionLevel,
    code: str,
    as_of: date,
    window_years: int,
    col_axis: str = "category",
) -> list:
    return db.execute(
        text(
            """
            SELECT zone_type, land_category,
                   count, mean, std, ci_lower, ci_upper,
                   p_min, p25, median, p75, p_max
            FROM land_upper_stats_v2
            WHERE region_level = :level
              AND btrim(region_code::text) = :code
              AND as_of_month = :as_of
              AND window_years = :w
              AND col_axis = :axis
            """
        ),
        {
            "level": level,
            "code": code,
            "as_of": as_of,
            "w": window_years,
            "axis": col_axis,
        },
    ).fetchall()


def _by_year_upper(
    db: Session,
    *,
    level: RegionLevel,
    code: str,
    period_start: date,
    period_end: date,
) -> list[YearlyTradeStat]:
    """land_transactions 의 region_level/code 별 contract_year 총계."""
    y0 = date(period_start.year, 1, 1)
    if level == "city":
        sgs = _sigungu_codes_for_city_bucket(db, code)
        if not sgs:
            out_empty = [
                YearlyTradeStat(year=y, count=0)
                for y in range(int(period_start.year), int(period_end.year) + 1)
            ]
            return attach_population_year_end_for_upper_level(
                db, level=level, upper_code=code, items=out_empty
            )
        in_clause = ", ".join(f":c{i}" for i in range(len(sgs)))
        params: dict = {f"c{i}": s for i, s in enumerate(sgs)}
        params["d0"] = y0
        params["d1"] = period_end
        where = f"sigungu_code IN ({in_clause})"
    else:
        where, tx_params = _tx_where_for_level(db, level, code)
        params = {**tx_params, "d0": y0, "d1": period_end}
    rows = db.execute(
        text(
            f"""
            SELECT contract_year::int AS y,
                   COUNT(*)::int AS cnt,
                   COALESCE(SUM(total_price_10k), 0) AS sum_price,
                   COALESCE(SUM(area_sqm), 0) AS sum_area
            FROM land_transactions
            WHERE {where}
              AND is_valid IS TRUE
              AND contract_date IS NOT NULL
              AND contract_date >= :d0
              AND contract_date <= :d1
            GROUP BY contract_year
            ORDER BY contract_year
            """
        ),
        params,
    ).fetchall()
    y_map = {int(r.y): r for r in rows}
    out: list[YearlyTradeStat] = []
    for y in range(int(period_start.year), int(period_end.year) + 1):
        r = y_map.get(y)
        if r:
            sp = float(r.sum_price)
            sa = float(r.sum_area)
            unit = (sp / sa) if sa > 0 else None
            out.append(
                YearlyTradeStat(
                    year=y,
                    count=int(r.cnt),
                    total_price_10k_sum=sp,
                    area_sqm_sum=sa,
                    unit_price_per_sqm=unit,
                )
            )
        else:
            out.append(YearlyTradeStat(year=y, count=0))
    return attach_population_year_end_for_upper_level(
        db, level=level, upper_code=code, items=out
    )


def _by_year_upper_calendar_reference(
    db: Session,
    *,
    level: RegionLevel,
    code: str,
    period_start: date,
    period_end: date,
) -> list[YearlyTradeStat]:
    y0, y1 = int(period_start.year), int(period_end.year)
    d0, d1 = date(y0, 1, 1), date(y1, 12, 31)
    if level == "city":
        sgs = _sigungu_codes_for_city_bucket(db, code)
        if not sgs:
            out_empty = [YearlyTradeStat(year=y, count=0) for y in range(y0, y1 + 1)]
            return attach_population_year_end_for_upper_level(
                db, level=level, upper_code=code, items=out_empty
            )
        in_clause = ", ".join(f":ca{i}" for i in range(len(sgs)))
        params: dict = {f"ca{i}": s for i, s in enumerate(sgs)}
        params["d0"] = d0
        params["d1"] = d1
        where = f"sigungu_code IN ({in_clause})"
    else:
        where, tx_params = _tx_where_for_level(db, level, code)
        params = {**tx_params, "d0": d0, "d1": d1}

    rows = db.execute(
        text(
            f"""
            SELECT contract_year::int AS y,
                   COUNT(*)::int AS cnt,
                   COALESCE(SUM(total_price_10k), 0) AS sum_price,
                   COALESCE(SUM(area_sqm), 0) AS sum_area
            FROM land_transactions
            WHERE {where}
              AND is_valid IS TRUE
              AND contract_date IS NOT NULL
              AND contract_date >= :d0 AND contract_date <= :d1
            GROUP BY contract_year
            ORDER BY contract_year
            """
        ),
        params,
    ).fetchall()
    y_map = {int(r.y): r for r in rows}
    items: list[YearlyTradeStat] = []
    for y in range(y0, y1 + 1):
        row = y_map.get(y)
        if row and int(row.cnt or 0) > 0:
            cnt = int(row.cnt)
            sp = float(row.sum_price)
            sa = float(row.sum_area)
            unit = (sp / sa) if sa > 0 else None
            items.append(
                YearlyTradeStat(
                    year=y,
                    count=cnt,
                    total_price_10k_sum=sp,
                    area_sqm_sum=sa,
                    unit_price_per_sqm=unit,
                )
            )
        else:
            items.append(YearlyTradeStat(year=y, count=0))
    return attach_population_year_end_for_upper_level(
        db, level=level, upper_code=code, items=items
    )


@router.get(
    "/upper-stats/{level}/{code}",
    response_model=UpperStatsV2Response,
    summary="상위 행정구역 단건 사전집계 조회 (matrix·by_year 포함)",
)
def get_upper_stats(
    level: RegionLevel,
    code: str,
    window_years: int = Query(5, ge=1, le=MAX_WINDOW_YEARS),
    as_of_month: Optional[date] = Query(None),
    matrix_mode: Literal["category", "group"] = Query(
        "category",
        description="category=용도×지목(기본), group=용도×지목군",
    ),
    row_axis: Optional[Literal["zone", "zone_group"]] = Query(
        None,
        description="행 축: 생략·zone=용도지역(마트), zone_group=용도군(원장 재집계)",
    ),
    db: Session = Depends(get_db),
) -> UpperStatsV2Response:
    _ensure_upper_table(db)
    code = _validate_code(level, code)
    # D-028: GIS/UI historical prefix → canonical before mart lookup
    resolved = resolve_to_canonical(db, [code])
    code = resolved[0] if resolved else code
    if as_of_month is not None and as_of_month.day != 1:
        raise HTTPException(
            status_code=422,
            detail="as_of_month 는 YYYY-MM-01 형태여야 합니다.",
        )
    col_axis = matrix_mode_to_col_axis(matrix_mode)
    as_of = _resolve_as_of(
        db, explicit=as_of_month, level=level, code=code,
        window_years=window_years, col_axis=col_axis,
    )
    period_start, period_end = period_bounds_for_window(as_of, window_years)

    zg_extras: dict = {}
    grouped_rows = is_zone_group(row_axis)
    rows = (
        []
        if grouped_rows
        else _fetch_zone_cat_rows(
            db,
            level=level,
            code=code,
            as_of=as_of,
            window_years=window_years,
            col_axis=col_axis,
        )
    )
    if grouped_rows:
        # IMP-016: 마트는 칸 요약값만 있어 용도군으로 합칠 수 없다 → 원장 재집계.
        if not _region_code_in_catalog(db, level, code):
            raise HTTPException(
                status_code=404,
                detail=f"알 수 없는 상위지역: level={level} code={code}",
            )
        where, params = _upper_ledger_region_pred(db, level=level, code=code)
        total, by_zone, by_land_category, matrix, zg_extras = zone_group_bundle_from_ledger(
            lambda sql, p: execute_expanding(db, sql, p),
            region_pred=where,
            params=params,
            period_start=period_start,
            period_end=period_end,
            matrix_mode=matrix_mode,
        )
    elif rows:
        total, by_zone, by_land_category, matrix = _parse_preagg_rows(
            rows, matrix_mode=matrix_mode
        )
        if total is None:
            raise HTTPException(
                status_code=404,
                detail="ALL/ALL 사전집계 행을 찾지 못했습니다(adapter/build 점검 필요).",
            )
    elif _region_code_in_catalog(db, level, code):
        total, by_zone, by_land_category, matrix = _compute_upper_bundle_from_transactions(
            db,
            level=level,
            code=code,
            period_start=period_start,
            period_end=period_end,
            matrix_mode=matrix_mode,
        )
    else:
        raise HTTPException(
            status_code=404,
            detail=(
                f"해당 상위지역 사전집계 없음: level={level} code={code} "
                f"as_of_month={as_of} window_years={window_years} matrix_mode={matrix_mode}. "
                "build_upper_stats_v2.py 적재 여부를 확인하세요."
            ),
        )

    by_year = _by_year_upper(
        db,
        level=level,
        code=code,
        period_start=period_start,
        period_end=period_end,
    )
    by_year_calendar_reference = _by_year_upper_calendar_reference(
        db,
        level=level,
        code=code,
        period_start=period_start,
        period_end=period_end,
    )

    return UpperStatsV2Response(
        region_level=level,
        region_code=code,
        region_name=_region_name(db, level, code),
        as_of_month=as_of,
        stats_reference_date=stats_ui_reference_date(as_of),
        period_start=period_start,
        period_end=period_end,
        window_years=window_years,
        total=total,
        by_year=by_year,
        by_year_calendar_reference=by_year_calendar_reference,
        by_zone=by_zone,
        by_land_category=by_land_category,
        matrix=matrix,
        matrix_mode=matrix_mode,
        **zg_extras,
    )
