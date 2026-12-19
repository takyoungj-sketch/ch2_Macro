"""IMP-037: 지역 프로필 「시 전체」 스위치(``profile_city``). DB 없이 대역으로 돈다."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import admin_auth, feature_gates
from app.regional_profile import market_size_lab, router
from app.regional_profile.national_ranks import (
    fetch_national_ranks,
    merge_city_parents_into_sigungu_ranks,
    split_city_codes,
)


@pytest.fixture(autouse=True)
def _clean_switch(monkeypatch):
    from app import product_gate
    from app.config import settings

    async def _open(_request):
        return None

    monkeypatch.delenv("FEATURE_PROFILE_CITY", raising=False)
    monkeypatch.setattr(settings, "feature_profile_city", "")
    monkeypatch.setattr(admin_auth, "_token_ok", lambda _r: False)
    monkeypatch.setattr(admin_auth, "caller_role", lambda _r: None)
    monkeypatch.setattr(settings, "api_token", "")
    monkeypatch.setattr(product_gate, "product_gate_response", _open)
    market_size_lab._BUNDLE.clear()
    yield
    market_size_lab._BUNDLE.clear()
    from app.main import app

    app.dependency_overrides.clear()


class _Result:
    def __init__(self, rows=(), scalar=None):
        self._rows = list(rows)
        self._scalar = scalar

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def scalar(self):
        return self._scalar


def test_settings_field_override(tmp_path, monkeypatch):
    """``backend/.env`` 값(Settings)이 먹고, 환경변수가 앞선다."""
    from app.config import Settings, settings

    name = feature_gates.PROFILE_CITY
    env = tmp_path / ".env"
    env.write_text("FEATURE_PROFILE_CITY=public\n", encoding="utf-8")
    assert Settings(_env_file=env).feature_profile_city == "public"
    assert feature_gates.feature_mode(name) == "off"
    monkeypatch.setattr(settings, "feature_profile_city", "public")
    assert feature_gates.feature_mode(name) == "public"
    monkeypatch.setenv("FEATURE_PROFILE_CITY", "admin")
    assert feature_gates.feature_mode(name) == "admin"


# ── ① 전국 순위 ──────────────────────────────────────────────

# code, name, population, amount_3y, count_3y, rank_amount, rank_count, rank_per_capita
_SIGUNGU = [
    ("11680", "서울 강남구", 500000, 800.0, 10, 2, 2, 2),
    ("43113", "충북 청주시 흥덕구", 250000, 400.0, 8, 4, 4, 4),
    ("43730", "충북 옥천군", 50000, 50.0, 3, 5, 5, 5),
]
_CITY = [
    ("43110", "충북 청주시", 850000, 900.0, 20, 1, 1, 1),
    ("41590", "경기 화성시", 900000, 700.0, 30, 3, 3, 3),
]


class _RankDb:
    def __init__(self):
        self.levels: list[str] = []

    def execute(self, stmt, params=None):
        sql = str(stmt)
        if "information_schema" in sql:
            return _Result(scalar=None)
        if "regional_profile_national_mix" in sql:
            return _Result(
                [
                    {
                        "as_of_month": date(2026, 6, 1),
                        "universe_n": 3,
                        "n_per_capita": 3,
                        "share_count": {},
                        "share_amount": {},
                        "computed_at": "x",
                    }
                ]
            )
        self.levels.append(params["level"])
        return _Result(_CITY if params["level"] == "city" else _SIGUNGU)


def _ranks(region_level="sigungu"):
    db = _RankDb()
    out = fetch_national_ranks(
        db, profile_version="v", window_years=3, region_level=region_level, as_of_month=None
    )
    return db, out


@pytest.mark.parametrize("mode", [None, "off", "admin"])
@pytest.mark.parametrize("region_level", ["sigungu", "city"])
def test_ranks_without_city_rows(monkeypatch, mode, region_level):
    if mode:
        monkeypatch.setenv("FEATURE_PROFILE_CITY", mode)
    # 화성 41590 처럼 소속 구가 시군구 표에 있는 시 줄이 마트에 남아 있어도 읽지 않는다.
    monkeypatch.setitem(
        globals(), "_SIGUNGU", _SIGUNGU + [("41591", "경기 화성시 동탄구", 400000, 300.0, 5, 6, 6, 6)]
    )
    db, out = _ranks(region_level)
    codes = [r[0] for r in out["rows"]]
    assert db.levels == ["sigungu"]
    assert "43110" not in codes and "41590" not in codes
    assert out["universe_n"] == len(codes) == 4
    assert out["n_per_capita"] == 4
    assert out["region_level"] == "sigungu"
    # 인구 대비는 강남(800/50만)과 흥덕(400/25만)이 같아 공동 1위다.
    assert [tuple(r[5:8]) for r in out["rows"]] == [(1, 1, 1), (2, 2, 1), (4, 4, 3), (3, 3, 4)]


def test_ranks_public_is_unchanged(monkeypatch):
    monkeypatch.setenv("FEATURE_PROFILE_CITY", "public")
    sigungu = _SIGUNGU + [("41591", "경기 화성시 동탄구", 400000, 300.0, 5, 6, 6, 6)]
    monkeypatch.setitem(globals(), "_SIGUNGU", sigungu)
    db, out = _ranks()
    rows, n, n_pc = merge_city_parents_into_sigungu_ranks(
        [list(r) for r in sigungu], [list(r) for r in _CITY]
    )
    assert db.levels == ["sigungu", "city"]
    assert (out["rows"], out["universe_n"], out["n_per_capita"]) == (rows, n, n_pc)
    assert {"43110", "41590"} <= {r[0] for r in out["rows"]}


# ── 구로 나뉜 시의 시 코드 줄 (sigungu level) ─────────────────

_MIXED = [
    ("41110", "경기 수원시"),
    ("41117", "경기 수원시 영통구"),
    ("41590", "경기 화성시"),
    ("41591", "경기 화성시 만세구"),
    ("43130", "충북 충주시"),
    ("36110", "세종 세종시"),
    ("43740", "충북 영동군"),
    ("43745", "충북 증평군"),
]


def test_split_city_codes():
    assert split_city_codes(_MIXED) == {"41110", "41590"}
    # 구가 목록에 없으면 시 줄은 그대로다.
    assert split_city_codes([("41110", "경기 수원시"), ("43130", "충북 충주시")]) == set()


@pytest.mark.parametrize("mode,dropped", [("off", True), ("admin", True), ("public", False)])
def test_sigungu_city_code_rows(monkeypatch, mode, dropped):
    monkeypatch.setenv("FEATURE_PROFILE_CITY", mode)
    rows = [(c, n, 1000, 100.0 - i, 10, 1, 1, 1) for i, (c, n) in enumerate(_MIXED)]
    monkeypatch.setitem(globals(), "_SIGUNGU", rows)
    monkeypatch.setitem(globals(), "_CITY", [])
    _db, out = _ranks()
    codes = {r[0] for r in out["rows"]}
    expected = {c for c, _ in _MIXED} - ({"41110", "41590"} if dropped else set())
    assert codes == expected
    assert out["universe_n"] == len(expected)


# ── ② 프로필 API ─────────────────────────────────────────────

class _ProfileDb:
    def __init__(self):
        self.queries = 0

    def execute(self, stmt, params=None):
        self.queries += 1
        if "to_regclass" in str(stmt):
            return _Result([{"ok": True}])
        return _Result(
            [
                {
                    "profile_version": "v2.1-national",
                    "region_level": params["level"],
                    "region_code": params["code"],
                    "as_of_month": date(2026, 6, 1),
                    "window_years": 3,
                    "features": {},
                }
            ]
        )


def _get_profile(monkeypatch, level, code):
    from app.collective.db import get_collective_db
    from app.db import get_db
    from app.main import app

    monkeypatch.setattr(router, "resolve_to_canonical", lambda _db, codes: codes)
    db = _ProfileDb()
    app.dependency_overrides[get_collective_db] = lambda: db
    app.dependency_overrides[get_db] = lambda: object()
    r = TestClient(app).get("/api/regional-profile", params={"region_level": level, "region_code": code})
    return db, r


@pytest.mark.parametrize(
    "mode,role,status",
    [
        (None, "admin", 404),
        ("off", "admin", 404),
        ("admin", None, 404),
        ("admin", "member", 404),
        ("admin", "admin", 200),
        ("public", None, 200),
    ],
)
def test_city_profile_gate(monkeypatch, mode, role, status):
    if mode:
        monkeypatch.setenv("FEATURE_PROFILE_CITY", mode)
    monkeypatch.setattr(admin_auth, "caller_role", lambda _r: role)
    db, r = _get_profile(monkeypatch, "city", "41110")
    assert r.status_code == status
    if status == 404:
        assert r.json()["detail"] == router.CITY_CLOSED_DETAIL
        assert db.queries == 0


@pytest.mark.parametrize("level,code", [("sigungu", "41117"), ("sido", "41")])
def test_other_levels_ignore_switch(monkeypatch, level, code):
    monkeypatch.setenv("FEATURE_PROFILE_CITY", "off")
    _db, r = _get_profile(monkeypatch, level, code)
    assert r.status_code == 200


# ── ④ 랩 유형 거래규모 ───────────────────────────────────────

def _lab_row(code):
    return {
        "region_code": code,
        "name_short": code,
        "totals": {"토지": {"amount": 10, "count": 1}},
        "pop_raw": "1000",
        "prices": {},
    }


class _LabDb:
    def execute(self, stmt, params=None):
        sql = str(stmt)
        if "GROUP BY as_of_month" in sql:
            return _Result(scalar=date(2026, 6, 1))
        if "r.region_level = 'city'" in sql:
            return _Result([_lab_row(c) for c in params["codes"]])
        return _Result([_lab_row("43113"), _lab_row("11680")])


def _lab(**kwargs):
    return market_size_lab.compute_market_size(
        _LabDb(), profile_version="v", window_years=3, region_level="sigungu", **kwargs
    )


def test_lab_city_rows_and_cache_key():
    off = _lab(include_city=False)
    on = _lab(include_city=True)
    again = _lab(include_city=False)
    assert (off["added_city"], off["n"]) == (0, 2)
    assert (on["added_city"], on["n"]) == (1, 3)
    assert (again["added_city"], again["n"]) == (0, 2)


@pytest.mark.parametrize(
    "mode,role,expected", [("off", "admin", False), ("admin", "admin", True), ("admin", None, False)]
)
def test_lab_route_passes_switch(monkeypatch, mode, role, expected):
    from app.collective.db import get_collective_db
    from app.main import app

    monkeypatch.setenv("FEATURE_PROFILE_CITY", mode)
    monkeypatch.setattr(admin_auth, "caller_role", lambda _r: role)
    seen = []
    monkeypatch.setattr(
        market_size_lab, "compute_market_size", lambda _db, **kw: seen.append(kw["include_city"]) or {}
    )
    monkeypatch.setattr(router, "_table_exists", lambda _db, _name: True)
    app.dependency_overrides[get_collective_db] = lambda: object()
    r = TestClient(app).get("/api/regional-profile/lab/market-size", params={"region_level": "sigungu"})
    assert r.status_code == 200
    assert seen == [expected]
