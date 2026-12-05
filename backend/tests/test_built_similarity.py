from math import log

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.built.router import router
from app.built.similarity.engine import candidate_age, rank_similarity
from app.built.similarity.schemas import SimilarityRequest, SimilarityRow


FILTERS = dict(same_zone=False, land_ratio=False, gross_ratio=False, exclude_partial=True)


def payload(subject, rows=None, *, filters=None, weights=None):
    body = {
        "subject": subject,
        "rows": [{"id": 1}] if rows is None else rows,
        "filters": FILTERS if filters is None else filters,
    }
    if weights is not None:
        body["weights"] = weights
    return body


def rank(subject, rows, **options):
    return rank_similarity(SimilarityRequest.model_validate(payload(subject, rows, **options)))


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router, prefix="/api")
    return TestClient(app)


@pytest.mark.parametrize("ratio", [1, 1.5, 2, 3, 5])
def test_log_ratio_caps(ratio):
    result = rank(
        {"land_area": 100, "gross_area": 100, "assessed_land_price": 100},
        [{"id": 1, "land_area": 100 * ratio, "gross_area": 100 * ratio,
          "assessed_land_price": 100 * ratio}],
    ).items[0]
    area = min(log(ratio) / log(3), 1)
    assert result.distances == pytest.approx(
        dict(land_area=area, gross_area=area, land_price=min(log(ratio) / log(2), 1))
    )


def test_numeric_missing_and_half_up():
    result = rank(
        {"age": 0, "land_area": 100, "gross_area": 10, "assessed_land_price": 1},
        [{"id": 1, "land_area": 0, "gross_area": -1, "assessed_land_price": 0, "building_age": 3.75},
         {"id": 2}],
    )
    first, second = result.items
    assert first.similarity == 88
    assert first.coverage == 0.25
    assert first.distances == {"age": 0.125}
    assert first.group == "low_coverage"
    assert first.reasons == ["정보 부족"]
    assert second.similarity is None
    assert second.coverage == 0


@pytest.mark.parametrize(("field", "reference", "value", "key", "distance"), [
    ("building_use", "제1종근린생활", "제2종근린생활", "use", 0.5),
    ("building_use", "단독", "다가구", "use", 0.5),
    ("building_use", "단독", "숙박", "use", 1.0),
    ("building_use", " 기타 ", "기타", "use", 0.0),
    ("building_use", "단독", "nan", "use", None),
    ("structure_group", "RC", "SRC", "structure", 0.5),
    ("structure_group", "RC", "철골", "structure", 0.5),
    ("structure_group", "RC", "벽돌", "structure", 1.0),
    ("structure_group", "벽돌", "블록", "structure", 0.5),
    ("structure_group", "RC", "NaN", "structure", None),
    ("structure_group", "RC", "철콘", "structure", None),
    ("structure_group", "기타", "기타", "structure", 0.0),
    ("zone_type", "일반상업지역", "일반상업", "zone", 0.0),
    ("zone_type", "일반상업", "근린상업", "zone", 0.5),
    ("zone_type", "일반상업", "자연녹지", "zone", 1.0),
    ("zone_type", "개발제한구역", "개발제한구역", "zone", 0.0),
    ("zone_type", "개발제한구역", "자연녹지", "zone", 1.0),
    ("zone_type", "개발제한구역", "용도미지정", "zone", 1.0),
    ("zone_type", "관리", "계획관리", "zone", 0.5),
    ("zone_type", "일반주거", "제2종일반주거", "zone", 0.5),
    ("zone_type", "일반주거", "도시지역", "zone", None),
    ("road_width_label", "8m미만", "12m미만", "road_grade", 1 / 3),
    ("road_width_label", "8m미만", "25m이상", "road_grade", 1.0),
    ("road_width_label", "12m미만", "표 밖", "road_grade", None),
    ("road_name", "도로 가 ", "도로 가", "road_name", 0.0),
    ("road_name", "도로 가", "도로 나", "road_name", 1.0),
])
def test_distances_for_categories(field, reference, value, key, distance):
    item, = rank({field: reference}, [{"id": 0, field: value}]).items
    assert item.distances == ({key: distance} if distance is not None else {})
    assert item.coverage == (1 if distance is not None else 0)


@pytest.mark.parametrize(("fields", "expected"), [
    (dict(building_age=0, approve_year=1990, contract_year=2020), (0, False)),
    (dict(approve_year=1900, contract_year=1900), (0, True)),
    (dict(approve_year=2100, contract_year=2101), (1, True)),
    (dict(approve_year=1899, contract_year=2020), (None, False)),
    (dict(approve_year=2101, contract_year=2102), (None, False)),
    (dict(approve_year=2010, contract_year=2009), (None, False)),
    (dict(approve_year=2020), (None, False)),
])
def test_candidate_age(fields, expected):
    assert candidate_age(SimilarityRow(id=1, **fields)) == expected


def test_unentered_values_and_candidate_extras_do_not_change_items(client):
    first = client.post("/api/built/similarity/rank", json=payload({"land_area": 1}))
    second = client.post("/api/built/similarity/rank", json=payload(
        {"land_area": 1, "building_use": " NaN ", "gross_area": "", "road_name": None},
        [{"id": 1, "price": 999, "enrich": False, "building_use": "숙박", "gross_area": 900,
          "road_name": "도로 가", "zone_type": "일반상업", "structure_group": "SRC",
          "road_width_label": "8m미만", "assessed_land_price": 500}],
    ))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert set(SimilarityRow.model_fields) == {
        "id", "assessed_land_price", "land_area", "gross_area", "building_age",
        "approve_year", "contract_year", "road_width_label", "building_use",
        "structure_group", "road_name", "zone_type", "is_partial_ownership", "match_tier",
    }


def test_age_metadata_remains_available_without_age_in_scoring():
    old, = rank({"land_area": 1}, [{"id": 1, "land_area": 1, "building_age": 30}]).items
    new, = rank({"land_area": 1}, [
        {"id": 1, "land_area": 1, "approve_year": 2020, "contract_year": 2020},
    ]).items
    assert (old.age, old.age_from_ledger, new.age, new.age_from_ledger) == (30, False, 0, True)
    assert old.model_dump(exclude={"age", "age_from_ledger"}) == new.model_dump(
        exclude={"age", "age_from_ledger"}
    )


def test_filter_status_and_partial_default_request():
    filters = dict.fromkeys(FILTERS, True)
    result = rank({"road_name": "도로 가"}, [{"id": 1}], filters=filters)
    assert result.counts.excluded == 0
    assert result.filters_applied["exclude_partial"].applied
    for key in ("same_zone", "land_ratio", "gross_ratio"):
        assert result.filters_applied[key].model_dump() == {
            "requested": True, "applied": False, "reason": "not_input",
        }
    partial_result = rank({"zone_type": "일반상업"}, [
        {"id": 1, "zone_type": "근린상업"},
        {"id": 2, "zone_type": "근린상업", "is_partial_ownership": True},
    ])
    assert [item.group for item in partial_result.items] == ["normal", "excluded"]
    assert partial_result.items[1].reasons == ["지분거래"]
    assert partial_result.items[1].similarity == 50
    assert partial_result.filters_applied["same_zone"].reason == "user_off"


def test_filter_boundaries_and_accumulated_reasons():
    result = rank({"zone_type": "일반상업", "land_area": 100, "gross_area": 200}, [
        {"id": 1, "zone_type": "일반상업", "land_area": 50, "gross_area": 400},
        {"id": 2, "zone_type": "일반상업", "land_area": 200, "gross_area": 100},
        {"id": 3, "zone_type": "근린상업", "land_area": 100, "gross_area": 200},
        {"id": 4, "land_area": 205, "is_partial_ownership": True},
        {"id": 5, "zone_type": "일반상업", "gross_area": 200},
    ], filters=dict.fromkeys(FILTERS, True))
    items = {item.id: item for item in result.items}
    assert items[1].group == items[2].group == "normal"
    assert items[3].reasons == ["용도지역 불일치"]
    assert items[4].reasons == ["용도지역 없음", "대지 면적비 범위 밖", "연면적 없음", "지분거래"]
    assert items[5].reasons == ["대지 없음"]


def test_stable_sort_orders_group_then_score_then_coverage():
    result = rank({"land_area": 100, "gross_area": 100}, [
        {"id": 1, "land_area": 100},
        {"id": 2, "land_area": 100, "gross_area": 100, "is_partial_ownership": True},
        {"id": 3, "land_area": 100, "gross_area": 100},
        {"id": 4, "land_area": 100, "gross_area": 100},
        {"id": 5, "land_area": 120, "gross_area": 120},
        {"id": 6},
        {"id": 7, "is_partial_ownership": True, "land_area": 100},
    ])
    assert [item.id for item in result.items] == [3, 4, 5, 1, 6, 2, 7]


def test_weights_apply_only_to_input_and_comparable_variables():
    subjects = {"assessed_land_price": 100, "land_area": 1}
    rows = [
        {"id": 1, "land_area": 1, "assessed_land_price": 200, "match_tier": "A1"},
        {"id": 2, "land_area": 1, "match_tier": ""},
        {"id": 3, "assessed_land_price": 100, "match_tier": "A2"},
    ]
    base = rank(subjects, rows)
    assert rank(subjects, rows, weights={"land_area": 1, "land_price": 1}) == base
    assert rank(subjects, rows, weights={"land_area": 2, "land_price": 2}).items == base.items
    ignored = rank(subjects, rows, weights={"use": 2})
    assert ignored.weights_ignored == ["use"]
    assert ignored.items == base.items
    result = rank(subjects, rows, weights={"land_price": 2})
    assert result.variables_used == ["land_area", "land_price"]
    assert result.weights_requested == {"land_area": 1, "land_price": 2}
    assert result.weights_applied == {"land_area": 0.3333, "land_price": 0.6667}
    assert result.weights_customized
    assert result.counts.unlinked_candidates == 1
    assert result.items[0].similarity == 33
    assert result.items[0].coverage == 1
    assert result.items[1].coverage == pytest.approx(2 / 3)
    assert result.items[2].coverage == pytest.approx(1 / 3)
    assert result.items[2].coverage < next(item.coverage for item in base.items if item.id == 2)
    assert "SRC" in result.params.structure_groups[0]
    assert sum(rank(
        {"land_area": 1, "gross_area": 1, "age": 0}, rows
    ).weights_applied.values()) == pytest.approx(1)


@pytest.mark.parametrize(("subject", "loc"), [
    ({}, ("subject",)), ({"age": 0, "unknown": 1}, ("subject", "unknown")),
    ({"land_area": 0}, ("subject", "land_area")), ({"land_area": -1}, ("subject", "land_area")),
    ({"land_area": 1_000_001}, ("subject", "land_area")),
    ({"gross_area": 0}, ("subject", "gross_area")), ({"gross_area": -1}, ("subject", "gross_area")),
    ({"gross_area": 10_000_001}, ("subject", "gross_area")),
    ({"assessed_land_price": 0}, ("subject", "assessed_land_price")),
    ({"assessed_land_price": 1_000_000_001}, ("subject", "assessed_land_price")),
    ({"assessed_land_price": 0.5}, ("subject", "assessed_land_price")),
    ({"age": -1}, ("subject", "age")), ({"age": 151}, ("subject", "age")),
    ({"road_width_label": "10m"}, ("subject", "road_width_label")),
    ({"zone_type": "도시지역"}, ("subject", "zone_type")),
    ({"structure_group": "철콘"}, ("subject", "structure_group")),
    ({"structure_group": "철골철콘"}, ("subject", "structure_group")),
    ({"building_use": "NaN"}, ("subject",)),
])
def test_bad_subject_has_422_with_field_message(client, subject, loc):
    assert_invalid(client, payload(subject), loc)


def assert_invalid(client, body, loc):
    result = client.post("/api/built/similarity/rank", json=body)
    assert result.status_code == 422
    assert any(tuple(issue["loc"]) == ("body", *loc) and issue["msg"]
               for issue in result.json()["detail"])


@pytest.mark.parametrize("rows", [[], [{"id": 1}, {"id": 1}],
                                  [{"id": i} for i in range(5_001)]])
def test_bad_rows_have_422(client, rows):
    assert_invalid(client, payload({"age": 0}, rows), ("rows",))


def test_rows_require_id(client):
    assert_invalid(client, payload({"age": 0}, [{}]), ("rows", 0, "id"))


@pytest.mark.parametrize(("filters", "field"), [
    ({k: v for k, v in FILTERS.items() if k != "land_ratio"}, "land_ratio"),
    ({**FILTERS, "unknown": True}, "unknown"),
    ({**FILTERS, "gross_ratio": 1}, "gross_ratio"),
])
def test_bad_filters_have_422(client, filters, field):
    assert_invalid(client, payload({"age": 0}, filters=filters), ("filters", field))


@pytest.mark.parametrize("value", [0, 1.5, 3, -1, True, "1"])
def test_bad_weights_have_422(client, value):
    assert_invalid(client, payload({"age": 0}, weights={"age": value}), ("weights", "age"))


def test_unknown_weight_has_422(client):
    assert_invalid(client, payload({"age": 0}, weights={"unknown": 1}), ("weights", "unknown"))


def test_structure_error_message_and_request_log(client, caplog):
    response = client.post("/api/built/similarity/rank", json=payload({"structure_group": "철콘"}))
    assert response.json()["detail"][0]["msg"] == "구조 값이 올바르지 않습니다"
    caplog.set_level("INFO", logger="app.built.similarity.router")
    response = client.post("/api/built/similarity/rank", json=payload(
        {"road_name": "요청값 시험용"}, [{"id": 123456789, "road_name": "후보값 시험용"}],
    ))
    assert response.status_code == 200
    messages = [record.getMessage() for record in caplog.records
                if record.name == "app.built.similarity.router"]
    assert len(messages) == 1
    assert messages[0].startswith("similarity rows=1 elapsed_ms=")
    assert not any(value in messages[0] for value in ("요청값 시험용", "후보값 시험용", "123456789"))
