"""모델 능력표·용도별 설정. 네트워크를 쓰지 않는다."""

import json

from app.ai.model_caps import caps_for, chat_params, effort_for, model_for, price_of, token_usd
from app.ai.usage_log import estimate_usd
from app.config import settings
from app.platform.fieldnote_ai_prompts import _model as fieldnote_model
from app.platform.fieldnote_ai_router import build_openai_payload


def test_gpt6_uses_completion_tokens_and_drops_unknown_effort(monkeypatch):
    monkeypatch.setattr(settings, "ai_reasoning_effort", "minimal")
    body = chat_params("gpt-6-luna", effort="minimal", temperature=0.2, max_tokens=800)
    assert body["max_completion_tokens"] == 800
    assert "max_tokens" not in body
    assert "reasoning_effort" not in body
    assert "temperature" not in body
    low = chat_params("gpt-6.2-sol", effort="low", temperature=0.2, max_tokens=800)
    assert low["reasoning_effort"] == "low"
    assert "temperature" not in low


def test_temperature_only_when_the_model_allows_none():
    body = chat_params("gpt-6.1-terra", effort="none", temperature=0.2, max_tokens=100)
    assert body["reasoning_effort"] == "none"
    assert body["temperature"] == 0.2
    blocked = chat_params("gpt-6.2-astra", effort="none", temperature=0.2, max_tokens=100)
    assert "reasoning_effort" not in blocked
    assert "temperature" not in blocked


def test_unknown_model_uses_completion_tokens_without_sampling_params():
    body = chat_params("chat-latest", effort="low", temperature=0.2, max_tokens=50)
    assert body == {"max_completion_tokens": 50}
    assert "temperature" not in body and "reasoning_effort" not in body
    assert chat_params("gpt-4o-mini", effort="low", temperature=0.2, max_tokens=50)["max_tokens"] == 50
    assert price_of("future-model") is None
    assert token_usd("future-model", prompt_tokens=10, completion_tokens=10) is None


def test_caps_and_prices_can_be_overridden_without_code(monkeypatch):
    monkeypatch.setattr(settings, "ai_model_caps_override", json.dumps({
        "future-model": {
            "token_param": "max_completion_tokens",
            "efforts": ["low"],
            "temperature": "never",
            "vision": True,
        }
    }))
    monkeypatch.setattr(settings, "ai_model_prices_override", json.dumps({
        "future-model": {"standard": {"input": 3, "cached_input": 0.3, "output": 9},
                         "batch": {"input": 1.5, "cached_input": 0.15, "output": 4.5}}
    }))
    caps = caps_for("future-model-2026")
    assert caps.token_param == "max_completion_tokens" and caps.vision is True
    assert price_of("future-model", "batch").output == 4.5
    assert token_usd("future-model", prompt_tokens=1_000_000, completion_tokens=0, cached_tokens=0) == 3


def test_purpose_settings_fall_back_to_the_global_model(monkeypatch):
    monkeypatch.setattr(settings, "openai_model", "gpt-5-mini")
    monkeypatch.setattr(settings, "openai_model_macro_chat", "")
    monkeypatch.setattr(settings, "openai_model_fieldnote_vision", "gpt-6.1-terra")
    monkeypatch.setattr(settings, "ai_reasoning_effort", "low")
    monkeypatch.setattr(settings, "ai_reasoning_effort_macro_chat", "")
    monkeypatch.setattr(settings, "ai_reasoning_effort_fieldnote_vision", "medium")
    assert model_for("macro_chat") == "gpt-5-mini"
    assert fieldnote_model() == "gpt-6.1-terra"
    assert effort_for("fieldnote_vision") == "medium"
    payload = build_openai_payload("gpt-6.1-terra", [], temperature=0.15, max_tokens=400, response_format=None)
    assert payload["reasoning_effort"] == "medium"
    assert "temperature" not in payload


def test_non_numeric_price_override_skips_that_tier_only(monkeypatch, caplog):
    monkeypatch.setattr(settings, "ai_model_prices_override", json.dumps({
        "future-model": {
            "standard": {"input": "not-a-number", "output": 1},
            "batch": {"input": 1, "cached_input": 0.1, "output": 2},
        },
        "gpt-5-mini": {"standard": {"input": "nope", "output": 1}},
    }))
    with caplog.at_level("WARNING"):
        assert price_of("future-model", "standard") is None
        assert price_of("future-model", "batch").output == 2
        kept = estimate_usd(model="gpt-5-mini", prompt_tokens=1_000_000, completion_tokens=0)
    assert kept == 0.25
    assert "건너뜁니다" in caplog.text


def test_cached_input_is_cheaper_on_the_standard_rate():
    full = estimate_usd(model="gpt-5-mini", prompt_tokens=1000, completion_tokens=100, cached_tokens=0)
    cached = estimate_usd(model="gpt-5-mini", prompt_tokens=1000, completion_tokens=100, cached_tokens=500)
    assert cached < full
    assert price_of("gpt-6.1-terra", "batch").input == 0.5
    assert price_of("gpt-6.2-sol", "flex") is None
