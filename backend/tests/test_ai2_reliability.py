import json
import math
import sys
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai2_screen import router as ai2_router
from app.ai2_screen.prompt import _csv_rows
from app.ai2_screen.provider import ProviderResult
from app.ai2_screen.rows import _with_lookup
from app.ai2_screen.schemas import Ai2RowLookup, Ai2Verification
from app.ai2_screen.usage import UsageRecord, estimate_tokens, usage_cost_krw
from app.built.db import get_built_db
from app.config import settings


@pytest.mark.parametrize("missing", [float("nan"), float("inf"), -float("inf"), Decimal("NaN"), Decimal("Infinity")])
def test_nonfinite_transaction_fields_become_missing_in_csv_and_lookup(missing):
    row = dict.fromkeys(
        (
            "contract_date", "contract_year", "contract_month", "trade_year_label", "asset_type",
            "price", "gross_area", "land_area", "zone_type", "assessed_land_price", "fit", "deal_type",
            "is_partial_ownership", "building_use", "building_age", "road_code", "addr2", "lot_number",
        ),
        missing,
    )
    row.update(transaction_id=321, addr3="가상동")
    rows, _, lookup, ids = _with_lookup([row], 1)
    assert ids == {321: 1}
    csv_header, csv_row = _csv_rows(rows).splitlines()
    rendered = dict(zip(csv_header.split("|"), csv_row.split("|"), strict=True))
    assert rendered["transaction_type"] == ""
    assert rendered["period"] == ""
    assert rendered["asset_type"] == ""
    assert rendered["fit"] == ""
    assert rendered["partial_ownership"] == ""
    assert rendered["features"] == "{}"
    assert lookup[1]["region"] == "가상동"
    assert lookup[1]["transaction_type"] is None
    assert lookup[1]["lot_number"] is None
    assert lookup[1]["partial_ownership"] is None
    Ai2RowLookup.model_validate(lookup[1])
    json.dumps([rows, lookup], allow_nan=False)


def test_finite_inputs_and_legacy_missing_flags_keep_their_values():
    rows, _, lookup, _ = _with_lookup(
        [{"price": 1e18, "gross_area": 1e-308, "deal_type": "중개거래", "contract_year": 2026, "contract_month": 10}],
        1,
    )
    assert rows[0]["price"] == 1e18
    assert rows[0]["period"] == "2026-10"
    assert rows[0]["transaction_type"] == lookup[1]["transaction_type"] == "중개거래"
    assert rows[0]["partial_ownership"] == lookup[1]["partial_ownership"] == "아니오"
    assert rows[0]["unit_price"] is lookup[1]["unit_price_gross"] is None
    json.dumps([rows, lookup], allow_nan=False)


@pytest.fixture
def local_ask(monkeypatch, tmp_path):
    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    monkeypatch.setattr(settings, "qa_audit_token", "test-token")
    monkeypatch.setattr(ai2_router.log, "usage_dir", lambda: tmp_path)
    application = FastAPI()
    application.include_router(ai2_router.router, prefix="/api")
    application.dependency_overrides[get_built_db] = lambda: None
    client = TestClient(application)
    calls = []
    usage = UsageRecord(prompt_tokens=1200, completion_tokens=43, cached_tokens=500)

    def call(**kwargs):
        calls.append(kwargs["messages"])
        return ProviderResult(usage, 21, "합성 모델 답변 TEST_PRIVATE_ANSWER")

    def ask():
        return client.post(
            "/api/lab/ai2/ask",
            data={"question": "단가 비교", "context_json": json.dumps({"app": "built", "panel": "RegressionCard"})},
            headers={"X-Qa-Audit-Token": "test-token"},
        )

    monkeypatch.setattr(ai2_router, "call", call)
    return ask, calls, usage, tmp_path


@pytest.mark.parametrize("failure", ["lookup", "verification", "response"])
def test_postprocessing_failure_still_records_cost_once(local_ask, monkeypatch, failure):
    ask, calls, usage, log_dir = local_ask
    marker = "TEST_PRIVATE_LOOKUP"
    lookup = {1: {"transaction_type": {"address": marker}} if failure == "lookup" else {1: {}}}
    monkeypatch.setattr("app.ai2_screen.built_regression.fetch_built_rows_with_ids", lambda *a, **kw: ([{"row_no": 1}], 1, lookup, {}))
    monkeypatch.setattr(ai2_router, "verify_answer", lambda *a, **kw: (Ai2Verification(status="pass"), {1}))

    def fail(*args, **kwargs):
        raise ValueError(marker)

    if failure == "verification":
        monkeypatch.setattr(ai2_router, "verify_answer", fail)
    if failure == "response":
        monkeypatch.setattr(ai2_router, "Ai2AskResponse", fail)

    response = ask()
    assert response.status_code == 500
    assert response.json() == {"detail": "AI2 응답 처리에 실패했습니다."}
    assert len(calls) == 1
    logs = list(log_dir.glob("ai2-questions-*.jsonl"))
    content = logs[0].read_text(encoding="utf-8")
    assert marker not in content + response.text
    assert "TEST_PRIVATE_ANSWER" not in content + response.text
    lines = content.splitlines()
    assert len(logs) == len(lines) == 1
    row = json.loads(lines[0])
    assert row["prompt_tokens"] == 1200
    assert row["completion_tokens"] == 43
    assert row["cost_krw"] == round(usage_cost_krw(usage), 4)
    assert row["verification"] == "failed"
    assert row["error"] == "response_processing_failed"
    assert row["answer"] == ""


def test_token_cap_blocks_dense_input_before_model_call(local_ask, monkeypatch):
    ask, calls, _, log_dir = local_ask
    messages = [{"role": "user", "content": "1|2026-01-08|29900|375.24|90.1|\n" * 17_000}]
    monkeypatch.setattr(ai2_router, "build_messages", lambda **kw: messages)
    monkeypatch.setattr("app.ai2_screen.built_regression.fetch_built_rows_with_ids", lambda *a, **kw: ([], 0, {}, {}))

    response = ask()
    assert response.status_code == 413
    assert response.json() == {"detail": "AI2 입력 토큰 상한을 초과했습니다."}
    assert calls == []
    lines = next(log_dir.glob("ai2-questions-*.jsonl")).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["error"] == "token_limit" and row["cost_krw"] == 0
    assert row["prompt_tokens"] == estimate_tokens(messages) > 250_000

@pytest.mark.parametrize(
    "base_chars, score_chars, measured_tokens",
    [
        (39_000, 0, 15_551),         # Miado / AI2-008
        (39_000, 0, 15_555),         # Miado / AI2-009 without scores
        (39_000, 6_500, 20_520),     # Miado / AI2-009 with scores
        (49_000, 10_600, 29_221),    # Gagyeong / AI2-009 fix4
        (435_452, 0, 198_063),       # Gangnam / AI2-009 without scores
        (435_452, 124_688, 297_465), # Gangnam / AI2-009 with scores
    ],
)
def test_estimator_fallback_covers_recorded_requests_with_headroom(
    monkeypatch, base_chars, score_chars, measured_tokens
):
    # Lower-bound shapes from the six recordings, using synthetic CSV and no stored transaction details.
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    row = "17|2026-01-08|29900|375.24|90.1|"
    score_row = "17|normal|88|0.9|0.5|0.48|"
    base = (row * (base_chars // len(row) + 1))[:base_chars]
    block = (score_row * (score_chars // len(score_row) + 1))[:score_chars]
    messages = [{"role": "user", "content": base + block}]

    assert estimate_tokens(messages, transaction_view=block) >= math.ceil(measured_tokens * 1.1)


def test_multibyte_floor_covers_recorded_korean_evidence(monkeypatch):
    # Miado's locally recorded request checked against its saved baseline prompt.
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    evidence = "값" * 3_934 + "7" * (37_254 - 3_934)
    messages = [{"role": "user", "content": evidence}]

    assert estimate_tokens(messages) >= math.ceil(18_508 * 1.1)


def _jsonl_rows(log_dir):
    logs = list(log_dir.glob("ai2-questions-*.jsonl"))
    assert len(logs) == 1
    return [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]


def _stub_rows(monkeypatch):
    monkeypatch.setattr("app.ai2_screen.built_regression.fetch_built_rows_with_ids", lambda *a, **kw: ([{"row_no": 1}], 1, {1: {}}, {}))
    monkeypatch.setattr(ai2_router, "verify_answer", lambda *a, **kw: (Ai2Verification(status="pass"), set()))


def test_success_path_records_one_line_with_same_fields(local_ask, monkeypatch):
    ask, calls, usage, log_dir = local_ask
    _stub_rows(monkeypatch)

    response = ask()
    assert response.status_code == 200
    body = response.json()
    assert body["usage"]["prompt_tokens"] == 1200
    assert body["usage"]["completion_tokens"] == 43
    assert body["usage"]["estimated_krw"] == round(usage_cost_krw(usage), 4)
    assert body["usage"]["elapsed_ms"] == 21
    assert len(calls) == 1
    (row,) = _jsonl_rows(log_dir)
    assert list(row) == [
        "ts", "request_id", "question", "answer", "scope", "transaction_total", "transaction_sent",
        "image_count", "prompt_tokens", "completion_tokens", "cost_krw", "elapsed_ms", "verification", "error",
    ]
    assert row["prompt_tokens"] == 1200 and row["completion_tokens"] == 43
    assert row["cost_krw"] == round(usage_cost_krw(usage), 4)
    assert row["elapsed_ms"] == 21
    assert row["verification"] == "pass" and row["error"] is None


_MARKER = "TEST_PRIVATE_USAGE_FAILURE"


class _NonNumeric:
    def __int__(self):
        raise ValueError(_MARKER)

    def __repr__(self):
        return _MARKER


@pytest.mark.parametrize("case", ["usage_none", "usage_non_numeric", "cost_raises"])
def test_unusable_usage_after_model_call_records_zero_cost_once(local_ask, monkeypatch, case):
    ask, _, _, log_dir = local_ask
    _stub_rows(monkeypatch)
    calls = []
    usage = {
        "usage_none": None,
        "usage_non_numeric": UsageRecord(prompt_tokens=_NonNumeric(), completion_tokens="43"),
        "cost_raises": UsageRecord(prompt_tokens=1200, completion_tokens=43),
    }[case]
    monkeypatch.setattr(
        ai2_router, "call", lambda **kw: calls.append(1) or ProviderResult(usage, 21, "합성 답변 " + _MARKER)
    )
    if case == "cost_raises":
        real_cost = ai2_router.usage_cost_krw

        def fail(_usage):
            # 호출 전 추정(모델 0회)은 그대로 두고, 호출 뒤 실제 비용 계산만 실패시킨다.
            if not calls:
                return real_cost(_usage)
            raise ValueError(_MARKER)

        monkeypatch.setattr(ai2_router, "usage_cost_krw", fail)

    response = ask()
    assert response.status_code == 500
    assert response.json() == {"detail": "AI2 응답 처리에 실패했습니다."}
    assert len(calls) == 1
    (row,) = _jsonl_rows(log_dir)
    assert row["prompt_tokens"] == row["completion_tokens"] == 0
    assert row["cost_krw"] == 0
    assert row["elapsed_ms"] == 21
    assert row["verification"] == "failed"
    assert row["error"] == "usage_unavailable"
    content = next(log_dir.glob("ai2-questions-*.jsonl")).read_text(encoding="utf-8")
    assert _MARKER not in content + response.text


class _FakeResponse:
    def __init__(self, body=b"", error=None):
        self.body, self.error = body, error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        if self.error is not None:
            raise self.error
        return self.body


@pytest.mark.parametrize(
    "case, expected_error",
    [
        ("body_list", "response_parse_failed"),
        ("choices_dict", "response_parse_failed"),
        ("choices_item_list", "response_parse_failed"),
        ("connection_reset", "ConnectionResetError: " + _MARKER),
    ],
)
def test_provider_failures_after_request_record_once(local_ask, monkeypatch, case, expected_error):
    ask, _, _, log_dir = local_ask
    _stub_rows(monkeypatch)
    from app.ai2_screen import provider

    bodies = {
        "body_list": [{"usage": {"prompt_tokens": 7}}],
        "choices_dict": {"usage": {"prompt_tokens": 1200, "completion_tokens": 43}, "choices": {"x": _MARKER}},
        "choices_item_list": {"usage": {"prompt_tokens": 1200}, "choices": [[_MARKER]]},
    }
    opened = []

    def fake_urlopen(request, timeout):
        opened.append(request)
        if case == "connection_reset":
            return _FakeResponse(error=ConnectionResetError(_MARKER))
        return _FakeResponse(json.dumps(bodies[case]).encode("utf-8"))

    monkeypatch.setattr(provider, "urlopen", fake_urlopen)
    monkeypatch.setattr(ai2_router, "call", provider.call)

    response = ask()
    assert response.status_code == 502
    assert response.json() == {"detail": "AI2 모델 호출에 실패했습니다."}
    assert _MARKER not in response.text
    assert len(opened) == 1
    (row,) = _jsonl_rows(log_dir)
    assert row["error"] == expected_error
    assert row["answer"] == ""
    if case == "choices_dict":
        # 해석 가능한 사용량은 살린다.
        assert row["prompt_tokens"] == 1200 and row["completion_tokens"] == 43
        assert row["cost_krw"] == round(usage_cost_krw(UsageRecord(prompt_tokens=1200, completion_tokens=43)), 4)
    elif case == "choices_item_list":
        assert row["prompt_tokens"] == 1200 and row["completion_tokens"] == 0
    else:
        assert row["prompt_tokens"] == row["completion_tokens"] == 0
        assert row["cost_krw"] == 0


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        json.dumps({"usage": {"prompt_tokens": "many"}, "choices": [{"message": {"content": "ok"}}]}).encode(),
        json.dumps({"usage": [1, 2], "choices": [{"message": {"content": "ok"}}]}).encode(),
    ],
)
def test_provider_parse_failures_return_result_not_exception(monkeypatch, body):
    from app.ai2_screen import provider

    monkeypatch.setattr(provider, "urlopen", lambda request, timeout: _FakeResponse(body))
    result = provider.call(api_key="test-key", messages=[{"role": "user", "content": "x"}])
    assert result.error == "response_parse_failed"
    assert result.text is None
    assert result.usage == UsageRecord()


def test_provider_valid_response_unchanged(monkeypatch):
    from app.ai2_screen import provider

    body = {
        "usage": {"prompt_tokens": 1200, "completion_tokens": 43, "total_tokens": 1243,
                  "prompt_tokens_details": {"cached_tokens": 500}},
        "choices": [{"message": {"content": "답"}}],
    }
    monkeypatch.setattr(provider, "urlopen", lambda request, timeout: _FakeResponse(json.dumps(body).encode()))
    result = provider.call(api_key="test-key", messages=[{"role": "user", "content": "x"}])
    assert result.error is None
    assert result.text == "답"
    assert result.usage == UsageRecord(prompt_tokens=1200, cached_tokens=500, completion_tokens=43, total_tokens=1243)


@pytest.mark.parametrize("field", ["prompt_tokens", "cached_tokens", "completion_tokens"])
def test_negative_usage_is_unavailable(local_ask, monkeypatch, field):
    ask, _, _, log_dir = local_ask
    _stub_rows(monkeypatch)
    calls = []
    values = {"prompt_tokens": 1200, "cached_tokens": 0, "completion_tokens": 43, field: -1}
    monkeypatch.setattr(
        ai2_router, "call", lambda **kw: calls.append(1) or ProviderResult(UsageRecord(**values), 21, "합성 답변 " + _MARKER)
    )

    response = ask()
    assert response.status_code == 500
    assert response.json() == {"detail": "AI2 응답 처리에 실패했습니다."}
    assert len(calls) == 1
    (row,) = _jsonl_rows(log_dir)
    assert row["prompt_tokens"] == row["completion_tokens"] == 0
    assert row["cost_krw"] == 0
    assert row["verification"] == "failed"
    assert row["error"] == "usage_unavailable"
    assert _MARKER not in response.text


@pytest.mark.parametrize("error", [[], {}, set(), 0], ids=["list", "dict", "set", "zero"])
def test_non_string_provider_error_is_failure_in_response_and_log(local_ask, monkeypatch, error):
    ask, _, usage, log_dir = local_ask
    _stub_rows(monkeypatch)
    calls = []
    monkeypatch.setattr(
        ai2_router, "call", lambda **kw: calls.append(1) or ProviderResult(usage, 21, "합성 답변 " + _MARKER, error)
    )

    response = ask()
    assert response.status_code == 502
    assert response.json() == {"detail": "AI2 모델 호출에 실패했습니다."}
    assert _MARKER not in response.text
    assert len(calls) == 1
    (row,) = _jsonl_rows(log_dir)
    assert row["error"] == "response_processing_failed"
    assert row["prompt_tokens"] == 1200 and row["completion_tokens"] == 43
    assert row["cost_krw"] == round(usage_cost_krw(usage), 4)


def test_empty_string_provider_error_keeps_existing_behavior(local_ask, monkeypatch):
    ask, _, usage, log_dir = local_ask
    _stub_rows(monkeypatch)
    monkeypatch.setattr(ai2_router, "call", lambda **kw: ProviderResult(usage, 21, "합성 답변", ""))

    response = ask()
    assert response.status_code == 200
    (row,) = _jsonl_rows(log_dir)
    assert row["error"] == ""
    assert row["verification"] == "pass"
