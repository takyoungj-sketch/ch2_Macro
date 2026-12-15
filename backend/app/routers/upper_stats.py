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
from app.region_canonical import (
    expand_to_ledger_codes,
    load_history_snapshot,
    resolve_to_canonical,
)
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
# D-028: 이력의 옛 코드(43770340 등)로 남은 거래도 포함한다. 규칙은 `_ledger_codes_for_level`.
_TX_PREFIX_LEN: dict[RegionLevel, int] = {
    "sido": 2,
    "sigungu": 5,
    "eupmyeondong": 8,
}


def _active_beopjungri_under(db: Session, prefixes: list[str]) -> list[str]:
    """이 앞자리들로 시작하는 활성 법정동·리 코드."""
    ranges = " OR ".join(f"beopjungri_code BETWEEN :a{i} AND :b{i}" for i in range(len(prefixes)))
    params: dict[str, str] = {}
    for i, p in enumerate(prefixes):
        params[f"a{i}"] = p.ljust(10, "0")
        params[f"b{i}"] = p.ljust(10, "9")
    rows = db.execute(
        text(
            f"""
            SELECT beopjungri_code AS bc
            FROM region_codes
            WHERE ({ranges})
              AND COALESCE(is_active, TRUE)
            """
        ),
        params,
    ).fetchall()
    return [str(r.bc).strip() for r in rows]


def _ledger_codes_under(
    db: Session, level: RegionLevel, code: str, forward: dict[str, str]
) -> tuple[list[str], list[str]]:
    """이 지역 거래를 원장에서 찾을 (앞자리 목록, 옛 법정동 코드 10자리 목록).

    이 지역 자신의 앞자리는 늘 앞자리로 잡는다. 이력에서 온 옛 앞자리는 통째로 이 지역으로
    왔을 때만 앞자리로 잡는다. 여러 지역으로 나뉘었거나 일부만 옮겨 와 옛 앞자리가 아직
    활성이면, 이 지역으로 이어지는 옛 법정동 코드만 낱개로 잡는다(옆 지역 거래가 섞이지 않게).
    """
    n = _TX_PREFIX_LEN[level]
    own = code[:n]
    moved: dict[str, list[str]] = {}
    for old, new in forward.items():
        if len(old) >= n and old[:n] != own and new[:n] == own:
            moved.setdefault(old[:n], []).append(old)
    if not moved:
        return [own], []
    split = {old[:n] for old, new in forward.items() if old[:n] in moved and new[:n] != own}
    split |= {bc[:n] for bc in _active_beopjungri_under(db, sorted(moved))} & moved.keys()
    prefixes = sorted({own} | (moved.keys() - split))
    return prefixes, sorted(old for p in split for old in moved[p] if len(old) == 10)


def _ledger_codes_for_level(
    db: Session, level: RegionLevel, code: str
) -> tuple[list[str], list[str]]:
    """(앞자리 목록, 옛 법정동 코드 목록). city(시 묶음)는 든 시군구들의 것을 겹치지 않게 합친다."""
    canonical = (code or "").strip()
    if level == "city":
        unit, codes = "sigungu", _sigungu_codes_for_city_bucket(db, canonical)
    else:
        unit, codes = level, [canonical] if canonical else []
    if not codes:
        return [], []
    forward = load_history_snapshot(db).forward
    prefixes: set[str] = set()
    old_codes: set[str] = set()
    for c in codes:
        found, old = _ledger_codes_under(db, unit, c, forward)
        prefixes.update(found)
        old_codes.update(old)
    n = _TX_PREFIX_LEN[unit]
    return sorted(prefixes), sorted(o for o in old_codes if o[:n] not in prefixes)


def _in_pred(column: str, codes: list[str], key: str) -> tuple[str, dict[str, str]]:
    """`column IN (:key0, …)`. 낱개 바인드라 CHAR 열 그대로 비교돼 인덱스를 쓴다(`= ANY(text[])` 금지)."""
    if not codes:
        return "FALSE", {}
    params = {f"{key}{i}": c for i, c in enumerate(codes)}
    return f"{column} IN ({', '.join(f':{k}' for k in params)})", params


def _tx_where_for_level(
    db: Session, level: RegionLevel, code: str
) -> tuple[str, dict[str, str]]:
    """원장 지역 조건. 열을 감싸지 않아 인덱스를 쓴다. 규칙: docs/LAND_LEDGER_QUERY_PERF.md"""
    prefixes, old_codes = _ledger_codes_for_level(db, level, code)
    parts: list[str] = []
    params: dict[str, str] = {}
    if level != "eupmyeondong":
        if prefixes:
            column = "sido_code" if level == "sido" else "sigungu_code"
            pred, params = _in_pred(column, prefixes, "c" if level == "city" else "tx")
            parts.append(pred)
    else:
        # 읍면동: 앞 8자리가 같은 법정동 = 코드+00 ~ 코드+99. 8자리 숫자가 아니면 맞는 행이 없다.
        for c in prefixes:
            if len(c) != 8 or not (c.isascii() and c.isdigit()):
                continue
            i = len(parts)
            parts.append(f"beopjungri_code BETWEEN :txa{i} AND :txb{i}")
            params[f"txa{i}"] = f"{c}00"
            params[f"txb{i}"] = f"{c}99"
    if old_codes:
        pred, old_params = _in_pred("beopjungri_code", old_codes, "txo")
        parts.append(pred)
        params.update(old_params)
    if not parts:
        return "FALSE", {}
    return (parts[0] if len(parts) == 1 else f"({' OR '.join(parts)})"), params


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
    연도별 표·폴백(`_tx_where_for_level`)은 같은 거래를 앞자리로 잡는 더 짧은 조건을 쓴다.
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
    region_where: tuple[str, dict[str, str]] | None = None,
) -> list[tuple[str, str, float]]:
    """region_where: 이미 만든 `_tx_where_for_level` 결과."""
    land_expr = (
        "COALESCE(jimok_group_code, 'other')"
        if matrix_mode_to_col_axis(matrix_mode) == "group"
        else "land_category_resolved"
    )
    where, tx_params = region_where or _tx_where_for_level(db, level, code)
    if where == "FALSE":
        return []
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
    region_where: tuple[str, dict[str, str]] | None = None,
) -> tuple[StatsResult, dict[str, StatsResult], dict[str, StatsResult], list[MatrixCell]]:
    trips = _fetch_tx_trips_for_upper(
        db,
        level=level,
        code=code,
        period_start=period_start,
        period_end=period_end,
        matrix_mode=matrix_mode,
        region_where=region_where,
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


def _yearly_stat(year: int, count, sum_price, sum_area) -> YearlyTradeStat:
    """0건인 해는 원장에 행이 없는 해와 같은 값이다."""
    cnt = int(count or 0)
    if cnt == 0:
        return YearlyTradeStat(year=year, count=0)
    sp = float(sum_price)
    sa = float(sum_area)
    return YearlyTradeStat(
        year=year,
        count=cnt,
        total_price_10k_sum=sp,
        area_sqm_sum=sa,
        unit_price_per_sqm=(sp / sa) if sa > 0 else None,
    )


def _by_year_upper_pair(
    db: Session,
    *,
    level: RegionLevel,
    code: str,
    period_start: date,
    period_end: date,
    region_where: tuple[str, dict[str, str]] | None = None,
) -> tuple[list[YearlyTradeStat], list[YearlyTradeStat]]:
    """연도별 총계 두 벌(window = period_end 까지, calendar = 그 해 말까지)을 원장 1회 조회로 만든다."""
    y0, y1 = int(period_start.year), int(period_end.year)
    where, params = region_where or _tx_where_for_level(db, level, code)
    if level == "sido" and where != "FALSE":
        # 인덱스 (sido_code, contract_year). contract_date 는 적재 때 contract_year 로 만들어 연도가 같다.
        where += " AND contract_year BETWEEN :y0 AND :y1"
        params = {**params, "y0": y0, "y1": y1}
    rows = [] if where == "FALSE" else db.execute(
        text(
            f"""
            SELECT contract_year::int AS y,
                   COUNT(*) FILTER (WHERE contract_date <= :window_end)::int AS cnt_window,
                   COALESCE(SUM(total_price_10k) FILTER (WHERE contract_date <= :window_end), 0)
                       AS sum_price_window,
                   COALESCE(SUM(area_sqm) FILTER (WHERE contract_date <= :window_end), 0)
                       AS sum_area_window,
                   COUNT(*)::int AS cnt_calendar,
                   COALESCE(SUM(total_price_10k), 0) AS sum_price_calendar,
                   COALESCE(SUM(area_sqm), 0) AS sum_area_calendar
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
        {**params, "window_end": period_end, "d0": date(y0, 1, 1), "d1": date(y1, 12, 31)},
    ).fetchall()
    y_map = {int(r.y): r for r in rows}
    window: list[YearlyTradeStat] = []
    calendar: list[YearlyTradeStat] = []
    for y in range(y0, y1 + 1):
        r = y_map.get(y)
        if r is None:
            window.append(YearlyTradeStat(year=y, count=0))
            calendar.append(YearlyTradeStat(year=y, count=0))
            continue
        window.append(_yearly_stat(y, r.cnt_window, r.sum_price_window, r.sum_area_window))
        calendar.append(_yearly_stat(y, r.cnt_calendar, r.sum_price_calendar, r.sum_area_calendar))
    # 지역·연도가 같으므로 연말 인구는 한 번만 구해 두 표에 넣는다.
    window = attach_population_year_end_for_upper_level(
        db, level=level, upper_code=code, items=window
    )
    for w, c in zip(window, calendar):
        c.population_year_end = w.population_year_end
    return window, calendar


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
    # city 는 시 묶음 번호다. 옛 시군구 코드와 숫자가 같을 수 있어 바꾸지 않는다.
    if level != "city":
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

    # 이력은 여기서 한 번만 읽어 폴백과 연도별 표가 함께 쓴다.
    region_where = _tx_where_for_level(db, level, code)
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
            region_where=region_where,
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

    by_year, by_year_calendar_reference = _by_year_upper_pair(
        db,
        level=level,
        code=code,
        period_start=period_start,
        period_end=period_end,
        region_where=region_where,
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
