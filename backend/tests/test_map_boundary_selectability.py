import json
from pathlib import Path
import sys

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from starlette.requests import Request


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.map import router as map_router
from app.map.selectability import annotate_beopjungri_features


def _read_only_engine():
    return create_engine("postgresql+psycopg2:///land_stats?service=ch2_ro")


def _db_or_skip():
    engine = _read_only_engine()
    try:
        connection = engine.connect()
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"local ch2_ro database unavailable: {exc}")
    return engine, connection


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/map/boundaries", "query_string": b""})


def test_beopjungri_features_are_annotated_with_one_db_query():
    engine, connection = _db_or_skip()
    calls = []

    def count_query(*_args):
        calls.append(True)

    event.listen(engine, "before_cursor_execute", count_query)
    try:
        with Session(bind=connection) as db:
            fc = {
                "type": "FeatureCollection",
                "features": [
                    {"type": "Feature", "properties": {"ch2_code": "4311331000"}, "geometry": None},
                    {"type": "Feature", "properties": {"ch2_code": "4311312200"}, "geometry": None},
                    {"type": "Feature", "properties": {"ch2_code": "4311331034"}, "geometry": None},
                ],
            }
            annotated = annotate_beopjungri_features(db, fc)
    finally:
        event.remove(engine, "before_cursor_execute", count_query)
        connection.close()
        engine.dispose()

    props = {feature["properties"]["ch2_code"]: feature["properties"] for feature in annotated["features"]}
    assert props["4311331000"]["ch2_selectable"] is False
    assert props["4311331000"]["ch2_kind"] == "eupmyeon"
    assert props["4311312200"]["ch2_selectable"] is True
    assert props["4311312200"]["ch2_kind"] == "dong"
    assert props["4311331034"]["ch2_selectable"] is True
    assert props["4311331034"]["ch2_kind"] == "ri"
    assert len(calls) == 1


@pytest.mark.parametrize("level", ["eupmyeondong", "sigungu"])
def test_non_beopjungri_boundary_response_is_unchanged(monkeypatch, level):
    engine, connection = _db_or_skip()
    fixed = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"code": "x"}, "geometry": None}]}
    monkeypatch.setattr(map_router.settings, "vworld_api_key", "test-key")
    monkeypatch.setattr(map_router, "fetch_viewport_collection", lambda **_kwargs: json.loads(json.dumps(fixed)))
    try:
        with Session(bind=connection) as db:
            response = map_router.map_boundaries(
                request=_request(),
                db=db,
                level=level,
                selected=[],
                context_sido_code=None,
                context_sigungu_code=None,
                bbox="127,36,128,37",
            )
    finally:
        connection.close()
        engine.dispose()
    assert response["feature_collection"] == fixed
