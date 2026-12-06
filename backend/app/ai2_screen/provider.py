"""AI2 단일 Chat Completions 호출기."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.ai.model_caps import chat_params
from .usage import UsageRecord


MODEL = "gpt-6-luna"


@dataclass(frozen=True)
class ProviderResult:
    usage: UsageRecord
    elapsed_ms: int
    text: str | None
    error: str | None = None


def call(
    *,
    api_key: str,
    messages: list[dict],
    max_output_tokens: int = 2_000,
    timeout: float = 180.0,
) -> ProviderResult:
    body = {
        "model": MODEL,
        "messages": messages,
        **chat_params(MODEL, effort="none", temperature=None, max_tokens=max_output_tokens),
    }
    request = Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        return ProviderResult(UsageRecord(), _elapsed(started), None, f"HTTP {exc.code}: {detail}")
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        return ProviderResult(UsageRecord(), _elapsed(started), None, type(exc).__name__ + ": " + str(exc)[:300])
    usage = UsageRecord.from_api(data.get("usage"))
    choices = data.get("choices") or []
    content = (choices[0].get("message") or {}).get("content") if choices else None
    return ProviderResult(usage, _elapsed(started), str(content) if content is not None else None)


def _elapsed(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)

