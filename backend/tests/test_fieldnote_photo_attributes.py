"""FieldNote 사진 attributes 정규화. 네트워크를 쓰지 않는다."""

import json

from app.platform.fieldnote_ai_prompts import normalize_photo_content


def _load(content: str) -> dict:
    return json.loads(normalize_photo_content(content))


def test_ready_array_is_kept_even_when_longer_than_the_prompt_example():
    original = {
        "object_kind": "building",
        "primary_name": "창고",
        "summary": "단층",
        "attributes": [
            {"key": "structure", "label": "구조", "value": "철골"},
            {"key": "exterior", "label": "외장재", "value": "강판"},
            {"key": "use", "label": "용도", "value": "창고"},
            {"key": "roof", "label": "지붕", "value": "패널"},
            {"key": "floors", "label": "층수", "value": "1"},
        ],
    }
    text = json.dumps(original, ensure_ascii=False)
    assert normalize_photo_content(text) == text


def test_object_and_string_list_become_displayable_items():
    packed = _load(json.dumps({
        "primary_name": "굴삭기",
        "attributes": {"equipment_type": "굴삭기", "brand": "예시"},
    }))
    assert packed["attributes"] == [
        {"key": "equipment_type", "label": "equipment_type", "value": "굴삭기"},
        {"key": "brand", "label": "brand", "value": "예시"},
    ]
    assert packed["primary_name"] == "굴삭기"

    listed = _load(json.dumps({
        "summary": "외장",
        "attributes": ["칼라강판", "단층", "지붕 패널", "출입문", "다섯째"],
    }))
    assert [item["label"] for item in listed["attributes"]] == ["특징", "특징", "특징", "특징"]
    assert listed["attributes"][0]["value"] == "칼라강판"
    assert len(listed["attributes"]) == 4
    assert listed["summary"] == "외장"


def test_flat_keys_move_and_known_fields_stay():
    parsed = _load(json.dumps({
        "object_kind": "building",
        "object_kind_label": "건물",
        "primary_name": "창고",
        "summary": "단층으로 보임",
        "evidence": "외장",
        "alternates": [],
        "uncertainty_note": "",
        "reasoning": "개구부",
        "structure": "경량철골",
        "exterior": "칼라강판",
    }, ensure_ascii=False))
    assert parsed["object_kind"] == "building"
    assert parsed["primary_name"] == "창고"
    assert parsed["summary"] == "단층으로 보임"
    assert parsed["evidence"] == "외장"
    assert "structure" not in parsed
    assert parsed["attributes"] == [
        {"key": "structure", "label": "structure", "value": "경량철골"},
        {"key": "exterior", "label": "exterior", "value": "칼라강판"},
    ]


def test_ready_items_stay_unchanged_when_a_flat_key_is_added():
    parsed = _load(json.dumps({
        "primary_name": "창고",
        "attributes": [
            {"key": "use", "label": "용도", "value": "창고"},
            {"label": "외장재", "value": "강판"},
        ],
        "roof": "패널",
    }, ensure_ascii=False))
    assert parsed["attributes"][0] == {"key": "use", "label": "용도", "value": "창고"}
    assert parsed["attributes"][1] == {"label": "외장재", "value": "강판"}
    assert parsed["attributes"][2] == {"key": "roof", "label": "roof", "value": "패널"}
    assert "roof" not in parsed
    assert parsed["primary_name"] == "창고"


def test_label_only_items_count_as_ready_and_non_json_is_unchanged():
    text = json.dumps({"attributes": [{"label": "용도", "value": "창고"}]}, ensure_ascii=False)
    assert normalize_photo_content(text) == text
    assert normalize_photo_content("not-json") == "not-json"
    assert normalize_photo_content("[1,2]") == "[1,2]"
