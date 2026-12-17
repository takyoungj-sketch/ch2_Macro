"""IMP-031 — 저장 전 준비 검사 (DB 없음)."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))

import profile_readiness as pr  # noqa: E402

YEARS = [2024, 2025, 2026]
SIDOS = {"41", "43"}


def _land_years():
    return {(s, y) for s in SIDOS for y in YEARS}


def _table_years():
    return {t: _land_years() for t in pr.ANNUAL_TABLES}


def test_yearly_pass_and_stop():
    assert pr.check_yearly(SIDOS, YEARS, land_sido_years=_land_years(), table_sido_years=_table_years()) == []
    land = _land_years() - {("43", 2026)}
    tables = _table_years()
    tables["market_annual_stats"] = {(s, y) for s, y in _land_years() if y != 2026}
    del tables["built_annual_stats"]
    problems = pr.check_yearly(SIDOS, YEARS, land_sido_years=land, table_sido_years=tables)
    assert len(problems) == 5  # 토지 1, built 3개 연도, market 1개 연도
    assert "2026년 시도 43" in problems[0]


@pytest.mark.parametrize("table", pr.ANNUAL_TABLES)
def test_yearly_stops_when_one_sido_year_is_missing(table):
    tables = _table_years()
    tables[table] = tables[table] - {("43", 2025)}
    assert pr.check_yearly(SIDOS, YEARS, land_sido_years=_land_years(), table_sido_years=tables) == [
        f"연간표 {table} 행 없음: 2025년 시도 43"
    ]
    # --sido-code 로 다른 시도만 보면 통과
    assert pr.check_yearly({"41"}, YEARS, land_sido_years=_land_years(), table_sido_years=tables) == []


def test_market_pass_and_stop():
    traded = {("43", pr.LAND), ("43", "factory_market")}
    have = {("43", "land_forest"), ("43", "factory_market")}
    assert pr.check_market(traded, have) == []
    assert pr.check_market(traded, {("43", "factory_market")}) == ["market_stats 시도 행 없음: 시도 43 land"]
    # 거래가 원래 없는 시도·유형은 요구하지 않는다
    assert pr.check_market(set(), set()) == []


def test_composition_pass_and_stop():
    assert pr.check_composition(SIDOS, {"a": SIDOS | {"11"}}) == []
    assert pr.check_composition(SIDOS, {}) == []
    assert pr.check_composition(SIDOS, {"land_basic_stats_v2(group)": {"41"}}) == [
        "토지 구성 land_basic_stats_v2(group) 행 없음: 시도 43"
    ]


def test_population_pass_and_stop():
    ok = pr.check_population({"43111"}, {"43111": 1}, [], year=2026, month=12)
    assert ok == []
    problems = pr.check_population(
        {"43111", "43112"}, {"43111": 0}, ["4311110100"], year=2026, month=12
    )
    assert "활성 시군구 2곳" in problems[0]
    assert "두 번 들어간 코드 1개" in problems[1]


def test_partial_month_guard():
    as_of = date(2027, 1, 1)
    assert pr.partial_month_problem(as_of=as_of, stored_sidos=SIDOS, active_sidos=SIDOS) is None
    assert pr.partial_month_problem(as_of=as_of, stored_sidos=set(), active_sidos=SIDOS)
    assert pr.partial_month_problem(as_of=as_of, stored_sidos={"41"}, active_sidos=SIDOS)


def test_report_problems_exit(caplog):
    pr.report_problems([], allow_missing=False)
    with pytest.raises(SystemExit) as exc:
        pr.report_problems(["가", "나"], allow_missing=False)
    assert exc.value.code not in (0, None)
    assert "가" in caplog.text and "나" in caplog.text
    pr.report_problems(["가"], allow_missing=True)


def _patch_reads(monkeypatch, *, annual_market=True):
    monkeypatch.setattr(pr, "fetch_active_sidos", lambda conn, sido: {"43"})
    monkeypatch.setattr(pr, "_land_sido_years", lambda conn, years: {("43", y) for y in years})
    assets = {
        "built_annual_stats": "factory",
        "collective_commercial_region_annual_stats": "collective_shop",
        "market_annual_stats": "apartment_market",
    }
    monkeypatch.setattr(
        pr,
        "_annual_rows",
        lambda conn, table, col, years, sido: [(assets[table], "43", y) for y in years],
    )
    domains = {("43", "land_forest"), ("43", "factory_market"), ("43", "collective_shop_market")}
    if annual_market:
        domains.add(("43", "apartment_market"))
    monkeypatch.setattr(pr, "_market_sido_domains", lambda conn, **kw: domains)
    monkeypatch.setattr(pr, "_composition_sidos", lambda conn, **kw: set())
    monkeypatch.setattr(pr, "_population_state", lambda conn, **kw: ({"43111"}, {}, []))


def _collect(**skips):
    return pr.collect_problems(
        coll_conn=None,
        land_conn=None,
        built_conn=None,
        as_of=date(2027, 1, 1),
        market_as_of=date(2026, 12, 1),
        window_years=3,
        years=YEARS,
        **skips,
    )


def test_collect_reports_all_and_respects_skips(monkeypatch):
    _patch_reads(monkeypatch, annual_market=False)
    problems = _collect()
    text = "\n".join(problems)
    assert "apartment_market" in text
    assert "land_upper_stats_v2(category)" in text
    assert "land_upper_stats_v2(group)" in text
    assert "land_basic_stats_v2(group)" in text
    assert "2026년 12월 인구" in text

    skipped = _collect(skip_population=True, skip_composition=True, skip_jimok_group=True)
    assert skipped == ["market_stats 시도 행 없음: 시도 43 apartment_market"]
