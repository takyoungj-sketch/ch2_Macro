#!/usr/bin/env python3
"""
지역프로필을 저장하기 전에 빠진 자료가 있는지 본다 (IMP-031). DB를 읽기만 한다.

  python profile_readiness.py --as-of 2027-01-01 --market-as-of 2026-12-01

문제가 하나라도 있으면 이유를 모두 출력하고 종료 코드 1.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import text

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "pipeline"))

log = logging.getLogger(__name__)

DEFAULT_POPULATION_MONTH = 12

# 연간표의 자산 구분 → market_stats 도메인. "land" 는 land_* 아무 것이나.
LAND = "land"
BUILT_DOMAIN = {
    "commercial": "commercial_market",
    "factory": "factory_market",
    "detached": "detached_market",
}
CC_DOMAIN = {
    "collective_shop": "collective_shop_market",
    "collective_factory": "collective_factory_market",
}
ANNUAL_TABLES = (
    "built_annual_stats",
    "collective_commercial_region_annual_stats",
    "market_annual_stats",
)


# ---------------------------------------------------------------------------
# 판정 (DB 없음)
# ---------------------------------------------------------------------------


def check_yearly(
    sidos: set[str],
    years: list[int],
    *,
    land_sido_years: set[tuple[str, int]],
    table_sido_years: dict[str, set[tuple[str, int]]],
) -> list[str]:
    problems: list[str] = []
    for year in years:
        missing = sorted(s for s in sidos if (s, year) not in land_sido_years)
        if missing:
            problems.append(f"토지 연간 거래 없음: {year}년 시도 {', '.join(missing)}")
    # 연간표는 유형과 상관없이 시도 × 연도마다 시도 행이 하나 이상 있어야 한다.
    for table in ANNUAL_TABLES:
        have = table_sido_years.get(table, set())
        for year in years:
            missing = sorted(s for s in sidos if (s, year) not in have)
            if missing:
                problems.append(f"연간표 {table} 행 없음: {year}년 시도 {', '.join(missing)}")
    return problems


def check_market(
    traded: set[tuple[str, str]],
    market_sido_domains: set[tuple[str, str]],
) -> list[str]:
    """traded = 최근 해에 거래가 있는 (시도, 유형). market_sido_domains = (시도, 도메인)."""
    have = set(market_sido_domains)
    have |= {(s, LAND) for s, d in market_sido_domains if d.startswith("land_")}
    return [
        f"market_stats 시도 행 없음: 시도 {sido} {domain}"
        for sido, domain in sorted(traded - have)
    ]


def check_composition(
    land_sidos: set[str],
    present: dict[str, set[str]],
) -> list[str]:
    """present = 검사 이름 → 행이 있는 시도. 뺀 항목은 present 에 넣지 않는다."""
    problems: list[str] = []
    for name, sidos in present.items():
        missing = sorted(land_sidos - sidos)
        if missing:
            problems.append(f"토지 구성 {name} 행 없음: 시도 {', '.join(missing)}")
    return problems


def check_population(
    active_sigungu: set[str],
    population_by_sigungu: dict[str, int],
    duplicate_codes: list[str],
    *,
    year: int,
    month: int,
) -> list[str]:
    problems: list[str] = []
    missing = sorted(s for s in active_sigungu if population_by_sigungu.get(s, 0) < 1)
    if missing:
        problems.append(
            f"{year}년 {month}월 인구가 없는 활성 시군구 {len(missing)}곳: {', '.join(missing)}"
        )
    if duplicate_codes:
        problems.append(
            f"{year}년 {month}월 인구가 두 번 들어간 코드 {len(duplicate_codes)}개: "
            f"{', '.join(duplicate_codes[:20])}"
        )
    return problems


def partial_month_problem(
    *,
    as_of: date,
    stored_sidos: set[str],
    active_sidos: set[str],
) -> str | None:
    """--sido-code 저장은 전국판이 이미 있는 달에만. 전국판 = 활성 시도가 모두 있는 달."""
    missing = active_sidos - stored_sidos
    if not active_sidos or missing:
        return (
            f"as_of={as_of} 에는 전국판이 없어 --sido-code 로 저장하지 않습니다 "
            f"(시도 행 {len(stored_sidos)}개, 빠진 시도 {', '.join(sorted(missing)) or '-'}). "
            "전국으로 먼저 만들거나 --dry-run 을 쓰세요."
        )
    return None


# ---------------------------------------------------------------------------
# 읽기
# ---------------------------------------------------------------------------


def _table_exists(conn, table: str) -> bool:
    return bool(
        conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table}"}).scalar()
    )


def fetch_active_sidos(land_conn, sido_code: str | None) -> set[str]:
    rows = land_conn.execute(
        text(
            """
            SELECT DISTINCT btrim(sido_code::text) FROM region_codes
            WHERE COALESCE(is_active, TRUE) AND btrim(sido_code::text) <> ''
            """
        )
    ).fetchall()
    sidos = {str(r[0]) for r in rows}
    return sidos & {sido_code} if sido_code else sidos


def fetch_stored_profile_sidos(
    coll_conn, *, profile_version: str, as_of: date, window_years: int
) -> set[str]:
    if not _table_exists(coll_conn, "regional_profile"):
        return set()
    rows = coll_conn.execute(
        text(
            """
            SELECT DISTINCT btrim(region_code::text) FROM regional_profile
            WHERE profile_version = :pv AND as_of_month = :as_of
              AND window_years = :wy AND region_level = 'sido'
            """
        ),
        {"pv": profile_version, "as_of": as_of, "wy": window_years},
    ).fetchall()
    return {str(r[0]) for r in rows}


def _land_sido_years(land_conn, years: list[int]) -> set[tuple[str, int]]:
    if not _table_exists(land_conn, "land_annual_stats"):
        return set()
    rows = land_conn.execute(
        text(
            """
            SELECT DISTINCT substring(btrim(beopjungri_code::text) from 1 for 2), calendar_year
            FROM land_annual_stats
            WHERE col_axis = 'category' AND zone_type = 'ALL' AND land_category = 'ALL'
              AND calendar_year = ANY(:years) AND transaction_count > 0
            """
        ),
        {"years": years},
    ).fetchall()
    return {(str(r[0]), int(r[1])) for r in rows}


def _annual_rows(
    conn, table: str, domain_col: str, years: list[int], sido_code: str | None
) -> list[tuple[str, str, int]]:
    """시도 행의 (자산, 시도, 연도)."""
    if not _table_exists(conn, table):
        return []
    rows = conn.execute(
        text(
            f"""
            SELECT DISTINCT {domain_col}, region_code, calendar_year
            FROM {table}
            WHERE region_level = 'sido' AND calendar_year = ANY(:years) AND count > 0
              AND (:sido IS NULL OR btrim(region_code::text) = :sido)
            """
        ),
        {"years": years, "sido": sido_code},
    ).fetchall()
    return [(str(r[0]).strip(), str(r[1]).strip(), int(r[2])) for r in rows]


def _market_sido_domains(
    coll_conn, *, market_as_of: date, window_years: int
) -> set[tuple[str, str]]:
    if not _table_exists(coll_conn, "market_stats"):
        return set()
    rows = coll_conn.execute(
        text(
            """
            SELECT DISTINCT region_code, market_domain FROM market_stats
            WHERE as_of_month = :as_of AND window_years = :wy
              AND region_level = 'sido' AND count > 0
            """
        ),
        {"as_of": market_as_of, "wy": window_years},
    ).fetchall()
    return {(str(r[0]).strip(), str(r[1]).strip()) for r in rows}


def _composition_sidos(
    land_conn, *, table: str, col_axis: str, market_as_of: date, window_years: int
) -> set[str]:
    if not _table_exists(land_conn, table):
        return set()
    if table == "land_upper_stats_v2":
        code_expr, level_clause = "region_code", "AND region_level = 'sido'"
    else:
        code_expr, level_clause = "substring(btrim(beopjungri_code::text) from 1 for 2)", ""
    rows = land_conn.execute(
        text(
            f"""
            SELECT DISTINCT {code_expr} FROM {table}
            WHERE as_of_month = :as_of AND window_years = :wy AND col_axis = :axis
              AND zone_type <> 'ALL' AND land_category <> 'ALL' {level_clause}
            """
        ),
        {"as_of": market_as_of, "wy": window_years, "axis": col_axis},
    ).fetchall()
    return {str(r[0]).strip() for r in rows}


def _population_state(
    land_conn, *, year: int, month: int, sido_code: str | None
) -> tuple[set[str], dict[str, int], list[str]]:
    active_rows = land_conn.execute(
        text(
            """
            SELECT DISTINCT btrim(sigungu_code::text) FROM region_codes
            WHERE COALESCE(is_active, TRUE) AND btrim(sigungu_code::text) <> ''
              AND (:sido IS NULL OR btrim(sido_code::text) = :sido)
            """
        ),
        {"sido": sido_code},
    ).fetchall()
    active = {str(r[0]) for r in active_rows}
    if not _table_exists(land_conn, "population_stats"):
        return active, {}, []
    params = {"yr": year, "pm": month, "pfx": f"{sido_code}%" if sido_code else "%"}
    # 빌더의 시군구 합산과 같은 조인
    pop_rows = land_conn.execute(
        text(
            """
            SELECT btrim(rc.sigungu_code::text), SUM(ps.total_population)
            FROM population_stats ps
            JOIN region_codes rc ON rc.beopjungri_code = ps.admin_code
            WHERE ps.stats_year = :yr AND ps.stats_month = :pm AND ps.admin_code LIKE :pfx
            GROUP BY 1
            """
        ),
        params,
    ).fetchall()
    dup_rows = land_conn.execute(
        text(
            """
            SELECT btrim(admin_code::text) FROM population_stats
            WHERE stats_year = :yr AND stats_month = :pm AND admin_code LIKE :pfx
            GROUP BY 1 HAVING COUNT(*) > 1 ORDER BY 1
            """
        ),
        params,
    ).fetchall()
    return (
        active,
        {str(r[0]): int(r[1] or 0) for r in pop_rows},
        [str(r[0]) for r in dup_rows],
    )


def collect_problems(
    *,
    coll_conn,
    land_conn,
    built_conn,
    as_of: date,
    market_as_of: date,
    window_years: int,
    years: list[int],
    sido_code: str | None = None,
    population_month: int = DEFAULT_POPULATION_MONTH,
    skip_population: bool = False,
    skip_composition: bool = False,
    skip_jimok_group: bool = False,
    skip_yearly_mix: bool = False,
) -> list[str]:
    problems: list[str] = []
    sidos = fetch_active_sidos(land_conn, sido_code)
    if not sidos:
        return [f"활성 시도가 없음 (region_codes, sido={sido_code})"]

    # 연도별 표는 시장 통계·토지 구성 검사의 기준이기도 하다.
    land_sido_years = _land_sido_years(land_conn, years)
    annual = {
        "built_annual_stats": _annual_rows(
            built_conn, "built_annual_stats", "asset_type", years, sido_code
        ),
        "collective_commercial_region_annual_stats": _annual_rows(
            coll_conn, "collective_commercial_region_annual_stats", "asset_type", years, sido_code
        ),
        "market_annual_stats": _annual_rows(
            coll_conn, "market_annual_stats", "market_domain", years, sido_code
        ),
    }
    if not skip_yearly_mix:
        problems += check_yearly(
            sidos,
            years,
            land_sido_years=land_sido_years,
            table_sido_years={t: {(s, y) for _, s, y in rows} for t, rows in annual.items()},
        )

    latest = max(years)
    land_sidos = {s for s, y in land_sido_years if y == latest and s in sidos}
    traded = {(s, LAND) for s in land_sidos}
    mapping = {
        "built_annual_stats": BUILT_DOMAIN.get,
        "collective_commercial_region_annual_stats": CC_DOMAIN.get,
        "market_annual_stats": lambda d: d,
    }
    for table, rows in annual.items():
        for asset, sido, year in rows:
            domain = mapping[table](asset)
            if domain and year == latest and sido in sidos:
                traded.add((sido, domain))
    problems += check_market(
        traded,
        _market_sido_domains(coll_conn, market_as_of=market_as_of, window_years=window_years),
    )

    present: dict[str, set[str]] = {}
    wanted: list[tuple[str, str]] = []
    if not skip_composition:
        wanted.append(("land_upper_stats_v2", "category"))
    if not skip_jimok_group:
        wanted += [("land_upper_stats_v2", "group"), ("land_basic_stats_v2", "group")]
    for table, axis in wanted:
        present[f"{table}({axis})"] = _composition_sidos(
            land_conn, table=table, col_axis=axis, market_as_of=market_as_of, window_years=window_years
        )
    problems += check_composition(land_sidos, present)

    if not skip_population:
        pop_year = as_of.year - 1
        active, by_sigungu, dups = _population_state(
            land_conn, year=pop_year, month=population_month, sido_code=sido_code
        )
        problems += check_population(
            active, by_sigungu, dups, year=pop_year, month=population_month
        )
    return problems


def report_problems(problems: list[str], *, allow_missing: bool) -> None:
    """문제를 모두 출력. allow_missing 이 아니면 SystemExit."""
    if not problems:
        log.info("준비 검사 통과")
        return
    for p in problems:
        log.error("준비 검사: %s", p)
    if allow_missing:
        log.warning("--allow-missing: %s건을 두고 계속합니다 (운영 생성에는 쓰지 않는다)", len(problems))
        return
    raise SystemExit(f"준비 검사 실패 {len(problems)}건 — 저장하지 않았습니다.")


def main() -> None:
    from build_regional_profile import (
        add_readiness_arguments,
        recent_complete_years,
        resolve_months,
    )
    from built.db_utils import get_built_engine
    from collective.db_utils import get_collective_engine, get_land_engine_for_region_copy

    p = argparse.ArgumentParser(description="지역프로필 준비 검사 (읽기만)")
    add_readiness_arguments(p)
    args = p.parse_args()
    as_of, market_as_of = resolve_months(args.as_of, args.market_as_of)

    with get_collective_engine().connect() as cconn, get_built_engine().connect() as bconn:
        with get_land_engine_for_region_copy().connect() as lconn:
            problems = collect_problems(
                coll_conn=cconn,
                land_conn=lconn,
                built_conn=bconn,
                as_of=as_of,
                market_as_of=market_as_of,
                window_years=args.window_years,
                years=recent_complete_years(as_of, args.yearly_mix_years),
                sido_code=(args.sido_code or "").strip() or None,
                population_month=args.population_month,
                skip_population=args.skip_population,
                skip_composition=args.skip_composition,
                skip_jimok_group=args.skip_jimok_group,
                skip_yearly_mix=args.skip_yearly_mix,
            )
    log.info("as_of=%s market_as_of=%s window=%sy", as_of, market_as_of, args.window_years)
    report_problems(problems, allow_missing=False)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    main()
