# -*- coding: utf-8 -*-
"""IMP-025: 상위 지역 원장 조건이 인덱스를 쓰는 모양인지, 연도별 두 표를 한 번에 내는지."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from app.routers import upper_stats
from app.routers.upper_stats import _by_year_upper_pair, _tx_where_for_level
from app.schemas import YearlyTradeStat

PERIOD = {"period_start": date(2021, 12, 1), "period_end": date(2024, 11, 30)}


class FakeDb:
    """원장 조회만 받는다. 보낸 SQL 과 바인드를 남긴다."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.calls: list[tuple[str, dict]] = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), dict(params or {})))
        return SimpleNamespace(fetchall=lambda: self.rows)


def row(y, window, calendar):
    return SimpleNamespace(
        y=y,
        cnt_window=window[0], sum_price_window=window[1], sum_area_window=window[2],
        cnt_calendar=calendar[0], sum_price_calendar=calendar[1], sum_area_calendar=calendar[2],
    )


@pytest.fixture
def codes(monkeypatch):
    """`_ledger_codes_for_level` 이 줄 앞자리 목록을 정한다."""
    def set_codes(*values):
        monkeypatch.setattr(upper_stats, "_ledger_codes_for_level", lambda *a: (list(values), []))
    return set_codes


@pytest.fixture
def population(monkeypatch):
    calls = []

    def fake(db, *, level, upper_code, items):
        calls.append((level, upper_code))
        return [it.model_copy(update={"population_year_end": it.year * 10}) for it in items]

    monkeypatch.setattr(upper_stats, "attach_population_year_end_for_upper_level", fake)
    return calls


@pytest.mark.parametrize("level,column", [("sido", "sido_code"), ("sigungu", "sigungu_code")])
def test_sido_sigungu_use_scalar_in_binds(codes, level, column):
    codes("A")
    assert _tx_where_for_level(None, level, "x") == (f"{column} IN (:tx0)", {"tx0": "A"})
    codes("A", "B", "C")
    assert _tx_where_for_level(None, level, "x") == (
        f"{column} IN (:tx0, :tx1, :tx2)", {"tx0": "A", "tx1": "B", "tx2": "C"},
    )


def test_eupmyeondong_uses_code_range(codes):
    codes("43113310")
    assert _tx_where_for_level(None, "eupmyeondong", "x") == (
        "beopjungri_code BETWEEN :txa0 AND :txb0", {"txa0": "4311331000", "txb0": "4311331099"},
    )


def test_eupmyeondong_skips_codes_that_are_not_eight_digits(codes):
    codes("4311", "43113310", "4311331A", "431133100")
    where, params = _tx_where_for_level(None, "eupmyeondong", "x")
    assert where == "beopjungri_code BETWEEN :txa0 AND :txb0"
    assert params == {"txa0": "4311331000", "txb0": "4311331099"}


@pytest.mark.parametrize("level,values", [
    ("eupmyeondong", ["4311"]), ("eupmyeondong", []), ("sido", []), ("sigungu", []),
])
def test_no_usable_code_matches_nothing(codes, level, values):
    codes(*values)
    assert _tx_where_for_level(None, level, "x") == ("FALSE", {})


@pytest.mark.parametrize("level,values", [
    ("sido", ["43", "44"]), ("sigungu", ["43111"]), ("eupmyeondong", ["43113310", "43113311"]),
])
def test_region_columns_are_never_wrapped(codes, level, values):
    codes(*values)
    where, _ = _tx_where_for_level(None, level, "x")
    for banned in ("ANY", "LEFT", "::", "btrim", "substring"):
        assert banned not in where


@pytest.mark.parametrize("level,values", [
    ("sido", ["43"]), ("sigungu", ["43111"]), ("eupmyeondong", ["43113310"]), ("city", ["43111", "43112"]),
])
def test_ledger_is_read_once_per_request(codes, population, monkeypatch, level, values):
    codes(*values)
    monkeypatch.setattr(upper_stats, "_sigungu_codes_for_city_bucket", lambda *a: values)
    db = FakeDb()
    _by_year_upper_pair(db, level=level, code="x", **PERIOD)
    assert len(db.calls) == 1
    sql, params = db.calls[0]
    assert "FROM land_transactions" in sql and "FILTER (WHERE contract_date <= :window_end)" in sql
    assert "is_valid IS TRUE" in sql and "is_cancelled" not in sql
    assert (params["d0"], params["window_end"], params["d1"]) == (
        date(2021, 1, 1), date(2024, 11, 30), date(2024, 12, 31),
    )
    # 계약연도 조건은 시도에만 붙는다.
    assert ("contract_year BETWEEN :y0 AND :y1" in sql) is (level == "sido")
    assert (params.get("y0"), params.get("y1")) == ((2021, 2024) if level == "sido" else (None, None))
    assert len(population) == 1


def test_two_tables_differ_only_after_window_end(codes, population):
    codes("43111")
    db = FakeDb([
        row(2023, (2, 300, 10), (2, 300, 10)),
        row(2024, (3, 600, 20), (5, 1000, 50)),
        row(2030, (9, 9, 9), (9, 9, 9)),  # 기간 밖 계약연도는 버린다
    ])
    window, calendar = _by_year_upper_pair(db, level="sigungu", code="x", **PERIOD)
    assert [w.year for w in window] == [c.year for c in calendar] == [2021, 2022, 2023, 2024]
    assert window[2] == calendar[2]
    assert (window[3].count, window[3].unit_price_per_sqm) == (3, 30.0)
    assert (calendar[3].count, calendar[3].unit_price_per_sqm) == (5, 20.0)


def test_year_with_no_window_rows_equals_missing_row(codes, population):
    codes("43111")
    window, calendar = _by_year_upper_pair(
        FakeDb([row(2024, (0, 0, 0), (4, 800, 40))]), level="sigungu", code="x", **PERIOD
    )
    assert window[3] == YearlyTradeStat(year=2024, count=0, population_year_end=20240)
    assert calendar[3].count == 4
    assert window[0] == calendar[0] == YearlyTradeStat(year=2021, count=0, population_year_end=20210)


def test_zero_area_has_no_unit_price(codes, population):
    codes("43111")
    window, _ = _by_year_upper_pair(
        FakeDb([row(2024, (1, 100, 0), (1, 100, 0))]), level="sigungu", code="x", **PERIOD
    )
    assert (window[3].total_price_10k_sum, window[3].unit_price_per_sqm) == (100.0, None)


def test_population_is_shared_but_items_are_separate(codes, population):
    codes("43111")
    window, calendar = _by_year_upper_pair(FakeDb(), level="sigungu", code="x", **PERIOD)
    assert [w.population_year_end for w in window] == [c.population_year_end for c in calendar]
    window[0].population_year_end = -1
    assert calendar[0].population_year_end == 20210


def test_region_without_codes_skips_the_ledger(population, monkeypatch):
    monkeypatch.setattr(upper_stats, "_sigungu_codes_for_city_bucket", lambda *a: [])
    db = FakeDb()
    window, calendar = _by_year_upper_pair(db, level="city", code="99990", **PERIOD)
    assert db.calls == []
    assert window == calendar and all(w.count == 0 for w in window)
