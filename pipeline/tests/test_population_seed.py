"""IMP-031 — 인구 CSV 옛 법정동코드 변환 (DB 없음)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))

from population_code_map import (  # noqa: E402
    load_fixture_map,
    map_code,
    remap_rows,
    sigungu_without_population,
)
from region_canonical import build_history_snapshot  # noqa: E402

ACTIVE = {
    "4311110100": "43111",  # 그대로
    "2812510100": "28125",  # 28110 에서
    "2815510100": "28155",  # 28110 에서 (나뉜 구)
    "2812510600": "28125",  # 금곡동 (옛 28140)
    "2829010700": "28290",  # 금곡동 (옛 28260)
    "1211010100": "12110",  # 고정표
}
SNAPSHOT = build_history_snapshot(
    [
        ("2811010100", "2812510100", "code_reissue"),
        ("2811014500", "2815510100", "code_reissue"),
        ("2814010600", "2812510600", "code_reissue"),
        ("2826011800", "2829010700", "code_reissue"),
    ]
)
FIXTURE = {"4611010100": "1211010100", "4699999999": "1299999999"}


def _map(code: str):
    return map_code(code, active=set(ACTIVE), snapshot=SNAPSHOT, fixture=FIXTURE)


def _row(code: str, pop: int) -> dict:
    return {"stats_year": 2026, "stats_month": 12, "admin_code": code, "total_population": pop}


def test_active_code_is_kept_even_if_history_has_it():
    snap = build_history_snapshot([("4311110100", "2812510100", "code_reissue")])
    assert map_code("4311110100", active=set(ACTIVE), snapshot=snap, fixture={}) == (
        "4311110100",
        "keep",
    )


def test_history_split_gu_maps_each_dong_separately():
    assert _map("2811010100") == ("2812510100", "history")
    assert _map("2811014500") == ("2815510100", "history")


def test_same_dong_name_in_two_gu_goes_to_different_places():
    assert _map("2814010600")[0][:5] == "28125"
    assert _map("2826011800")[0][:5] == "28290"


def test_fixture_and_unresolved():
    assert _map("4611010100") == ("1211010100", "fixture")
    # 고정표의 새 코드가 활성이 아니면 바꾸지 않는다
    assert _map("4699999999") == ("4699999999", "unresolved")
    assert _map("4374040000") == ("4374040000", "unresolved")


def test_mapping_twice_changes_nothing():
    once, _ = _map("2811010100")
    assert _map(once) == (once, "keep")


def test_remap_keeps_every_row_and_population():
    rows = [
        _row("4311110100", 10),
        _row("2811010100", 20),
        _row("2812510100", 5),  # 새 코드가 이미 있으면 더한다
        _row("4611010100", 30),
        _row("4374040000", 4),
    ]
    out, report = remap_rows(rows, active=set(ACTIVE), snapshot=SNAPSHOT, fixture=FIXTURE)
    by_code = {r["admin_code"]: r["total_population"] for r in out}
    assert by_code == {"4311110100": 10, "2812510100": 25, "1211010100": 30, "4374040000": 4}
    assert report.total_rows == 5
    assert report.mapped_rows == 2
    assert report.unresolved == [("4374040000", 4)]
    assert report.total_population == report.output_population == 69
    assert report.population_preserved
    assert rows[1]["admin_code"] == "2811010100"  # 입력은 그대로


def test_sigungu_without_population():
    rows = [_row("4311110100", 10), _row("2812510100", 1)]
    assert sigungu_without_population(rows, ACTIVE) == ["12110", "28155", "28290"]
    assert sigungu_without_population(rows, ACTIVE, prefix="28") == ["28155", "28290"]


def test_repo_fixture_is_consistent():
    fixture = load_fixture_map()
    assert len(fixture) > 2900
    assert all(old[:2] in ("29", "46") and new[:2] == "12" for old, new in fixture.items())
    assert all(old[5:] == new[5:] for old, new in fixture.items())
    assert len(set(fixture.values())) == len(fixture)


def test_fixture_conflict_stops(tmp_path):
    (tmp_path / "population_code_map_x.csv").write_text(
        "old_code,new_code\n4611010100,1211010100\n4611010100,1211010200\n", encoding="utf-8"
    )
    with pytest.raises(ValueError):
        load_fixture_map(tmp_path)


def test_seed_prefix_filters_on_new_code_and_dry_run_does_not_write(monkeypatch, tmp_path, caplog):
    import seed_population_csv as seed

    csv_path = tmp_path / "pop_20261231.csv"
    csv_path.write_text(
        "법정동코드,기준연월,계\n4611010100,2026-12-31,30\n4311110100,2026-12-31,10\n",
        encoding="utf-8",
    )

    class NoWriteEngine:
        def begin(self):
            raise AssertionError("dry-run 이 쓰기 트랜잭션을 열었다")

    monkeypatch.setattr(seed, "get_engine", NoWriteEngine)
    monkeypatch.setattr(seed, "load_region_state", lambda engine: (ACTIVE, SNAPSHOT))
    monkeypatch.setattr(seed, "load_fixture_map", lambda: FIXTURE)
    monkeypatch.setattr(
        sys, "argv", ["seed", "--file", str(csv_path), "--codes-prefix", "12", "--dry-run"]
    )
    with caplog.at_level("INFO"):
        seed.main()
    assert "접두 '12' 적용 후 1행, 인구 30명" in caplog.text
