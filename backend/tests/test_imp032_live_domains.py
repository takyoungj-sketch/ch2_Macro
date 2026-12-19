"""IMP-032 — AI2 비주거 도로 조회는 도로명 없는 행·지분 거래를 걸러야 한다."""

from __future__ import annotations

import inspect

from app.ai2 import live_domains


def test_road_counts_excludes_null_cluster_and_partial():
    sql = inspect.getsource(live_domains._fetch_road_counts)
    assert "AND cluster_key IS NOT NULL" in sql
    assert "AND is_partial_ownership IS NOT TRUE" in sql


def test_road_index_excludes_partial():
    sql = inspect.getsource(live_domains._fetch_road_index)
    assert "AND is_partial_ownership IS NOT TRUE" in sql
    assert "WHERE cluster_key = :ck" in sql


def test_public_function_names_unchanged():
    for name in (
        "fetch_shop_counts", "fetch_factory_counts", "fetch_shop_index",
        "fetch_shop_area_index", "fetch_factory_index", "fetch_factory_area_index",
    ):
        assert callable(getattr(live_domains, name))
