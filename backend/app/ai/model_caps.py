"""모델 능력·단가.

능력은 2026-11-30 Chat Completions 실측을 기준으로 한다.
공식 모델 문서가 ``max``를 적은 모델도, 같은 날 API가 거절한 값은 표에 넣지 않는다.
단가는 https://developers.openai.com/api/docs/pricing 의 short context(272K 이하)다.
조회일 2026-11-30. 대화 원가는 standard. batch·flex는 할인 참고 단가다.
표에 없는 모델은 AI_MODEL_CAPS_OVERRIDE, AI_MODEL_PRICES_OVERRIDE(JSON)로 덮어쓴다.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from app.config import settings

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Caps:
    token_param: str
    efforts: tuple[str, ...]
    #: always | never | effort_none. effort_none은 강도가 none일 때만 temperature를 보낸다.
    temperature: str
    vision: bool


@dataclass(frozen=True)
class Price:
    input: float
    cached_input: float | None
    output: float


# 접두어가 긴 항목이 우선한다. gpt-6 공통값은 실측에서 겹친 강도만 둔다.
_CAPS: dict[str, Caps] = {
    "gpt-6.2-astra": Caps("max_completion_tokens", ("low", "medium", "high", "xhigh"), "never", True),
    "gpt-6.2-sol": Caps("max_completion_tokens", ("low", "medium", "high", "xhigh"), "never", True),
    "gpt-6.1-sol": Caps("max_completion_tokens", ("low", "medium", "high", "xhigh"), "never", True),
    "gpt-6.1-terra": Caps("max_completion_tokens", ("none", "low", "medium", "high", "xhigh"), "effort_none", True),
    "gpt-6-luna": Caps("max_completion_tokens", ("none", "low", "medium", "high", "xhigh"), "effort_none", True),
    "gpt-6-sol": Caps("max_completion_tokens", ("low", "medium", "high", "xhigh"), "never", True),
    "gpt-6": Caps("max_completion_tokens", ("low", "medium", "high", "xhigh"), "never", True),
    "gpt-5": Caps("max_completion_tokens", ("minimal", "low", "medium", "high"), "never", True),
    "gpt-4o": Caps("max_tokens", (), "always", True),
    "gpt-4.1": Caps("max_tokens", (), "always", True),
    "o1": Caps("max_completion_tokens", ("low", "medium", "high"), "always", False),
    "o3": Caps("max_completion_tokens", ("low", "medium", "high"), "always", True),
    "o4": Caps("max_completion_tokens", ("low", "medium", "high"), "always", False),
}

# USD / 1M tokens. 없는 할인은 키를 두지 않는다.
_PRICES: dict[str, dict[str, Price]] = {
    "gpt-6.2-astra": {
        "standard": Price(8.00, 0.40, 40.00),
        "batch": Price(4.00, 0.20, 20.00),
    },
    "gpt-6.2-sol": {
        "standard": Price(2.00, 0.10, 10.00),
        "batch": Price(1.00, 0.05, 5.00),
    },
    "gpt-6.1-sol": {
        "standard": Price(2.00, 0.10, 10.00),
        "batch": Price(1.00, 0.05, 5.00),
        "flex": Price(1.00, 0.05, 5.00),
    },
    "gpt-6.1-terra": {
        "standard": Price(1.00, 0.05, 5.00),
        "batch": Price(0.50, 0.025, 2.50),
        "flex": Price(0.50, 0.025, 2.50),
    },
    "gpt-6-luna": {
        "standard": Price(0.10, 0.01, 0.50),
        "batch": Price(0.05, 0.005, 0.25),
        "flex": Price(0.05, 0.005, 0.25),
    },
    "gpt-6-sol": {
        "standard": Price(2.00, 0.20, 10.00),
        "batch": Price(1.00, 0.10, 5.00),
        "flex": Price(1.00, 0.10, 5.00),
    },
    "gpt-5.4-mini": {
        "standard": Price(0.75, 0.075, 4.50),
        "batch": Price(0.375, 0.0375, 2.25),
        "flex": Price(0.375, 0.0375, 2.25),
    },
    "gpt-5-mini": {
        "standard": Price(0.25, 0.025, 2.00),
        "batch": Price(0.125, 0.0125, 1.00),
        "flex": Price(0.125, 0.0125, 1.00),
    },
    "gpt-4o-mini": {
        "standard": Price(0.15, 0.075, 0.60),
        "batch": Price(0.075, None, 0.30),
    },
    "gpt-4o": {
        "standard": Price(2.50, 1.25, 10.00),
        "batch": Price(1.25, None, 5.00),
    },
    "o3": {
        "standard": Price(2.00, 0.50, 8.00),
        "batch": Price(1.00, None, 4.00),
        "flex": Price(1.00, 0.25, 4.00),
    },
}


def _json_object(raw: str) -> dict:
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        _LOG.warning("AI model override JSON is invalid")
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _match(table: dict, model: str):
    name = (model or "").lower()
    found = None
    length = -1
    for prefix, value in table.items():
        if name.startswith(prefix) and len(prefix) > length:
            found = value
            length = len(prefix)
    return found


def _caps_table() -> dict[str, Caps]:
    table = dict(_CAPS)
    for prefix, spec in _json_object(getattr(settings, "ai_model_caps_override", "")).items():
        if not isinstance(prefix, str) or not isinstance(spec, dict):
            continue
        key = prefix.lower()
        base = table.get(key) or Caps("max_completion_tokens", (), "never", False)
        efforts = spec.get("efforts", spec.get("reasoning_efforts", base.efforts))
        table[key] = Caps(
            token_param=str(spec.get("token_param", base.token_param)),
            efforts=tuple(str(item).lower() for item in efforts),
            temperature=str(spec.get("temperature", base.temperature)),
            vision=bool(spec.get("vision", base.vision)),
        )
    return table


def _number(value) -> float:
    if isinstance(value, bool) or isinstance(value, (list, dict)):
        raise TypeError
    if isinstance(value, str):
        value = value.strip()
        if not value:
            raise ValueError
    return float(value)


def _price(spec: dict) -> Price | None:
    if not isinstance(spec, dict) or "input" not in spec or "output" not in spec:
        return None
    cached = spec.get("cached_input", spec.get("cached"))
    try:
        return Price(
            _number(spec["input"]),
            None if cached is None else _number(cached),
            _number(spec["output"]),
        )
    except (TypeError, ValueError):
        _LOG.warning("AI_MODEL_PRICES_OVERRIDE 숫자가 아닌 값은 그 구간만 건너뜁니다")
        return None


def _price_table() -> dict[str, dict[str, Price]]:
    table = {key: dict(value) for key, value in _PRICES.items()}
    for prefix, spec in _json_object(getattr(settings, "ai_model_prices_override", "")).items():
        if not isinstance(prefix, str) or not isinstance(spec, dict):
            continue
        key = prefix.lower()
        rows = dict(table.get(key) or {})
        for tier, item in spec.items():
            parsed = _price(item)
            if parsed is not None:
                rows[str(tier)] = parsed
        if rows:
            table[key] = rows
    return table


def caps_for(model: str) -> Caps:
    # 표 밖은 최신 호출 형태다. max_tokens·temperature가 필요한 모델은 표에 둔다.
    return _match(_caps_table(), model) or Caps("max_completion_tokens", (), "never", False)


def price_of(model: str, tier: str = "standard") -> Price | None:
    rows = _match(_price_table(), model)
    if not rows:
        return None
    return rows.get(tier)


def model_for(purpose: str) -> str:
    field = {
        "macro_chat": "openai_model_macro_chat",
        "macro_explain": "openai_model_macro_explain",
        "fieldnote_vision": "openai_model_fieldnote_vision",
    }.get(purpose, "")
    specific = (getattr(settings, field, "") or "").strip() if field else ""
    return specific or (settings.openai_model or "gpt-4o-mini").strip() or "gpt-4o-mini"


def effort_for(purpose: str) -> str:
    field = {
        "macro_chat": "ai_reasoning_effort_macro_chat",
        "macro_explain": "ai_reasoning_effort_macro_explain",
        "fieldnote_vision": "ai_reasoning_effort_fieldnote_vision",
    }.get(purpose, "")
    specific = (getattr(settings, field, "") or "").strip() if field else ""
    return (specific or (settings.ai_reasoning_effort or "").strip()).lower()


def chat_params(model: str, *, effort: str, temperature: float | None, max_tokens: int) -> dict:
    """이 모델이 받는 파라미터만 돌려준다. 표에 없는 강도는 보내지 않는다."""
    caps = caps_for(model)
    body: dict = {caps.token_param: max_tokens}
    chosen = (effort or "").strip().lower()
    if caps.efforts and chosen in caps.efforts:
        body["reasoning_effort"] = chosen
    allow_temp = caps.temperature == "always" or (caps.temperature == "effort_none" and chosen == "none")
    if allow_temp and temperature is not None:
        body["temperature"] = temperature
    return body


def token_usd(model: str, *, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0, tier: str = "standard") -> float | None:
    row = price_of(model, tier)
    if row is None:
        return None
    prompt = max(0, int(prompt_tokens))
    cached = min(max(0, int(cached_tokens)), prompt)
    cached_rate = row.input if row.cached_input is None else row.cached_input
    return (
        (prompt - cached) / 1_000_000.0 * row.input
        + cached / 1_000_000.0 * cached_rate
        + max(0, int(completion_tokens)) / 1_000_000.0 * row.output
    )
