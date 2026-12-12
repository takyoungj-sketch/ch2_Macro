"""AI2-009 거래목록 모달 상태 블록 시험."""

from __future__ import annotations

import json

import pytest

from app.ai2_screen.prompt import SYSTEM_PROMPT, build_messages
from app.ai2_screen.rows import sanitize_row
from app.ai2_screen.transaction_view import (
    INVALID,
    INVALID_TEXT,
    MAX_IDS,
    RESULT_ORDER_NOTE,
    build_transaction_view_text,
    parse_transaction_view,
)

# 합성 식별값: 원장 id·지번·도로명·검색어. 블록·기록 어디에도 나오면 안 된다.
LEDGER_IDS = (987654301, 987654302, 987654303, 987654304)
LOT = "산77-9번지"
ROAD = "가상누출로12길"
SEARCH = "검색어ZQX"
SECRETS = (LOT, ROAD, SEARCH, *map(str, LEDGER_IDS))


def _rows(count=3):
    return [sanitize_row({"price": 1000 * n, "gross_area": 10, "zone_type": "일반상업",
                          "building_use": "제2종근린생활"}, n) for n in range(1, count + 1)]


def _id_map():
    return {LEDGER_IDS[0]: 1, LEDGER_IDS[1]: 2, LEDGER_IDS[2]: 3}


def _item(identifier, score, group="normal", reasons=(), road=0.0):
    return {"id": identifier, "group": group, "similarity": score, "coverage": 1.0,
            "reasons": list(reasons), "distances": {"land_area": 0.123456, "zone": 0.5, "road_name": road},
            "age": 3, "age_from_ledger": False}


def _done_view(**overrides):
    view = {
        "version": 1, "list_total": 90, "list_loaded": 90, "list_truncated": False,
        "selected_id": LEDGER_IDS[0], "reviewed_ids": [LEDGER_IDS[1], LEDGER_IDS[2], LEDGER_IDS[3]],
        "reviewed_only": False, "min_score": None,
        "similarity": {
            "status": "done", "stale_reasons": [],
            "subject": {"land_area": 120.5, "gross_area": 300, "assessed_land_price": None, "age": 0,
                        "zone_type": "일반상업", "road_width_label": "12m미만", "building_use": "제2종근린생활",
                        "structure_group": "RC", "road_name_input": True},
            "variables_used": ["land_area", "zone", "road_name"],
            "weights_applied": {"land_area": 0.3333, "zone": 0.3333, "road_name": 0.3334},
            "weights_ignored": [], "weights_customized": False,
            "filters_applied": {"same_zone": {"requested": False, "applied": False, "reason": "user_off"},
                                "land_ratio": {"requested": True, "applied": True, "reason": None},
                                "gross_ratio": {"requested": True, "applied": False, "reason": "not_input"},
                                "exclude_partial": {"requested": True, "applied": True, "reason": None}},
            "counts": {"normal": 3, "low_coverage": 0, "excluded": 1, "unlinked_candidates": 0},
            "items": [_item(LEDGER_IDS[0], 91), _item(LEDGER_IDS[1], 80, road=1.0),
                      _item(LEDGER_IDS[2], 70), _item(LEDGER_IDS[3], 40, "excluded", ["지분거래"])],
        },
    }
    view.update(overrides)
    return view


def _text(view, rows=None, id_map=None):
    parsed = parse_transaction_view(json.dumps(view, ensure_ascii=False))
    return build_transaction_view_text(parsed, id_to_row_no=_id_map() if id_map is None else id_map,
                                       rows=_rows() if rows is None else rows)


def _messages(view_text):
    return build_messages(context={"app": "built", "panel": "RegressionCard", "facts": {}},
                          rows=_rows(), total_rows=3, question="질문", images=[], transaction_view=view_text)


OLD_SCOPE = ". 포함되지 않음: 거래목록 집계·배분·유사물건."
NEW_SCOPE = ". 포함되지 않음: 거래목록 집계·배분."


def _only_scope_and_block_differ(view_text):
    """fix1 기준: 블록 있음 = 기준에서 문장 한 곳(·유사물건 제거) + 블록 추가, 그 밖 0."""
    base = _messages(None)
    after = _messages(view_text)
    assert after[0]["content"] == SYSTEM_PROMPT == base[0]["content"]
    before_text = base[1]["content"][0]["text"]
    assert before_text.count(OLD_SCOPE) == 1
    expected = before_text.replace(OLD_SCOPE, NEW_SCOPE, 1) + "\n\n" + view_text
    assert after[1]["content"][0]["text"] == expected
    assert after[1]["content"][1:] == base[1]["content"][1:]


def test_absent_view_keeps_messages_byte_identical():
    base = _messages(None)
    assert json.dumps(_messages(None), ensure_ascii=False) == json.dumps(base, ensure_ascii=False)
    assert build_transaction_view_text(None, id_to_row_no={}, rows=[]) is None
    assert OLD_SCOPE in base[1]["content"][0]["text"]


def test_done_block_changes_only_scope_sentence_and_appends_block():
    _only_scope_and_block_differ(_text(_done_view()))


def test_not_calculated_block_also_drops_similarity_from_scope_sentence():
    text = _text(_done_view(similarity=None))
    assert '"유사물건":{"상태":"미계산"}' in text
    _only_scope_and_block_differ(text)


def test_invalid_line_keeps_scope_sentence():
    text = build_transaction_view_text(INVALID, id_to_row_no={}, rows=_rows())
    base = _messages(None)[1]["content"][0]["text"]
    after = _messages(text)[1]["content"][0]["text"]
    assert after == base + "\n\n" + text
    assert OLD_SCOPE in after and NEW_SCOPE not in after


def test_done_block_maps_ids_to_row_numbers_and_keeps_scores_distances_and_road_state():
    text = _text(_done_view())
    head, table = text.split(TABLE_HEAD)
    head, rank_line = head.split("\n")
    block = json.loads(head.removeprefix("거래목록 화면 상태: "))
    assert rank_line == RANK_PREFIX + " 1건 — 조건 밖 1건(지분거래 1건): 순위 4(점수 40)"
    assert block["selected_row_no"] == 1
    assert block["reviewed_by_user_row_nos"] == [2, 3]
    assert block["reviewed_by_user_count"] == 3
    assert block["범위"] == {"모달_조회_전체": 90, "모달_불러온_건수": 90, "모달_5000건_잘림": False,
                           "AI2_근거_거래_행": 3, "상태에_나온_거래": 4, "거래_행에_대응된_거래": 3,
                           "거래_행에_대응_안_된_거래": 1}
    assert "검토 1건" in block["범위_불완전"]
    sim = block["유사물건"]
    assert sim["상태"] == "완료"
    assert sim["대상_입력"]["age(년)"] == 0 and sim["대상_입력"]["assessed_land_price(원/㎡)"] == "미입력"
    assert sim["대상_입력"]["gross_area(㎡)"] == 300 and "형식_오류" not in sim["대상_입력"]
    assert sim["대상_입력"]["road_name"] == "입력 있음(값 미전달)"
    assert sim["조건"]["gross_ratio"] == "적용 안 함(대상 값 미입력)"
    assert sim["대응된_거래_수"] == 3 and sim["대응_안_된_거래_수"] == 1
    lines = table.splitlines()
    assert lines[0] == "row_no|group|similarity|coverage|d_land_area|d_zone|road_name|reasons|result_rank"
    assert lines[1:] == ["1|일반|91|1.0|0.1235|0.5|일치||1", "2|일반|80|1.0|0.1235|0.5|불일치||2",
                         "3|일반|70|1.0|0.1235|0.5|일치||3"]


@pytest.mark.parametrize(("similarity", "expected"), [
    (None, {"상태": "미계산"}),
    ({"status": "not_calculated"}, {"상태": "미계산"}),
    ({"status": "calculating"}, {"상태": "계산 중"}),
    ({"status": "failed"}, {"상태": "실패"}),
    ({"status": "stale", "stale_reasons": ["subject"]}, {"상태": "다시 계산 전(stale)", "바뀐_항목": ["대상 입력 변경"]}),
    ({"status": "stale", "stale_reasons": ["weights"]}, {"상태": "다시 계산 전(stale)", "바뀐_항목": ["비중 변경"]}),
    ({"status": "stale", "stale_reasons": ["list"]}, {"상태": "다시 계산 전(stale)", "바뀐_항목": ["거래목록 변경"]}),
])
def test_non_done_states_give_one_status_and_no_scores(similarity, expected):
    if similarity is not None and similarity["status"] != "not_calculated":
        # 완료가 아니면 함께 실려 온 점수·대상 입력은 쓰지 않는다.
        similarity = {**_done_view()["similarity"], **similarity, "stale_reasons": similarity.get("stale_reasons", [])}
    text = _text(_done_view(similarity=similarity))
    block = json.loads(text.removeprefix("거래목록 화면 상태: "))
    assert block["유사물건"] == expected
    assert "유사물건 점수" not in text and "\n" not in text


def test_selection_and_review_only_without_similarity():
    text = _text(_done_view(similarity=None, selected_id=None, reviewed_ids=[LEDGER_IDS[2]], reviewed_only=True))
    block = json.loads(text.removeprefix("거래목록 화면 상태: "))
    assert block["selected_row_no"] == "없음"
    assert block["reviewed_by_user_row_nos"] == [3] and block["reviewed_only_view"] is True
    assert "범위_불완전" not in block


def test_min_score_and_truncation_are_reported_as_facts():
    text = _text(_done_view(min_score=60, list_total=7200, list_loaded=5000, list_truncated=True))
    block = json.loads(text.split("\n")[0].removeprefix("거래목록 화면 상태: "))
    assert block["유사물건"]["점수_하한_보기"] == 60
    assert block["범위"]["모달_5000건_잘림"] is True and block["범위"]["모달_조회_전체"] == 7200


def test_unmatched_selected_and_missing_ids_mark_scope_incomplete():
    text = _text(_done_view(selected_id=111), id_map={LEDGER_IDS[0]: 1})
    block = json.loads(text.split("\n")[0].removeprefix("거래목록 화면 상태: "))
    assert block["selected_row_no"] == "대응 안 됨"
    assert "선택 1건" in block["범위_불완전"] and "유사도 일반 그룹 2건" in block["범위_불완전"]


@pytest.mark.parametrize("raw", [
    "not json", "[]", json.dumps({"version": 2}),
    json.dumps({**_done_view(), "reviewed_ids": list(range(MAX_IDS + 1))}),
    json.dumps({**_done_view(), "list_total": True}),
    json.dumps({**_done_view(), "selected_id": "987654301"}),
    "x" * (4 * 1024 * 1024 + 1),
], ids=["text", "list", "version", "too-many-ids", "bool-count", "string-id", "too-big"])
def test_invalid_view_becomes_one_fact_line_without_echo(raw):
    parsed = parse_transaction_view(raw)
    assert parsed is INVALID
    text = build_transaction_view_text(parsed, id_to_row_no=_id_map(), rows=_rows())
    assert text == "거래목록 화면 상태: 형식이 올바르지 않아 받지 않음."


def _leaky_view():
    view = _done_view()
    view[SEARCH] = {LOT: ROAD}
    view["search"] = SEARCH
    view["draft"] = {"road_name": ROAD, "lot_number": LOT}
    view["similarity"]["calculation_snapshot"] = {"subject": {"road_name": ROAD}, "rows_hash": SEARCH}
    view["similarity"]["subject"].update({"road_name": ROAD, "lot_number": LOT, ROAD: 1,
                                          "zone_type": ROAD, "building_use": LOT})
    view["similarity"]["variables_used"].append(ROAD)
    view["similarity"]["weights_applied"][ROAD] = 0.1
    view["similarity"]["weights_ignored"] = [LOT]
    view["similarity"]["filters_applied"][SEARCH] = {"requested": True, "applied": True, "reason": None}
    view["similarity"]["items"][0]["reasons"] = [f"도로명 {ROAD} 불일치", LOT, "지분거래"]
    view["similarity"]["items"][0]["distances"][LOT] = 0.5
    view["similarity"]["items"][0][ROAD] = SEARCH
    return view


def test_identifiers_in_values_nested_objects_keys_and_reasons_never_reach_block():
    text = _text(_leaky_view())
    assert all(secret not in text for secret in SECRETS)
    assert "목록 밖 값(미전달)" in text
    assert "1|일반|91|1.0|0.1235|0.5|일치|지분거래" in text


def _context():
    return {"app": "built", "panel": "RegressionCard", "facts": {"primary": {"n": 3}}}


def _ask(client, view, **extra):
    files = {"transaction_view": ("view.json", json.dumps(view, ensure_ascii=False).encode(), "application/json")}
    return client.post("/api/lab/ai2/ask", data={"question": "유사물건 비교", "context_json": json.dumps(_context()),
                                                 "query_scope_json": "{}"}, files=files, **extra)


def _route_app():
    from fastapi import FastAPI

    from app.ai2_screen.router import router

    app = FastAPI()
    app.include_router(router, prefix="/api")
    return app


def test_router_sends_block_but_no_identifier_to_model_log_or_response(monkeypatch):
    import app.ai2_screen.router as ai2_router
    from app.ai2_screen.provider import ProviderResult
    from app.ai2_screen.usage import UsageRecord
    from app.built.db import get_built_db
    from app.config import settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    lookup = {n: {"contract_date": "2026-01-0" + str(n), "price": 1000 * n, "lot_number": f"{n}-1",
                  "region": "가상동"} for n in (1, 2, 3)}
    monkeypatch.setattr("app.ai2_screen.built_regression.fetch_built_rows_with_ids",
                        lambda db, **_: (_rows(), 3, lookup, _id_map()))
    seen, logged = [], []
    monkeypatch.setattr(ai2_router, "call", lambda **kwargs: seen.append(kwargs["messages"]) or ProviderResult(
        usage=UsageRecord(prompt_tokens=10, completion_tokens=5), elapsed_ms=1, text="1번 거래 1,000만원"))
    monkeypatch.setattr(ai2_router.log, "monthly_spend", lambda: 0.0)
    monkeypatch.setattr(ai2_router.log, "record", lambda **kwargs: logged.append(kwargs))
    monkeypatch.setattr(settings, "qa_audit_token", "test-ai2-token")
    app = _route_app()
    app.dependency_overrides[get_built_db] = lambda: None
    response = _ask(TestClient(app), _leaky_view(), headers={"X-Qa-Audit-Token": "test-ai2-token"})
    assert response.status_code == 200, response.text
    sent = json.dumps(seen[0], ensure_ascii=False)
    assert "거래목록 화면 상태" in sent and "유사물건 점수" in sent
    assert all(secret not in sent for secret in SECRETS)
    assert all(secret not in json.dumps(logged, ensure_ascii=False, default=str) for secret in SECRETS)
    body = response.json()
    body.pop("row_lookup")
    assert all(secret not in json.dumps(body, ensure_ascii=False) for secret in SECRETS)


def test_router_without_view_sends_baseline_messages(monkeypatch):
    import app.ai2_screen.router as ai2_router
    from app.ai2_screen.provider import ProviderResult
    from app.ai2_screen.usage import UsageRecord
    from app.built.db import get_built_db
    from app.config import settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    monkeypatch.setattr("app.ai2_screen.built_regression.fetch_built_rows_with_ids", lambda db, **_: (_rows(), 3, {}, _id_map()))
    seen = []
    monkeypatch.setattr(ai2_router, "call", lambda **kwargs: seen.append(kwargs["messages"]) or ProviderResult(
        usage=UsageRecord(), elapsed_ms=1, text="답"))
    monkeypatch.setattr(ai2_router.log, "monthly_spend", lambda: 0.0)
    monkeypatch.setattr(ai2_router.log, "record", lambda **kwargs: None)
    monkeypatch.setattr(settings, "qa_audit_token", "test-ai2-token")
    app = _route_app()
    app.dependency_overrides[get_built_db] = lambda: None
    response = TestClient(app).post("/api/lab/ai2/ask", data={
        "question": "질문", "context_json": json.dumps(_context()), "query_scope_json": "{}"},
        headers={"X-Qa-Audit-Token": "test-ai2-token"})
    assert response.status_code == 200
    expected = build_messages(context={**_context(), "scope": {}}, rows=_rows(), total_rows=3, question="질문", images=[])
    assert "거래목록 화면 상태" not in json.dumps(seen[0], ensure_ascii=False)
    assert seen[0][0] == expected[0]


def test_general_member_cannot_send_transaction_view(monkeypatch):
    import app.admin_auth as admin_auth
    import app.ai2_screen.router as ai2_router
    from fastapi.testclient import TestClient

    calls = []
    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(admin_auth, "caller_role", lambda _request: "member")
    monkeypatch.setattr(ai2_router, "call", lambda **_: calls.append(True))
    assert _ask(TestClient(_route_app()), _done_view()).status_code == 403
    assert calls == []


# ---- AI2-009 fix2 ----
FAKE_ADDR = "가상시 가상구 합성로 987-65 합성빌딩"
FAKE_NUM = "876543210987"


def _capture_route(monkeypatch):
    import app.ai2_screen.router as ai2_router
    from app.ai2_screen.provider import ProviderResult
    from app.ai2_screen.usage import UsageRecord
    from app.built.db import get_built_db
    from app.config import settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    monkeypatch.setattr("app.ai2_screen.built_regression.fetch_built_rows_with_ids", lambda db, **_: (_rows(), 3, {}, _id_map()))
    seen, logged = [], []
    monkeypatch.setattr(ai2_router, "call", lambda **kwargs: seen.append(kwargs["messages"]) or ProviderResult(
        usage=UsageRecord(), elapsed_ms=1, text="답"))
    monkeypatch.setattr(ai2_router.log, "monthly_spend", lambda: 0.0)
    monkeypatch.setattr(ai2_router.log, "record", lambda **kwargs: logged.append(kwargs))
    monkeypatch.setattr(settings, "qa_audit_token", "test-ai2-token")
    app = _route_app()
    app.dependency_overrides[get_built_db] = lambda: None
    return TestClient(app), seen, logged


_BASE_FORM = {"question": "질문", "context_json": json.dumps({"app": "built", "panel": "RegressionCard",
                                                             "facts": {"primary": {"n": 3}}}),
              "query_scope_json": "{}"}
_HEADERS = {"X-Qa-Audit-Token": "test-ai2-token"}


@pytest.mark.parametrize("shape", ["form_field", "part_without_filename", "two_file_parts", "form_field_json"])
def test_non_file_or_repeated_view_part_is_one_fixed_line_and_never_echoed(monkeypatch, caplog, shape):
    client, seen, logged = _capture_route(monkeypatch)
    raw = json.dumps({"address": FAKE_ADDR}, ensure_ascii=False)
    data, files = dict(_BASE_FORM), None
    if shape == "form_field":
        data["transaction_view"] = FAKE_ADDR
    elif shape == "form_field_json":
        data["transaction_view"] = json.dumps(_done_view(), ensure_ascii=False) + FAKE_ADDR
    elif shape == "part_without_filename":
        files = {"transaction_view": (None, raw.encode(), "application/json")}
    else:
        files = [("transaction_view", ("a.json", raw.encode(), "application/json")),
                 ("transaction_view", ("b.json", json.dumps(_done_view()).encode(), "application/json"))]
    with caplog.at_level("DEBUG"):
        response = client.post("/api/lab/ai2/ask", data=data, files=files, headers=_HEADERS)
    assert response.status_code == 200, response.status_code
    sent = json.dumps(seen[0], ensure_ascii=False)
    assert INVALID_TEXT in sent and "유사물건 점수" not in sent
    captured = [response.text, sent, json.dumps(logged, ensure_ascii=False, default=str), caplog.text]
    assert all(FAKE_ADDR not in part and "987-65" not in part for part in captured)


def test_normal_file_part_still_builds_block(monkeypatch):
    client, seen, _ = _capture_route(monkeypatch)
    response = _ask(client, _done_view(), headers=_HEADERS)
    assert response.status_code == 200
    assert "유사물건 점수" in json.dumps(seen[0], ensure_ascii=False)


def test_other_parts_keep_existing_422(monkeypatch):
    client, seen, _ = _capture_route(monkeypatch)
    response = client.post("/api/lab/ai2/ask", data={"question": "질문"}, headers=_HEADERS)
    assert response.status_code == 422 and not seen


def _raw_view_text(view):
    """json.dumps가 NaN·Infinity 토큰을 내므로 브라우저 밖 합성 요청과 같은 바이트를 만든다."""
    return build_transaction_view_text(parse_transaction_view(json.dumps(view, ensure_ascii=False)),
                                       id_to_row_no=_id_map(), rows=_rows())


@pytest.mark.parametrize("field", ["land_area", "gross_area", "assessed_land_price", "age"])
@pytest.mark.parametrize("bad", [FAKE_NUM, int(FAKE_NUM), True, float("nan"), float("inf"), -float("inf"), -5,
                                 "12.5", [1], {"v": 1}], ids=["numeric_string", "out_of_range", "bool", "nan", "inf",
                                                              "neg_inf", "negative", "string", "list", "object"])
def test_subject_number_outside_engine_rules_is_dropped_with_fact_line(field, bad):
    view = _done_view()
    view["similarity"]["subject"][field] = bad
    text = _raw_view_text(view)
    subject = json.loads(text.split("거래목록 화면 상태: ", 1)[1].split("\n", 1)[0])["유사물건"]["대상_입력"]
    assert subject["형식_오류"] == "대상 입력 일부 형식 오류로 미전달"
    assert not any(key.startswith(field + "(") for key in subject)
    assert FAKE_NUM not in text and "NaN" not in text and "Infinity" not in text
    assert subject["zone_type"] == "일반상업"


def test_subject_numbers_within_engine_rules_pass_unchanged():
    view = _done_view()
    view["similarity"]["subject"].update({"land_area": 1_000_000, "gross_area": 0.5, "assessed_land_price": 1_000_000_000,
                                          "age": 150})
    subject = json.loads(_raw_view_text(view).split("거래목록 화면 상태: ", 1)[1].split("\n", 1)[0])["유사물건"]["대상_입력"]
    assert subject["land_area(㎡)"] == 1_000_000 and subject["gross_area(㎡)"] == 0.5
    assert subject["assessed_land_price(원/㎡)"] == 1_000_000_000 and subject["age(년)"] == 150
    assert "형식_오류" not in subject


@pytest.mark.parametrize("patch", [
    lambda v: v["similarity"]["items"][0].update(coverage="0.5"),
    lambda v: v["similarity"]["items"][0].update(coverage=1.5),
    lambda v: v["similarity"]["items"][0].update(coverage=True),
    lambda v: v["similarity"]["items"][0].update(coverage=float("nan")),
    lambda v: v["similarity"]["items"][0].update(similarity="91"),
    lambda v: v["similarity"]["items"][0].update(similarity=101),
    lambda v: v["similarity"]["items"][0].update(similarity=True),
    lambda v: v["similarity"]["items"][0]["distances"].update(land_area=FAKE_NUM),
    lambda v: v["similarity"]["items"][0]["distances"].update(land_area=float("inf")),
    lambda v: v["similarity"]["items"][0]["distances"].update(land_area=2),
    lambda v: v["similarity"]["weights_applied"].update(land_area=FAKE_NUM),
    lambda v: v["similarity"]["counts"].update(normal="3"),
    lambda v: v.update(list_total=FAKE_NUM),
    lambda v: v.update(reviewed_outside_list_count=True),
], ids=["cov_str", "cov_range", "cov_bool", "cov_nan", "sim_str", "sim_range", "sim_bool", "dist_str", "dist_inf",
        "dist_range", "weight_str", "count_str", "list_total_str", "outside_bool"])
def test_score_and_count_numbers_are_strict_json_numbers(patch):
    view = _done_view()
    patch(view)
    text = _raw_view_text(view)
    assert text == INVALID_TEXT
    assert FAKE_NUM not in text


def test_selection_and_review_outside_current_list_are_counts_only():
    view = _done_view(selected_id=None, reviewed_ids=[LEDGER_IDS[1]], selected_outside_list=True,
                      reviewed_outside_list_count=2)
    block = json.loads(_text(view).split("거래목록 화면 상태: ", 1)[1].split("\n", 1)[0])
    assert block["selected_row_no"] == "없음"
    assert block["reviewed_by_user_row_nos"] == [2]
    assert block["현재_목록에_없는_선택_검토"] == "선택 1건, 검토 2건(현재 거래목록에 없어 행 번호 미전달)"
    assert "현재_목록에_없는_선택_검토" not in _text(_done_view())


# ---- AI2-009 fix3 ----
def _subject_block(view):
    text = _raw_view_text(view)
    return json.loads(text.split("거래목록 화면 상태: ", 1)[1].split("\n", 1)[0])["유사물건"]["대상_입력"]


_SUBJECT_KEYS = {"land_area": "land_area(㎡)", "gross_area": "gross_area(㎡)",
                 "assessed_land_price": "assessed_land_price(원/㎡)", "age": "age(년)"}


@pytest.mark.parametrize(("field", "value"), [
    ("land_area", 0.0000001), ("land_area", 1e-300), ("land_area", 1.23456789), ("land_area", 1_000_000),
    ("land_area", 1_000_000.0), ("gross_area", 0.0000001), ("gross_area", 1e-300), ("gross_area", 1.23456789),
    ("gross_area", 10_000_000), ("assessed_land_price", 1), ("assessed_land_price", 1_000_000_000),
    ("age", 0), ("age", -0.0), ("age", 0.0000001), ("age", 1.23456789), ("age", 150), ("age", 150.0),
])
def test_subject_numbers_passing_engine_rules_reach_block_unchanged(field, value):
    view = _done_view()
    view["similarity"]["subject"][field] = value
    got = _subject_block(view)[_SUBJECT_KEYS[field]]
    assert type(got) is type(value) and got == value and repr(got) == repr(value)
    if value != 0:
        assert got != 0


def test_group_counts_accept_engine_max_rows_and_reject_one_more():
    from app.built.similarity.constants import MAX_ROWS

    for key in ("normal", "low_coverage", "excluded", "unlinked_candidates"):
        view = _done_view()
        view["similarity"]["counts"][key] = MAX_ROWS
        text = _raw_view_text(view)
        assert text != INVALID_TEXT and f'"{key}":{MAX_ROWS}' in text
        view["similarity"]["counts"][key] = MAX_ROWS + 1
        text = _raw_view_text(view)
        assert text == INVALID_TEXT and str(MAX_ROWS + 1) not in text


# ---- fix4·fix5: 대응 안 된 점수 거래의 유사도 결과 순위·점수·그룹 줄, 점수표 result_rank 열 ----
ORDER_NOTE = "계산 결과 순서: 일반→정보 부족→조건 밖, 그룹 안 점수 높은 순; 표 정렬·점수 하한·검토만 보기와 무관"
RANK_PREFIX = "유사도 결과 순위(" + ORDER_NOTE + ") 중 AI2 거래 행에 없는 거래:"
TABLE_HEAD = ("\n유사물건 점수(거래 행 row_no 기준, 유사도 결과 순서 — " + ORDER_NOTE
              + "; result_rank = 이 순서의 순위):\n")
SCREEN_CLAIMS = ("화면 점수 순위", "화면 점수 순서", "화면 순위", "화면 순서")


def test_result_order_note_is_fixed_text():
    assert RESULT_ORDER_NOTE == ORDER_NOTE


def _rank_view(items):
    view = _done_view(selected_id=None, reviewed_ids=[])
    view["similarity"]["items"] = items
    return view


def _rank_line(text):
    lines = [line for line in text.split("\n") if line.startswith(RANK_PREFIX)]
    assert len(lines) <= 1
    return lines[0] if lines else None


def test_rank_line_absent_when_every_scored_item_is_matched():
    text = _text(_rank_view([_item(LEDGER_IDS[0], 91), _item(LEDGER_IDS[1], 80), _item(LEDGER_IDS[2], 70)]))
    assert _rank_line(text) is None
    assert text.splitlines()[-3:] == ["1|일반|91|1.0|0.1235|0.5|일치||1", "2|일반|80|1.0|0.1235|0.5|일치||2",
                                      "3|일반|70|1.0|0.1235|0.5|일치||3"]


def test_rank_line_groups_ranges_for_top_middle_bottom_and_ties():
    ids = list(range(5001, 5011))
    scores = [96, 91, 88, 87, 87, 85, 85, 85, 80, 78]
    items = [_item(i, s) for i, s in zip(ids, scores)]
    id_map = {5005: 1, 5009: 2}  # 5위(87)·9위(80)만 거래 행에 있다
    text = _text(_rank_view(items), id_map=id_map)
    assert _rank_line(text) == (RANK_PREFIX + " 8건 — 일반 8건: 순위 1~4·6~8·10(점수 96·91·88·87·85×3·78)")
    head, table = text.split(TABLE_HEAD)
    assert head.endswith(_rank_line(text))
    assert table.splitlines()[1:] == ["1|일반|87|1.0|0.1235|0.5|일치||5", "2|일반|80|1.0|0.1235|0.5|일치||9"]


def test_rank_line_splits_groups_and_marks_partial_only_from_engine_reason():
    items = [_item(6001, 90), _item(6002, 70), _item(6003, 60, "low_coverage", ["정보 부족"]),
             _item(6004, 55, "low_coverage", ["정보 부족"]), _item(6005, 50, "excluded", ["지분거래"]),
             _item(6006, 45, "excluded", ["용도지역 불일치"])]
    text = _text(_rank_view(items), id_map={6002: 1})
    assert _rank_line(text) == (RANK_PREFIX + " 5건 — 일반 1건: 순위 1(점수 90) / 정보 부족 2건: 순위 3~4(점수 60·55)"
                                " / 조건 밖 2건(지분거래 1건): 순위 5~6(점수 50·45)")


def test_rank_line_without_any_matched_item_has_no_table():
    text = _text(_rank_view([_item(7001, 66), _item(7002, 66)]), id_map={})
    assert _rank_line(text) == RANK_PREFIX + " 2건 — 일반 2건: 순위 1~2(점수 66×2)"
    assert "유사물건 점수(" not in text


@pytest.mark.parametrize("similarity", [
    None, {"status": "not_calculated"}, {"status": "calculating"}, {"status": "failed"},
    {"status": "stale", "stale_reasons": ["subject"]},
])
def test_rank_line_absent_when_similarity_not_done(similarity):
    view = _done_view()
    view["similarity"] = similarity
    text = _text(view, id_map={})
    assert _rank_line(text) is None and "result_rank" not in text


def test_rank_line_and_rank_column_leak_no_identifiers_or_details():
    items = [_item(LEDGER_IDS[3], 99), _item(LEDGER_IDS[0], 91), _item(LEDGER_IDS[1], 80)]
    items[0]["distances"]["land_area"] = 0.777777  # 미대응 항목의 거리도 블록에 없어야 한다
    view = _rank_view(items)
    view["similarity"]["subject"]["structure_group"] = "RC"
    text = _text(view)
    line = _rank_line(text)
    assert line == RANK_PREFIX + " 1건 — 일반 1건: 순위 1(점수 99)"
    for secret in SECRETS:
        assert secret not in text
    assert "0.7778" not in text
    _only_scope_and_block_differ(text)


def test_rank_line_writes_missing_score_as_text_not_none():
    items = [_item(8001, None), _item(8002, None), _item(8003, 40), _item(8004, None, "low_coverage", ["정보 부족"])]
    text = _text(_rank_view(items), id_map={8003: 1})
    assert _rank_line(text) == (RANK_PREFIX + " 3건 — 일반 2건: 순위 1~2(점수 없음×2)"
                                " / 정보 부족 1건: 순위 4(점수 없음)")
    assert "None" not in text and "점수 점수" not in text


@pytest.mark.parametrize(("scores", "expected"), [
    ([None], "순위 1(점수 없음)"),                              # null만
    ([96, None, None], "순위 1~3(점수 96·없음×2)"),            # 연속 null
    ([None, 88, None], "순위 1~3(점수 없음·88·없음)"),          # null 섞임
    ([96, 85, 85, None, 80], "순위 1~5(점수 96·85×2·없음·80)"),
])
def test_rank_line_null_scores_read_once_as_score(scores, expected):
    items = [_item(9001 + k, s) for k, s in enumerate(scores)]
    text = _text(_rank_view(items), id_map={})
    assert _rank_line(text) == RANK_PREFIX + f" {len(scores)}건 — 일반 {len(scores)}건: {expected}"
    assert "점수 점수" not in text and "None" not in text


def test_rank_line_with_scores_only_is_unchanged_from_fix5():
    # fix5와 바이트 동일해야 하는 점수 있는 사례.
    items = [_item(5001 + k, s) for k, s in enumerate([96, 91, 88, 87, 87, 85, 85, 85, 80, 78])]
    text = _text(_rank_view(items), id_map={5005: 1, 5009: 2})
    assert _rank_line(text) == RANK_PREFIX + " 8건 — 일반 8건: 순위 1~4·6~8·10(점수 96·91·88·87·85×3·78)"
    assert "없음" not in _rank_line(text)


@pytest.mark.parametrize("overrides", [
    {}, {"min_score": 60}, {"reviewed_only": True}, {"min_score": 80, "reviewed_only": True},
])
def test_block_never_calls_result_order_a_screen_rank(overrides):
    # 금액·계약일 정렬은 상태로 오지 않는다. 점수 하한·검토만 보기를 켜도 순번 이름은 결과 순서다.
    view = _done_view(**overrides)
    text = _text(view)
    for claim in SCREEN_CLAIMS:
        assert claim not in text
    assert text.count(RANK_PREFIX) == 1 and text.count(TABLE_HEAD) == 1
    assert text.splitlines()[-3:] == ["1|일반|91|1.0|0.1235|0.5|일치||1", "2|일반|80|1.0|0.1235|0.5|불일치||2",
                                      "3|일반|70|1.0|0.1235|0.5|일치||3"]
