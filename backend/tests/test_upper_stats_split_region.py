# -*- coding: utf-8 -*-
"""IMP-026: 옛 앞자리가 나뉜 지역에서 옆 지역 거래가 섞이지 않는지 (가짜 이력·가짜 코드)."""
from __future__ import annotations

import re
from datetime import date
from types import SimpleNamespace

import pytest

from app.routers import upper_stats
from app.routers.upper_stats import (
    _by_year_upper_pair,
    _compute_upper_bundle_from_transactions,
    _ledger_codes_for_level,
    _tx_where_for_level,
)

# 옛 시군구 90100 → 세 구. 리 단위로 나뉜다.
THREE_WAY = {
    "9010010100": "9011010100",
    "9010010200": "9011010200",
    "9010010300": "9012010100",
    "9010025021": "9013025021",
}


class FakeDb:
    """이력표와 region_codes 만 답한다. 활성 코드는 바인드 범위로 거른다."""

    def __init__(self, history, active=()):
        self.history, self.active, self.calls = history, list(active), []

    def execute(self, stmt, params=None):
        sql, params = str(stmt), dict(params or {})
        self.calls.append(sql)
        if "region_code_history" in sql:
            rows = [
                SimpleNamespace(from_code=a, to_code=b, change_type="code_reissue")
                for a, b in self.history.items()
            ]
        elif "region_codes" in sql:
            ranges = [(params[f"a{i}"], params[f"b{i}"]) for i in range(len(params) // 2)]
            rows = [SimpleNamespace(bc=c) for c in self.active if any(a <= c <= b for a, b in ranges)]
        else:
            rows = []
        return SimpleNamespace(fetchall=lambda: rows)

    def count(self, table):
        return sum(table in sql for sql in self.calls)


def caught(db, level, code, ledger):
    """만든 조건을 그대로 풀어 원장 코드 가운데 잡히는 것을 고른다."""
    where, p = _tx_where_for_level(db, level, code)
    prefix_len = {"sido": 2, "sigungu": 5}.get(level)
    out = set()
    for pred in where.strip("()").replace("(", "").replace(")", "").split(" OR "):
        keys = re.findall(r":(\w+)", pred)
        if " BETWEEN " in pred:
            out |= {c for c in ledger if p[keys[0]] <= c <= p[keys[1]]}
        elif pred.startswith("beopjungri_code IN"):
            out |= {c for c in ledger if c in {p[k] for k in keys}}
        else:
            out |= {c for c in ledger if c[:prefix_len] in {p[k] for k in keys}}
    return out


def test_region_without_history_uses_own_prefix_only():
    db = FakeDb({}, ["9020010100"])
    assert _tx_where_for_level(db, "sigungu", "90200") == ("sigungu_code IN (:tx0)", {"tx0": "90200"})
    assert db.count("region_code_history") == 1
    assert db.count("region_codes") == 0  # 옛 앞자리가 없으면 활성 여부를 묻지 않는다


def test_whole_move_keeps_prefix_condition():
    """43770340 → 43770256 처럼 읍면이 통째로 옮긴 경우는 앞자리 조건 그대로다."""
    db = FakeDb({"4377034026": "4377025626", "4377034027": "4377025627"}, ["4377025626"])
    assert _ledger_codes_for_level(db, "eupmyeondong", "43770256") == (["43770256", "43770340"], [])


def test_sigungu_split_three_ways_has_no_overlap_and_no_gap():
    active = list(THREE_WAY.values())
    ledger = set(THREE_WAY) | set(active)
    got = [caught(FakeDb(THREE_WAY, active), "sigungu", c, ledger) for c in ("90110", "90120", "90130")]
    assert got[0] == {"9010010100", "9010010200", "9011010100", "9011010200"}
    assert set.union(*got) == ledger
    assert sum(map(len, got)) == len(ledger)


def test_split_condition_shape():
    where, params = _tx_where_for_level(FakeDb(THREE_WAY), "sigungu", "90110")
    assert where == "(sigungu_code IN (:tx0) OR beopjungri_code IN (:txo0, :txo1))"
    assert params == {"tx0": "90110", "txo0": "9010010100", "txo1": "9010010200"}


def test_partial_move_from_still_active_eup_takes_only_moved_ri():
    """옛 읍면 90200250 이 남아 있고 리 하나만 90200310 으로 옮겨 왔다."""
    db = FakeDb({"9020025005": "9020031005"}, ["9020025001", "9020031001", "9020031005"])
    where, params = _tx_where_for_level(db, "eupmyeondong", "90200310")
    assert where == "(beopjungri_code BETWEEN :txa0 AND :txb0 OR beopjungri_code IN (:txo0))"
    assert params == {"txa0": "9020031000", "txb0": "9020031099", "txo0": "9020025005"}


def test_whole_and_split_prefixes_together():
    history = {**THREE_WAY, "9030010100": "9011030100"}  # 90300 은 통째로 90110 으로 왔다
    assert _ledger_codes_for_level(FakeDb(history), "sigungu", "90110") == (
        ["90110", "90300"], ["9010010100", "9010010200"],
    )


def test_sido_split_is_combined_with_year_condition(monkeypatch):
    monkeypatch.setattr(
        upper_stats, "attach_population_year_end_for_upper_level", lambda db, **kw: kw["items"]
    )
    db = FakeDb({"9110010100": "9210010100", "9120010100": "9310010100"})
    _by_year_upper_pair(
        db, level="sido", code="92", period_start=date(2021, 12, 1), period_end=date(2026, 11, 30)
    )
    ledger_sql = next(sql for sql in db.calls if "FROM land_transactions" in sql)
    assert (
        "WHERE (sido_code IN (:tx0) OR beopjungri_code IN (:txo0)) AND contract_year BETWEEN"
        in ledger_sql
    )


@pytest.mark.parametrize("level,code", [("sigungu", "90110"), ("eupmyeondong", "90110101")])
def test_given_region_where_is_shared_without_reading_history_again(monkeypatch, level, code):
    """사전집계가 없을 때 폴백과 연도별 표가 같은 조건을 쓰고, 이력은 한 번만 읽는다."""
    monkeypatch.setattr(
        upper_stats, "attach_population_year_end_for_upper_level", lambda db, **kw: kw["items"]
    )
    db = FakeDb(THREE_WAY)
    kw = {
        "level": level, "code": code, "region_where": _tx_where_for_level(db, level, code),
        "period_start": date(2021, 12, 1), "period_end": date(2026, 11, 30),
    }
    _compute_upper_bundle_from_transactions(db, **kw)
    _by_year_upper_pair(db, **kw)
    assert db.count("region_code_history") == 1
    assert sum(kw["region_where"][0] in sql for sql in db.calls) == 2


# ---- 시 묶음(city): 든 시군구들의 조건을 합친다 ----------------------------------------


def bucket(monkeypatch, *sigungu):
    monkeypatch.setattr(upper_stats, "_sigungu_codes_for_city_bucket", lambda *a: list(sigungu))


def test_city_without_old_codes_keeps_the_same_condition(monkeypatch):
    bucket(monkeypatch, "90211", "90212")
    db = FakeDb({}, ["9021110100"])
    assert _tx_where_for_level(db, "city", "90210") == (
        "sigungu_code IN (:c0, :c1)", {"c0": "90211", "c1": "90212"},
    )


def test_city_collects_every_old_code_once(monkeypatch):
    """나뉜 옛 코드는 낱개로, 통째로 온 옛 코드는 앞자리로. 이력은 구가 몇이든 한 번 읽는다."""
    bucket(monkeypatch, "90110", "90120", "90130")
    history = {**THREE_WAY, "9030010100": "9011030100"}
    db = FakeDb(history, list(THREE_WAY.values()))
    prefixes, old = _ledger_codes_for_level(db, "city", "90110")
    assert (prefixes, old) == (["90110", "90120", "90130", "90300"], sorted(THREE_WAY))
    assert db.count("region_code_history") == 1


def test_city_leaves_out_old_codes_that_went_to_another_city(monkeypatch):
    """옛 90100 의 한 조각(9012…)이 묶음 밖으로 갔으면 그 거래는 잡지 않는다."""
    bucket(monkeypatch, "90110", "90130")
    assert _ledger_codes_for_level(FakeDb(THREE_WAY), "city", "x") == (
        ["90110", "90130"], ["9010010100", "9010010200", "9010025021"],
    )


def test_city_move_between_its_own_sigungu_is_not_listed_twice(monkeypatch):
    """묶음 안의 구끼리 주고받은 법정동은 이미 앞자리로 잡힌다."""
    bucket(monkeypatch, "90110", "90120")
    db = FakeDb({"9012010500": "9011010500"}, ["9012010100", "9011010500"])
    assert _ledger_codes_for_level(db, "city", "x") == (["90110", "90120"], [])


@pytest.mark.parametrize("level,code,used", [("city", "90100", "90100"), ("sigungu", "90100", "90110")])
def test_city_code_is_not_translated_as_an_old_sigungu_code(monkeypatch, level, code, used):
    """묶음 번호가 옛 시군구 코드와 같은 숫자여도 그대로 쓴다. 다른 레벨은 새 코드로 바꾼다."""
    month = date(2026, 11, 1)
    monkeypatch.setattr(upper_stats, "_ensure_upper_table", lambda db: None)
    monkeypatch.setattr(upper_stats, "resolve_to_canonical", lambda db, codes: ["90110"])
    monkeypatch.setattr(upper_stats, "_resolve_as_of", lambda db, **kw: month)
    monkeypatch.setattr(upper_stats, "_region_code_in_catalog", lambda *a: True)
    monkeypatch.setattr(upper_stats, "_region_name", lambda *a: "가짜시")
    monkeypatch.setattr(
        upper_stats, "attach_population_year_end_for_upper_level", lambda db, **kw: kw["items"]
    )
    bucket(monkeypatch, "90110", "90120", "90130")
    db = FakeDb(THREE_WAY)
    res = upper_stats.get_upper_stats(
        level=level, code=code, window_years=5, as_of_month=None,
        matrix_mode="category", row_axis=None, db=db,
    )
    assert res.region_code == used
    ledger = [sql for sql in db.calls if "FROM land_transactions" in sql]
    assert len(ledger) == 2  # 사전집계가 없어 폴백과 연도별 표가 한 번씩
    want = "(sigungu_code IN (:c0, :c1, :c2) OR" if level == "city" else "(sigungu_code IN (:tx0) OR"
    assert all(want in sql for sql in ledger)
    assert db.count("region_code_history") == 1
