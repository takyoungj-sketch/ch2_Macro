"""IMP-014 2b — 토지 `mix=1` 혼합 경계와 구축 범위 판정. VWorld·DB 는 고정 자료."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.db import get_db
from app.map import router as map_router
from app.map import vworld_client
from app.map.selectability import BeopjungriCodeInfo

RI = "4311331034"
DONG = "4311312200"
MYEON = "4311331000"
SMALL_DONG_BOX = (127.40, 36.64, 127.41, 36.65)


def _feat(prop: str, code: str, box: tuple[float, float, float, float]) -> dict:
    w, s, e, n = box
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]},
        "properties": {prop: code},
    }


LAYERS = {
    "LT_C_ADRI_INFO": [
        _feat("li_cd", RI, (127.41, 36.64, 127.42, 36.65)),
        # 선택(작은 동)과 떨어진 큰 리
        _feat("li_cd", "4311331040", (126.0, 35.0, 126.5, 35.5)),
    ],
    "LT_C_ADEMD_INFO": [
        _feat("emd_cd", DONG[:8], SMALL_DONG_BOX),
        _feat("emd_cd", MYEON[:8], (127.41, 36.63, 127.50, 36.70)),
        # 떨어진 큰 동
        _feat("emd_cd", "43113999", (126.0, 35.0, 126.5, 35.5)),
    ],
}


def _code_info(_db, codes):
    wanted = {str(c).strip() for c in codes}
    active = wanted - {MYEON, "4311399900", "4311331099"}
    return BeopjungriCodeInfo(frozenset(active), frozenset({MYEON[:8]}))


@pytest.fixture
def vworld(monkeypatch):
    calls: list[tuple[str, str | None, str | None]] = []
    empty: set[str] = set()

    def fake(*, api_key, domain, data, attr_filter=None, geom_filter=None, size=1000, page=None):
        calls.append((data, attr_filter, geom_filter))
        if data in empty:
            raise ValueError("VWorld NOT_FOUND: empty")
        features = LAYERS[data]
        if attr_filter and ":=:" in attr_filter:
            field, code = attr_filter.split(":=:")
            features = [f for f in features if f["properties"].get(field) == code]
        return {"type": "FeatureCollection", "features": json.loads(json.dumps(features))}

    monkeypatch.setattr(vworld_client, "fetch_named_layer_features", fake)
    monkeypatch.setattr(map_router.settings, "vworld_api_key", "test-key")
    monkeypatch.setattr("app.map.selectability.load_beopjungri_code_info", _code_info)
    fake.calls = calls
    fake.empty = empty
    return fake


def _client(edges: list[tuple[str, str]] | None = None, *, level: str = "beopjungri", table: bool = True):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    if table:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE region_neighbors (level TEXT, code TEXT, neighbor_code TEXT)"))
            for a, b in edges or []:
                for left, right in ((a, b), (b, a)):
                    connection.execute(
                        text("INSERT INTO region_neighbors VALUES (:l, :c, :n)"),
                        {"l": level, "c": left, "n": right},
                    )
    app = FastAPI()
    app.include_router(map_router.router)

    def db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = db
    return TestClient(app), engine


def _boundaries(client, selected, *, bbox=None, mix=None, level="beopjungri"):
    params: list[tuple[str, str]] = [("level", level), *[("selected", c) for c in selected]]
    if bbox:
        params.append(("bbox", bbox))
    if mix is not None:
        params.append(("mix", mix))
    response = client.get("/map/boundaries", params=params)
    assert response.status_code == 200, response.text
    return response


def _kinds(response) -> dict[str, str]:
    return {
        f["properties"]["ch2_code"]: f["properties"].get("ch2_kind")
        for f in response.json()["feature_collection"]["features"]
    }


@pytest.mark.parametrize("selected", [[RI], [DONG]])
@pytest.mark.parametrize("bbox", [None, "127.39,36.63,127.43,36.66"])
def test_mix_boundaries_hold_ri_and_dong_without_eupmyeon(vworld, selected, bbox):
    client, _ = _client()
    response = _boundaries(client, selected, bbox=bbox, mix="1")
    kinds = _kinds(response)
    assert response.json()["mode"] == ("viewport" if bbox else "context")
    assert kinds[RI] == "ri"
    assert kinds[DONG] == "dong"
    assert MYEON not in kinds
    assert "eupmyeon" not in kinds.values()
    assert {c[0] for c in vworld.calls} == {"LT_C_ADRI_INFO", "LT_C_ADEMD_INFO"}
    # viewport 2회, context 는 속성 2 + 링 2
    assert len(vworld.calls) == (2 if bbox else 4)


def test_mix_context_keeps_far_large_ri_and_prunes_far_large_dong(vworld):
    client, _ = _client()
    kinds = _kinds(_boundaries(client, [DONG], mix="1"))
    assert "4311331040" in kinds
    assert "4311399900" not in kinds


def test_mix_context_survives_an_empty_layer(vworld):
    vworld.empty.add("LT_C_ADRI_INFO")
    client, _ = _client()
    kinds = _kinds(_boundaries(client, [DONG], mix="1"))
    assert kinds[DONG] == "dong"
    assert RI not in kinds


@pytest.mark.parametrize(
    "level, selected",
    [("beopjungri", [RI]), ("beopjungri", [DONG]), ("eupmyeondong", [DONG[:8]])],
)
@pytest.mark.parametrize("bbox", [None, "127.39,36.63,127.43,36.66"])
def test_without_mix_one_layer_and_same_bytes_as_mix_off(vworld, level, selected, bbox):
    client, _ = _client()
    plain = _boundaries(client, selected, bbox=bbox, level=level)
    layers = {c[0] for c in vworld.calls}
    assert layers == {"LT_C_ADRI_INFO" if selected == [RI] else "LT_C_ADEMD_INFO"}
    assert _boundaries(client, selected, bbox=bbox, level=level, mix="0").content == plain.content


def test_mix_is_ignored_for_other_levels(vworld):
    client, _ = _client()
    plain = _boundaries(client, [DONG[:8]], level="eupmyeondong")
    count = len(vworld.calls)
    mixed = _boundaries(client, [DONG[:8]], level="eupmyeondong", mix="1")
    assert mixed.content == plain.content
    assert len(vworld.calls) == count * 2


def _neighbors(client, codes, *, mix="1", level="beopjungri"):
    params: list[tuple[str, str]] = [("level", level), *[("codes", c) for c in codes]]
    if mix is not None:
        params.append(("mix", mix))
    response = client.get("/map/neighbors", params=params)
    assert response.status_code == 200, response.text
    return response.json()


OTHER_RI = "4311331031"
OTHER_DONG = "4311312300"


def test_range_node_with_neighbors_is_ready_and_union_counts_ri_and_dong(vworld):
    client, _ = _client([(RI, OTHER_RI), (RI, DONG)])
    data = _neighbors(client, [RI])
    assert data["graph_ready"] is True
    assert data["neighbor_codes"] == sorted([OTHER_RI, DONG])
    assert data["neighbors_by_code"] == {RI: sorted([OTHER_RI, DONG])}


def test_range_zero_neighbor_code_is_ready_when_same_kind_node_in_sigungu(vworld):
    client, _ = _client([(OTHER_RI, "4311331032")])
    data = _neighbors(client, [RI])
    assert data["graph_ready"] is True
    assert data["neighbor_codes"] == []


@pytest.mark.parametrize(
    "edges, selected",
    [
        ([(OTHER_RI, "4311331032")], [DONG]),  # 리 노드만 있고 동 선택
        ([(OTHER_DONG, "4311312400")], [RI]),  # 동 노드만 있고 리 선택
        ([("4413131021", "4413131022")], [RI]),  # 다른 시군구
        ([(OTHER_RI, "4311331032")], [RI, DONG]),  # 하나라도 범위 밖
        ([(OTHER_DONG, "4311312400")], [MYEON]),  # 읍·면 코드
        ([], [RI]),
    ],
)
def test_range_outside(vworld, edges, selected):
    client, _ = _client(edges)
    assert _neighbors(client, selected)["graph_ready"] is False


def test_range_border_only_neighbors_are_ready_with_mix_but_not_without(vworld):
    client, _ = _client([(RI, "4413131021")])
    assert _neighbors(client, [RI])["graph_ready"] is True
    assert _neighbors(client, [RI], mix=None)["graph_ready"] is False


def test_without_mix_keeps_old_rule_and_bytes(vworld):
    client, _ = _client([(OTHER_RI, "4311331032")])
    plain = client.get("/map/neighbors", params={"level": "beopjungri", "codes": RI})
    off = client.get("/map/neighbors", params={"level": "beopjungri", "codes": RI, "mix": "0"})
    assert plain.content == off.content
    assert plain.json()["graph_ready"] is False


@pytest.mark.parametrize("mix", [None, "0"])
def test_without_mix_drops_every_non_ri_neighbor(vworld, mix):
    unknown = "4311399900"
    client, _ = _client([(RI, OTHER_RI), (RI, DONG), (RI, MYEON), (RI, unknown)])
    data = _neighbors(client, [RI], mix=mix)
    assert data["neighbors_by_code"] == {RI: [OTHER_RI]}
    assert data["neighbor_codes"] == [OTHER_RI]
    assert data["graph_ready"] is True
    assert _neighbors(client, [RI])["neighbor_codes"] == sorted([OTHER_RI, DONG, MYEON, unknown])


def test_without_mix_ready_is_decided_from_ri_neighbors_only(vworld):
    # 같은 시군구 이웃이 동뿐이면, 빼고 남은 타 시군구 리로는 ready 가 아니다.
    client, _ = _client([(RI, DONG), (RI, "4413131021")])
    data = _neighbors(client, [RI], mix=None)
    assert data["neighbor_codes"] == ["4413131021"]
    assert data["graph_ready"] is False
    assert _neighbors(client, [RI])["graph_ready"] is True


def test_without_mix_dong_only_neighbors_leave_an_empty_not_ready_answer(vworld):
    client, _ = _client([(RI, DONG)])
    data = _neighbors(client, [RI], mix=None)
    assert data["neighbors_by_code"] == {RI: []}
    assert data["neighbor_codes"] == []
    assert data["graph_ready"] is False


def test_without_mix_union_excludes_selected_and_dong(vworld):
    client, _ = _client([(RI, OTHER_RI), (RI, DONG), (OTHER_RI, "4311331032"), (OTHER_RI, OTHER_DONG)])
    data = _neighbors(client, [RI, OTHER_RI], mix=None)
    assert data["neighbor_codes"] == ["4311331032"]
    assert data["neighbors_by_code"] == {RI: [OTHER_RI], OTHER_RI: ["4311331032", RI]}


def test_without_mix_db_failure_stays_an_empty_answer(vworld):
    client, _ = _client(table=False)
    data = _neighbors(client, [RI], mix=None)
    assert data["neighbor_codes"] == []
    assert data["graph_ready"] is False


def test_mix_is_ignored_for_eupmyeondong_neighbors(vworld):
    client, _ = _client([("43113122", "43113123")], level="eupmyeondong")
    plain = _neighbors(client, ["43113122"], mix=None, level="eupmyeondong")
    assert _neighbors(client, ["43113122"], level="eupmyeondong") == plain


def test_mix_query_count_does_not_grow_with_selection(vworld):
    client, engine = _client([(RI, OTHER_RI), (DONG, OTHER_DONG), ("4413131021", "4413131022")])
    counts = []
    for selected in ([RI], [RI, DONG, OTHER_RI, "4413131021"]):
        seen: list[str] = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        _neighbors(client, selected)
        event.remove(engine, "before_cursor_execute", listener)
        counts.append(len(seen))
    assert counts[0] == counts[1] == 3  # 이웃, 시군구 노드, 레벨 edge 수 (종류 판정은 가짜 대장)


def test_mix_db_failure_is_an_error_not_out_of_range(vworld):
    client, _ = _client(table=False)
    with pytest.raises(OperationalError):
        _neighbors(client, [RI])
