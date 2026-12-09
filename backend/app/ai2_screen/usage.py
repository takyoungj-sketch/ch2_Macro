"""AI2 사용량·비용 계산."""

from __future__ import annotations

import json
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


def estimate_tokens(messages: list[dict[str, Any]], *, transaction_view: str | None = None) -> int:
    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    # The score table is denser than the rest of the request in recorded inputs.
    # Count its escaped contents separately, then keep a floor for multibyte text.
    block = json.dumps(transaction_view, ensure_ascii=False)[1:-1] if transaction_view else ""
    base_chars = len(encoded) - len(block)
    base_bytes = len(encoded.encode("utf-8")) - len(block.encode("utf-8"))
    base_floor = max((53 * base_chars + 99) // 100, (23 * base_bytes + 49) // 50)
    block_floor = (9 * len(block) + 9) // 10
    conservative = base_floor + block_floor
    try:
        import tiktoken
    except ImportError:
        return conservative
    return max(conservative, len(tiktoken.get_encoding("o200k_base").encode_ordinary(encoded)))

