"""IMP-023 — 건물 키 목록 조건(`building_key = ANY(CAST(:keys AS char(64)[]))`)이 결과를 바꾸지 않는다.

DB가 없으면 건너뛴다. 비교 기준은 고치기 전 모양(`ANY(:keys)` 글자 배열)의 같은 SQL.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.collective import building_stats_query as bsq
from app.collective import danji_attributes as da
from app.collective import type_siblings as ts
from app.collective.schemas import BuildingStatsRow


@pytest.fixture(scope="module")
def conn():
    from app.collective.db import get_collective_engine

    eng = get_collective_engine()
    if eng is None:
        pytest.skip("COLLECTIVE_DATABASE_URL not configured")
    with eng.connect() as c:
        yield c


@pytest.fixture(scope="module")
def keys(conn):
    rows = conn.execute(
        text(
            "SELECT building_key FROM collective_building_annual_stats "
            "WHERE asset_type = 'apartment' GROUP BY building_key ORDER BY building_key LIMIT 25"
        )
    ).all()
    if not rows:
        pytest.skip("annual stats empty")
    return [r[0] for r in rows]


def _old_annual(conn, ks):
    rows = conn.execute(
        text("SELECT building_key, contract_year, count FROM collective_building_annual_stats WHERE building_key = ANY(:keys)"),
        {"keys": ks},
    ).mappings().all()
    out: dict[str, list[int]] = {}
    for r in rows:
        out.setdefault(r["building_key"], [])
        out[r["building_key"]].extend([int(r["contract_year"])] * max(int(r["count"] or 0), 1))
    return {k: sorted(v) for k, v in out.items()}


def test_annual_years_empty(conn):
    assert bsq._fetch_annual_years(conn, []) == {}


def test_annual_years_same_as_old_shape(conn, keys):
    new = {k: sorted(v) for k, v in bsq._fetch_annual_years(conn, keys).items()}
    assert new == _old_annual(conn, keys) and new


def test_annual_years_duplicate_keys_same(conn, keys):
    a = {k: sorted(v) for k, v in bsq._fetch_annual_years(conn, keys[:5]).items()}
    b = {k: sorted(v) for k, v in bsq._fetch_annual_years(conn, keys[:5] + keys[:5]).items()}
    assert a == b


def test_annual_years_padded_key_matches_old(conn, keys):
    # 앞 공백 키는 전에도 지금도 맞는 행이 없다.
    bad = [" " + keys[0].strip()]
    assert bsq._fetch_annual_years(conn, bad) == {k: v for k, v in _old_annual(conn, bad).items()} == {}


def test_presale_road_lot_empty_and_blank(conn):
    assert bsq._presale_road_lot(conn, []) == {}
    assert bsq._presale_road_lot(conn, ["", "   "]) == {}


def test_presale_road_lot_duplicates(conn):
    ks = [
        r[0]
        for r in conn.execute(
            text("SELECT DISTINCT building_key FROM collective_transactions WHERE asset_type='presale' AND is_valid ORDER BY 1 LIMIT 5")
        ).all()
    ]
    if not ks:
        pytest.skip("no presale")
    assert bsq._presale_road_lot(conn, ks) == bsq._presale_road_lot(conn, ks + ks)


def test_mart_lot_stats_same_as_old(conn, keys):
    as_of, _ = bsq.latest_mart_snapshot(conn)
    new = ts._fetch_mart_lot_stats(conn, keys, as_of, 5)
    old = conn.execute(
        text(
            """
            WITH lots AS (SELECT DISTINCT btrim(beopjungri_code::text) AS bj, btrim(lot_number) AS lot
              FROM collective_building_stats WHERE as_of_month = :as_of AND window_years = :wy AND building_key = ANY(:keys)
               AND asset_type IN ('apartment','officetel') AND beopjungri_code IS NOT NULL AND lot_number IS NOT NULL AND btrim(lot_number) <> '')
            SELECT m.building_key, m.asset_type, m.display_name, m.count, m.median, m.mean,
                   btrim(m.beopjungri_code::text) AS bj, btrim(m.lot_number) AS lot
            FROM collective_building_stats m JOIN lots ON btrim(m.beopjungri_code::text) = lots.bj AND btrim(m.lot_number) = lots.lot
            WHERE m.as_of_month = :as_of AND m.window_years = :wy AND m.asset_type IN ('apartment','officetel')
            """
        ),
        {"as_of": as_of, "wy": 5, "keys": keys},
    ).mappings().all()
    key = lambda r: (r["building_key"], r["asset_type"])
    assert sorted(map(dict, old), key=key) == sorted(new, key=key)
    assert ts._fetch_mart_lot_stats(conn, [], as_of, 5) == []
    assert sorted(ts._fetch_mart_lot_stats(conn, keys + keys, as_of, 5), key=key) == sorted(new, key=key)


def test_live_lot_stats_empty(conn):
    assert ts._fetch_live_lot_stats(conn, []) == []


def _rows(keys, dup=False):
    base = [BuildingStatsRow(building_key=k, display_name=k[:6], asset_type="apartment", count=1) for k in keys]
    return base + (list(base) if dup else [])


def test_attach_fields_empty_and_dups(conn, keys):
    da.attach_danji_list_fields(conn, [])
    one = _rows(keys[:8])
    two = _rows(keys[:8], dup=True)
    da.attach_danji_list_fields(conn, one)
    da.attach_danji_list_fields(conn, two)
    assert [i.model_dump() for i in two[:8]] == [i.model_dump() for i in one]
    assert [i.model_dump() for i in two[8:]] == [i.model_dump() for i in one]


def test_attach_fields_blank_key_noop(conn):
    items = [BuildingStatsRow(building_key="", display_name="x", asset_type="apartment", count=1)]
    before = items[0].model_dump()
    da.attach_danji_list_fields(conn, items)
    assert items[0].model_dump() == before
