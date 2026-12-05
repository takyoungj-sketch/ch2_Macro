"""AI2 사용량·비용 계산."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.ai.model_caps import price_of


@dataclass
class UsageRecord:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_api(cls, usage: dict[str, Any] | None) -> "UsageRecord":
        usage = usage or {}
        details = usage.get("prompt_tokens_details") or {}
        return cls(
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            cached_tokens=int(details.get("cached_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            total_tokens=int(usage.get("total_tokens") or 0),
        )


def usage_cost_krw(usage: UsageRecord, *, usd_krw: float = 1_400.0) -> float:
    price = price_of("gpt-6-luna")
    if price is None:
        raise ValueError("AI2 모델 가격표가 없습니다.")
    prompt = max(0, usage.prompt_tokens)
    cached = min(prompt, max(0, usage.cached_tokens))
    cached_rate = price.input if price.cached_input is None else price.cached_input
    usd = (
        (prompt - cached) / 1_000_000 * price.input
        + cached / 1_000_000 * cached_rate
        + max(0, usage.completion_tokens) / 1_000_000 * price.output
    )
    return usd * usd_krw


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    import json

    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    try:
        import tiktoken

        return len(tiktoken.get_encoding("o200k_base").encode(encoded))
    except ImportError:
        return max(1, len(encoded) // 4)

