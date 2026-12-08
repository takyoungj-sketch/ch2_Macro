"""COL2-004: resolve-codes 결과 캐시. DB 없이 조회 함수만 바꿔 확인한다."""

from __future__ import annotations

import pytest

from app.collective import resolve_codes as rc


@pytest.fixture
def calls(monkeypatch):
    seen: list[dict] = []
    codes_for_leaf = {"복대동": ["43113114"], "가경동": ["43113115"], "없는동": []}

    def fake(conn, **kwargs):
        seen.append(kwargs)
        codes = [c for leaf in sorted(kwargs["leaf_list"] or []) for c in codes_for_leaf.get(leaf, ["1"])]
        return {
            "level": "eupmyeondong" if codes else None,
            "selected_codes": codes,
            "context_sido_code": None,
            "context_sigungu_code": None,
            "labels": {},
            "has_selection": bool(codes),
        }

    monkeypatch.setattr(rc, "_query_collective_map_codes", fake)
    rc.clear_resolve_codes_cache()
    yield seen
    rc.clear_resolve_codes_cache()


def resolve(leaf, **over):
    args = {"asset_type": "apartment", "addr1": "충청북도", "addr2": "청주시", "gu_list": ["흥덕구"]}
    args.update(over)
    return rc.resolve_collective_map_codes(None, leaf_list=leaf, **args)


def test_same_key_queries_once_and_order_does_not_matter(calls):
    first = resolve(["복대동", "가경동"])
    assert resolve(["가경동", "복대동", "복대동"]) == first
    assert len(calls) == 1


def test_caller_mutation_does_not_change_cached_value(calls):
    resolve(["복대동"])["selected_codes"].append("x")
    assert resolve(["복대동"])["selected_codes"] == ["43113114"]


@pytest.mark.parametrize(
    "over",
    [
        {"asset_type": "all"},
        {"asset_type": None},
        {"addr1": "경기도"},
        {"addr2": "충주시"},
        {"gu_list": ["상당구"]},
        {"table": "collective_commercial_transactions"},
    ],
)
def test_different_arguments_are_separate(calls, over):
    resolve(["복대동"])
    resolve(["복대동"], **over)
    assert len(calls) == 2


def test_expired_entry_is_queried_again(calls, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(rc.time, "monotonic", lambda: now[0])
    resolve(["복대동"])
    now[0] += rc.CACHE_TTL_SECONDS - 1
    resolve(["복대동"])
    assert len(calls) == 1
    now[0] += 2
    resolve(["복대동"])
    assert len(calls) == 2


def test_empty_result_is_not_stored(calls):
    resolve(["없는동"])
    resolve(["없는동"])
    assert len(calls) == 2


def test_error_is_not_stored(calls, monkeypatch):
    def boom(conn, **kwargs):
        raise RuntimeError("db down")

    with monkeypatch.context() as m:
        m.setattr(rc, "_query_collective_map_codes", boom)
        with pytest.raises(RuntimeError):
            resolve(["복대동"])
    assert resolve(["복대동"])["selected_codes"] == ["43113114"]
    assert len(calls) == 1


def test_oldest_entry_is_evicted_over_limit(calls, monkeypatch):
    monkeypatch.setattr(rc, "CACHE_MAX_ENTRIES", 2)
    for leaf in ("a", "b", "c"):
        resolve([leaf])
    resolve(["c"])
    resolve(["b"])
    assert len(calls) == 3
    resolve(["a"])
    assert len(calls) == 4
