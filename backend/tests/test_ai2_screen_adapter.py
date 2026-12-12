"""AI2-011 공통 라우터와 화면 어댑터 경계."""

import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai2_screen import built_regression
from app.ai2_screen import router as ai2_router
from app.ai2_screen.provider import ProviderResult
from app.ai2_screen.rows import sanitize_row
from app.ai2_screen.transaction_view import INVALID_TEXT
from app.ai2_screen.usage import UsageRecord
from app.built.db import get_built_db
from app.config import settings

PNG = b"\x89PNG\r\n\x1a\nai2-011"
VIEW = {"version": 1, "list_total": 2, "list_loaded": 2, "list_truncated": False, "selected_id": 901}
CONTEXT = {
    "app": "built",
    "panel": "RegressionCard",
    "scope": {"region_label": "가상동 12번지", "region_codes": ["99999"]},
    "facts": {
        "primary": {"n": 2, "r_squared": 0.5, "coefficients": [{"name": "gross_area", "estimate": 3.5}]},
        "correlations": [{"label": "연면적", "pearson_r": 0.4}],
        "screen_regression_stale": True,
        "regression_category_labels": {"구조": ["RC"]},
        "address": "TEST_PRIVATE_ADDRESS",
    },
}


def _rows():
    return [
        sanitize_row({"price": 1000 * n, "gross_area": 10, "zone_type": "일반상업", "fit": "포함"}, n) for n in (1, 2)
    ]


@pytest.fixture
def route(monkeypatch, tmp_path):
    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    monkeypatch.setattr(settings, "qa_audit_token", "test-token")
    monkeypatch.setattr(ai2_router.log, "usage_dir", lambda: tmp_path)
    monkeypatch.setattr(
        built_regression, "fetch_built_rows_with_ids", lambda db, **_: (_rows(), 3, {1: {}, 2: {}}, {901: 1})
    )
    sent = []
    state = {"result": ProviderResult(UsageRecord(prompt_tokens=10, completion_tokens=5), 1, "1번 거래 1,000만원")}

    def call(**kwargs):
        sent.append(kwargs["messages"])
        return state["result"]

    monkeypatch.setattr(ai2_router, "call", call)
    application = FastAPI()
    application.include_router(ai2_router.router, prefix="/api")
    application.dependency_overrides[get_built_db] = lambda: None
    client = TestClient(application)

    def ask(*, context=CONTEXT, scope=None, view=None, images=0):
        files = [("images", ("a.png", PNG, "image/png"))] * images
        if view is not None:
            files.append(("transaction_view", ("v.json", view, "application/json")))
        return client.post(
            "/api/lab/ai2/ask",
            data={"question": "질문", "context_json": json.dumps(context), "query_scope_json": json.dumps(scope or {})},
            files=files or None,
            headers={"X-Qa-Audit-Token": "test-token"},
        )

    def lines():
        return [line for path in tmp_path.glob("*.jsonl") for line in path.read_text(encoding="utf-8").splitlines()]

    return ask, sent, lines, state


@pytest.mark.parametrize(
    "app, panel",
    [("built", "PredictionCard"), ("land", "RegressionCard"), ("collective", "BuildingRegressionPanel"), ("built", "")],
)
def test_unregistered_screen_is_rejected_before_anything_else(route, app, panel):
    ask, sent, lines, _ = route
    # 조회 조건도 틀린 요청이지만 화면 확인이 먼저다.
    response = ask(context={"app": app, "panel": panel}, scope={"unknown": 1})
    assert response.status_code == 400
    assert response.json() == {"detail": "현재 1차 AI2는 복합 회귀 화면만 지원합니다."}
    assert sent == [] and lines() == []


# 분리 전 커밋 610d0979에서 같은 입력으로 뽑은 값.
BASELINE = {
    "plain": "3b1ea0d547a885809fa2bb4e5b0619e2901992b4bbfac079caa907a37af990f5",
    "view": "9cf9b41ca87e4b8af5393062d800f3fef72604eebda5bbb48518eaf4c28a3ec4",
    "invalid": "8c535596dd149f01dde174f6a4bb5060de6f5d5f08be62165dbf83b1e46502cc",
    "image": "1e2c9bac17b2ceebd3784d6351c14a20ec77091fd64ec6f3c82e47ce3251aa8d",
}
CASES = {
    "plain": {},
    "view": {"view": json.dumps(VIEW).encode()},
    "invalid": {"view": b"{}"},
    "image": {"images": 1},
}


@pytest.mark.parametrize("case", CASES)
def test_messages_match_bytes_before_the_split(route, case):
    ask, sent, _, _ = route
    assert ask(**CASES[case]).status_code == 200
    packed = json.dumps(sent[0], ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(packed.encode()).hexdigest() == BASELINE[case]


@pytest.mark.parametrize("case, status", [("plain", "none"), ("view", "included"), ("invalid", "invalid"), ("image", "none")])
def test_evidence_blocks_describe_the_sent_message(route, case, status):
    ask, sent, _, _ = route
    evidence = ask(**CASES[case]).json()["evidence"]
    blocks = {block["name"]: block for block in evidence["blocks"]}
    assert list(blocks) == ["screen_facts", "transactions", "transaction_view", "images"]
    content = sent[0][1]["content"]
    text = content[0]["text"]

    inline = json.loads(text.splitlines()[1])["facts"]
    assert set(inline) == {"primary", "correlations"}
    assert "\n화면 회귀 상태: " in text and "\n회귀 범주형 라벨: " in text
    assert blocks["screen_facts"]["count"] == len(inline) + 2

    table = text.split("(전체 3건 중 2건):\n")[1].split("\n\n")[0].splitlines()
    assert blocks["transactions"] == {"name": "transactions", "sent": len(table) - 1, "total": 3}
    assert blocks["transaction_view"]["status"] == status
    assert (INVALID_TEXT in text) == (status == "invalid")
    assert ('거래목록 화면 상태: {' in text) == (status == "included")
    assert blocks["images"]["count"] == sum(part["type"] == "image_url" for part in content)


def test_adapter_text_builder_only_receives_sanitized_context(route, monkeypatch):
    ask, sent, _, _ = route
    received = []
    original = built_regression.build_text_parts

    def spy(**kwargs):
        received.append(json.dumps(kwargs["context"], ensure_ascii=False))
        return original(**kwargs)

    monkeypatch.setattr(built_regression, "build_text_parts", spy)
    assert ask().status_code == 200
    for seen in (received[0], json.dumps(sent[0], ensure_ascii=False)):
        assert "TEST_PRIVATE_ADDRESS" not in seen and "12번지" not in seen and "99999" not in seen


@pytest.mark.parametrize("step", ["verification_rows", "screen_checks", "evidence_summary"])
def test_adapter_failure_after_model_call_records_one_line(route, monkeypatch, step):
    ask, sent, lines, _ = route

    def fail(*args):
        raise ValueError("TEST_PRIVATE_FAILURE")

    monkeypatch.setattr(built_regression, step, fail)
    response = ask()
    assert response.status_code == 500
    assert response.json() == {"detail": "AI2 응답 처리에 실패했습니다."}
    assert len(sent) == 1
    (line,) = lines()
    assert json.loads(line)["error"] == "response_processing_failed"
    assert "TEST_PRIVATE_FAILURE" not in line + response.text


@pytest.mark.parametrize(
    "case, status, calls, error",
    [
        ("ok", 200, 1, None), ("provider", 502, 1, "HTTP 500: x"), ("usage", 500, 1, "usage_unavailable"),
        ("tokens", 413, 0, "token_limit"), ("budget", 429, 0, "budget_stop"), ("key", 503, 0, "model_not_configured"),
    ],
)
def test_every_path_after_rows_records_one_line(route, monkeypatch, case, status, calls, error):
    ask, sent, lines, state = route
    if case == "provider":
        state["result"] = ProviderResult(UsageRecord(), 1, None, "HTTP 500: x")
    elif case == "usage":
        state["result"] = ProviderResult(None, 1, "답")
    elif case == "tokens":
        monkeypatch.setattr(ai2_router, "_MAX_PROMPT_TOKENS", 1)
    elif case == "budget":
        monkeypatch.setattr(ai2_router.log, "monthly_spend", lambda: 10_000.0)
    elif case == "key":
        monkeypatch.setattr(settings, "openai_api_key", "")
    assert ask().status_code == status
    assert len(sent) == calls
    (line,) = lines()
    assert json.loads(line)["error"] == error


def test_screen_checks_are_appended_and_turn_the_status_to_warning(route):
    ask, _, lines, _ = route
    context = {**CONTEXT, "facts": {**CONTEXT["facts"], "analysis_scope": {
        "scope_n_tx": 7, "include_partial": True}}}
    verification = ask(context=context, scope={"include_partial": False}).json()["verification"]
    assert [item["kind"] for item in verification["items"]][-2:] == ["transaction_count", "scope_mismatch"]
    assert verification["status"] == "warning"
    assert json.loads(lines()[0])["verification"] == "warning"
