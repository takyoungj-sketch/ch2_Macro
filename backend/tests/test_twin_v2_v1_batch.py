"""IMP-035: Twin V2 랩의 V1 점수는 제품 닮은 지역 카드와 같은 배치에서만 읽는다.

router 의 배치 고르기 SQL 을 그대로 돌리기 위해 메모리 SQLite 를 쓴다
(Postgres 전용 `::int`, `left()` 만 바꿔 실행).
"""
from __future__ import annotations

import json
import re
from datetime import date

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.regional_profile import twin_v2

PV = "v2.1-national"

# level -> (table, anchor 열, twin 열, 제품 scope, anchor, twin A, twin B)
LEVELS = {
    "eupmyeondong": (
        "twin_eupmyeondong_neighbor_mvp",
        "anchor_eupmyeondong_code",
        "twin_eupmyeondong_code",
        "region",
        "43113250",
        "43113310",
        "43111101",
    ),
    "sigungu": (
        "twin_region_neighbor_mvp",
        "anchor_sigungu_code",
        "twin_sigungu_code",
        "national",
        "43113",
        "43111",
        "43112",
    ),
    "beopjungri": (
        "twin_neighbor_v8",
        "anchor_region_code",
        "twin_region_code",
        "same_sigungu",
        "4311425021",
        "4311425022",
        "4311425023",
    ),
}


def _pg_to_sqlite(conn, cursor, statement, parameters, context, executemany):
    statement = statement.replace(
        "(detail_scores->>'window_years')::int",
        "CAST(detail_scores->>'window_years' AS INTEGER)",
    )
    statement = re.sub(r"left\((\w+), (\d+)\)", r"substr(\1, 1, \2)", statement)
    return statement, parameters


def _session() -> Session:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    event.listen(engine, "before_cursor_execute", _pg_to_sqlite, retval=True)
    db = Session(engine)
    for table, anchor_col, twin_col, *_ in LEVELS.values():
        db.execute(
            text(
                f"""CREATE TABLE {table} (
                    batch_key TEXT, computed_at TEXT, algorithm_version INTEGER,
                    region_level TEXT, {anchor_col} TEXT, {twin_col} TEXT,
                    similarity_score REAL, detail_scores TEXT)"""
            )
        )
    return db


def _add(
    db: Session,
    level: str,
    *,
    batch: str,
    computed_at: str,
    scores: dict[str, float],
    algo: int = 21,
    scope: str | None = None,
    twin_profile: str = "general",
    window_years: int = 3,
    profile_version: str = PV,
) -> None:
    table, anchor_col, twin_col, product_scope, anchor, *_ = LEVELS[level]
    detail = {
        "profile_version": profile_version,
        "window_years": window_years,
        "scope": scope or product_scope,
        "twin_profile": twin_profile,
    }
    for twin, score in scores.items():
        db.execute(
            text(
                f"""INSERT INTO {table}
                    (batch_key, computed_at, algorithm_version, region_level,
                     {anchor_col}, {twin_col}, similarity_score, detail_scores)
                    VALUES (:bk, :at, :algo, :level, :anchor, :twin, :score, :detail)"""
            ),
            {
                "bk": batch,
                "at": computed_at,
                "algo": algo,
                "level": level,
                "anchor": anchor,
                "twin": twin,
                "score": score,
                "detail": json.dumps(detail),
            },
        )


def _scores(db: Session, level: str, land_db: Session | None = None) -> dict[str, float]:
    *_, anchor, twin_a, twin_b = LEVELS[level]
    return twin_v2._v1_scores(
        db,
        land_db,
        region_level=level,
        anchor=anchor,
        twins=[twin_a, twin_b],
        profile_version=PV,
        window_years=3,
    )


@pytest.mark.parametrize("level", list(LEVELS))
@pytest.mark.parametrize("latest_first", [False, True])
def test_reads_only_the_latest_batch_in_any_row_order(level, latest_first):
    *_, twin_a, twin_b = LEVELS[level]
    old = dict(batch="old", computed_at="2026-07-01", scores={twin_a: 11.0, twin_b: 12.0})
    new = dict(batch="new", computed_at="2026-08-01", scores={twin_a: 91.0})
    db = _session()
    for kwargs in (new, old) if latest_first else (old, new):
        _add(db, level, **kwargs)
    # twin_b 는 최신 배치에 없으므로 옛 배치 값을 빌려오지 않고 비운다.
    assert _scores(db, level) == {twin_a: 91.0}


@pytest.mark.parametrize("level", list(LEVELS))
def test_ignores_other_algorithm_scope_profile_and_window(level):
    *_, twin_a, _twin_b = LEVELS[level]
    db = _session()
    _add(db, level, batch="product", computed_at="2026-07-01", scores={twin_a: 50.0})
    later = dict(computed_at="2026-09-01", scores={twin_a: 1.0})
    _add(db, level, batch="algo", algo=8, **later)
    _add(db, level, batch="scope", scope="adjacent", **later)
    _add(db, level, batch="commercial", twin_profile="built_commercial", **later)
    _add(db, level, batch="version", profile_version="v2.0-national", **later)
    _add(db, level, batch="window", window_years=5, **later)
    assert _scores(db, level) == {twin_a: 50.0}


@pytest.mark.parametrize("level", list(LEVELS))
def test_no_matching_batch_is_blank_without_old_algorithm_fallback(level):
    *_, twin_a, _twin_b = LEVELS[level]
    db = _session()
    _add(db, level, batch="old-algo", computed_at="2026-09-01", algo=8, scores={twin_a: 77.0})
    assert _scores(db, level) == {}


def test_beopjungri_reads_from_land_db():
    *_, twin_a, _twin_b = LEVELS["beopjungri"]
    db, land_db = _session(), _session()
    _add(db, "beopjungri", batch="coll", computed_at="2026-09-01", scores={twin_a: 1.0})
    _add(land_db, "beopjungri", batch="land", computed_at="2026-08-01", scores={twin_a: 66.0})
    assert _scores(db, "beopjungri", land_db) == {twin_a: 66.0}


def test_ranking_is_unchanged_when_no_batch_matches(monkeypatch):
    _, _, _, _, anchor, twin_a, twin_b = LEVELS["eupmyeondong"]
    features = {
        anchor: {"population": 20000, "apt_count": 200, "apt_median": 400},
        twin_a: {"population": 21000, "apt_count": 210, "apt_median": 410},
        twin_b: {"population": 30000, "apt_count": 90, "apt_median": 250},
    }
    monkeypatch.setattr(
        twin_v2,
        "_resolve_anchor_row",
        lambda db, **kw: (PV, date(2026, 6, 1), anchor, features[anchor]),
    )
    monkeypatch.setattr(
        twin_v2,
        "_load_profiles",
        lambda db, **kw: [{"region_code": c, "features": f} for c, f in features.items()],
    )

    def run(db):
        return twin_v2.rank_twins_v2(
            db, None, region_level="eupmyeondong", region_code=anchor
        )["neighbors"]

    empty = _session()
    matched = _session()
    _add(matched, "eupmyeondong", batch="b", computed_at="2026-08-01", scores={twin_a: 88.0})

    blank, filled = run(empty), run(matched)
    assert blank and [n["v1_similarity"] for n in blank] == [None] * len(blank)
    drop = lambda rows: [{k: v for k, v in r.items() if k != "v1_similarity"} for r in rows]
    assert drop(blank) == drop(filled)
    assert {n["region_code"]: n["v1_similarity"] for n in filled}[twin_a] == 88.0
