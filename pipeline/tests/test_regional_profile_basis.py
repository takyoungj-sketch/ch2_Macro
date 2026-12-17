"""IMP-031 — 3년 창 기준월 분리, 인구 월 조건, 저장 전 멈춤 (DB 없음)."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))

import build_regional_profile as brp  # noqa: E402
import rebuild_regional_profile_national as national  # noqa: E402


# --- 인구 월 ----------------------------------------------------------------


@pytest.fixture
def pop_conn():
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE population_stats (stats_year int, stats_month int, admin_code text, total_population int)"))
        conn.execute(text("CREATE TABLE region_codes (beopjungri_code text, sigungu_code text, sido_code text)"))
        conn.execute(text("INSERT INTO region_codes VALUES ('4311110100','43111','43')"))
        conn.execute(text("INSERT INTO population_stats VALUES (2026,3,'4311110100',100),(2026,12,'4311110100',120)"))
        yield conn


@pytest.mark.parametrize(
    "level,code",
    [("beopjungri", "4311110100"), ("eupmyeondong", "43111101"), ("sigungu", "43111"), ("sido", "43")],
)
def test_population_reads_only_requested_month(pop_conn, level, code):
    kw = {"region_level": level, "region_code": code, "stats_year": 2026}
    assert brp._population_for_region(pop_conn, **kw) == {"population": 120.0}
    assert brp._population_for_region(pop_conn, stats_month=3, **kw) == {"population": 100.0}


def test_population_city_sql_has_month():
    seen = {}

    class Conn:
        def execute(self, stmt, params):
            seen["sql"], seen["params"] = str(stmt), params

            class R:
                def mappings(self):
                    return self

                def first(self):
                    return None

            return R()

    brp._population_for_region(Conn(), region_level="city", region_code="43110", stats_year=2026)
    assert "stats_month = :pm" in seen["sql"]
    assert seen["params"]["pm"] == 12


# --- 기준월 -----------------------------------------------------------------


def test_resolve_months():
    assert brp.resolve_months("2027-01-01", None) == (date(2027, 1, 1), date(2027, 1, 1))
    assert brp.resolve_months("2027-01-01", "2026-12-01") == (date(2027, 1, 1), date(2026, 12, 1))
    with pytest.raises(SystemExit):
        brp.resolve_months("2026-12-01", "2027-01-01")


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        class R:
            def scalar(self):
                return True

        return R()


class _Engine:
    def connect(self):
        return _Conn()


@pytest.fixture
def builder(monkeypatch):
    calls: dict = {"upsert": 0, "as_of": {}, "years": [], "pop": []}
    for name in ("get_collective_engine", "get_land_engine_for_region_copy", "get_built_engine"):
        monkeypatch.setattr(brp, name, _Engine)

    def fetch(label, result):
        def inner(conn, *, as_of, **kw):
            calls["as_of"][label] = as_of
            return result

        return inner

    market_row = {"market_domain": "apartment_market", "region_level": "sido", "region_code": "43", "count": 1}
    monkeypatch.setattr(brp, "_fetch_market_rows", fetch("market", [market_row]))
    monkeypatch.setattr(brp, "_fetch_upper_stats_cells", fetch("upper", {}))
    monkeypatch.setattr(brp, "_fetch_basic_group_cells", fetch("basic", {}))
    monkeypatch.setattr(brp, "load_domain_config", lambda: (None, None))

    def land_yearly(conn, *, years, sido_code):
        calls["years"] = years
        return {}

    monkeypatch.setattr(brp, "_fetch_land_yearly", land_yearly)
    monkeypatch.setattr(brp, "_fetch_region_annual_yearly", lambda conn, **kw: {})
    monkeypatch.setattr(brp, "_fetch_beop_yearly_from_ledgers", lambda *a, **kw: {})

    def population(conn, **kw):
        calls["pop"].append((kw["stats_year"], kw["stats_month"]))
        return {}

    monkeypatch.setattr(brp, "_population_for_region", population)

    def upsert(*a, **kw):
        calls["upsert"] += 1
        calls["saved_as_of"] = kw["as_of"]
        return 1

    monkeypatch.setattr(brp, "upsert_profiles", upsert)
    monkeypatch.setattr(brp, "collect_problems", lambda **kw: [])
    monkeypatch.setattr(brp, "fetch_active_sidos", lambda conn, sido: {"41", "43"})
    monkeypatch.setattr(brp, "fetch_stored_profile_sidos", lambda conn, **kw: set())

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["build_regional_profile.py", *argv])
        brp.main()
        return calls

    run.calls = calls
    return run


SPLIT = ("--as-of", "2027-01-01", "--market-as-of", "2026-12-01", "--skip-rank")


def test_market_as_of_only_reaches_window_tables(builder):
    calls = builder(*SPLIT)
    assert set(calls["as_of"].values()) == {date(2026, 12, 1)}
    assert set(calls["as_of"]) == {"market", "upper", "basic"}
    assert calls["years"] == [2024, 2025, 2026]
    assert set(calls["pop"]) == {(2026, 12)}
    assert calls["saved_as_of"] == date(2027, 1, 1)


def test_problems_stop_before_save(builder, monkeypatch):
    monkeypatch.setattr(brp, "collect_problems", lambda **kw: ["인구 없음"])
    with pytest.raises(SystemExit) as exc:
        builder(*SPLIT)
    assert exc.value.code not in (0, None)
    assert builder.calls["upsert"] == 0
    builder(*SPLIT, "--allow-missing")
    assert builder.calls["upsert"] == 1


@pytest.mark.parametrize("name", ["_fetch_upper_stats_cells", "_fetch_land_yearly", "_population_for_region"])
def test_step_errors_are_not_swallowed(builder, monkeypatch, name):
    def boom(*a, **kw):
        raise RuntimeError("조회 실패")

    monkeypatch.setattr(brp, name, boom)
    with pytest.raises(RuntimeError):
        builder(*SPLIT)
    assert builder.calls["upsert"] == 0


def test_partial_sido_save_is_blocked_but_dry_run_is_not(builder, monkeypatch):
    with pytest.raises(SystemExit):
        builder(*SPLIT, "--sido-code", "41")
    assert builder.calls["upsert"] == 0
    builder(*SPLIT, "--sido-code", "41", "--dry-run")
    monkeypatch.setattr(brp, "fetch_stored_profile_sidos", lambda conn, **kw: {"41", "43"})
    builder(*SPLIT, "--sido-code", "41")
    assert builder.calls["upsert"] == 1


def test_rank_failure_exits_nonzero(builder, monkeypatch):
    import build_regional_profile_rank as rank

    def boom(*a, **kw):
        raise RuntimeError("순위 실패")

    monkeypatch.setattr(rank, "refresh_regional_profile_rank", boom)
    with pytest.raises(SystemExit) as exc:
        builder("--as-of", "2027-01-01")
    assert "이미 저장된 뒤" in str(exc.value.code)
    assert builder.calls["upsert"] == 1


# --- 전국 실행 명령 ---------------------------------------------------------


def _national(monkeypatch, *argv):
    cmds: list[list[str]] = []
    monkeypatch.setattr(national, "_run", lambda cmd, *, dry_run: cmds.append(cmd[1:]))
    monkeypatch.setattr(sys, "argv", ["rebuild.py", *argv])
    national.main()
    return cmds


MARKET_SCRIPTS = (
    "build_land_market_stats.py",
    "build_collective_market_stats.py",
    "build_built_market_stats.py",
    "build_collective_commercial_market_stats.py",
)


@pytest.mark.parametrize("as_of", [[], ["--as-of", "2027-01-01"]])
def test_national_commands_unchanged_without_option(monkeypatch, as_of):
    cmds = _national(monkeypatch, *as_of)
    assert cmds[:4] == [[s, "--windows", "3,5", *as_of] for s in MARKET_SCRIPTS]
    assert cmds[4] == ["build_regional_profile.py", "--profile-version", "v2.1-national", "--window-years", "3", *as_of]
    assert cmds[5] == [
        "build_twin_profile.py", "--profile-version", "v2.1-national", "--window-years", "3",
        "--region-level", "eupmyeondong", "--top-k", "20", *as_of,
    ]
    assert len(cmds) == 8


def test_national_splits_months(monkeypatch):
    cmds = _national(monkeypatch, "--as-of", "2027-01-01", "--market-as-of", "2026-12-01")
    assert cmds[:4] == [[s, "--windows", "3,5", "--as-of", "2026-12-01"] for s in MARKET_SCRIPTS]
    assert cmds[4][-4:] == ["--as-of", "2027-01-01", "--market-as-of", "2026-12-01"]
    for twin in cmds[5:]:
        assert twin[-2:] == ["--as-of", "2027-01-01"]
        assert "--market-as-of" not in twin


def test_national_rejects_later_market_month_before_running(monkeypatch):
    with pytest.raises(SystemExit):
        _national(monkeypatch, "--as-of", "2026-12-01", "--market-as-of", "2027-01-01")


# --- 동률 순서 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "fetch,extra,order",
    [
        (brp._fetch_upper_stats_cells, {"col_axis": "group"}, "region_level, region_code, zone_type, land_category"),
        (brp._fetch_basic_group_cells, {}, "beopjungri_code, zone_type, land_category"),
    ],
)
def test_land_cell_queries_have_fixed_order(fetch, extra, order):
    seen = []

    class Conn:
        def execute(self, stmt, params=None):
            seen.append(str(stmt))

            class R:
                def scalar(self):
                    return True

                def mappings(self):
                    return self

                def all(self):
                    return []

            return R()

    fetch(Conn(), as_of=date(2026, 12, 1), window_years=3, sido_code=None, **extra)
    assert f"ORDER BY {order}" in seen[-1]
