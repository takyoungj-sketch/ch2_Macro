"""AI2 단일 Chat Completions 호출기."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.ai.model_caps import chat_params
from .usage import UsageRecord


MODEL = "gpt-6-luna"
_PARSE_FAILED = "response_parse_failed"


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
            raw = response.read()
    except HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except (OSError, HTTPException):
            detail = ""
        return ProviderResult(UsageRecord(), _elapsed(started), None, f"HTTP {exc.code}: {detail}")
    except (URLError, OSError, HTTPException) as exc:
        # URLError·TimeoutError·ConnectionResetError·RemoteDisconnected·IncompleteRead 등 연결·읽기 실패.
        return ProviderResult(UsageRecord(), _elapsed(started), None, type(exc).__name__ + ": " + str(exc)[:300])
    # 응답을 받은 뒤의 해석 실패는 예외 대신 결과로 돌려준다(비용이 이미 나갔을 수 있으므로).
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ProviderResult(UsageRecord(), _elapsed(started), None, _PARSE_FAILED)
    try:
        usage = UsageRecord.from_api(data.get("usage"))
    except Exception:
        usage = None
    try:
        choices = data.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") if choices else None
        text = str(content) if content is not None else None
    except Exception:
        return ProviderResult(usage or UsageRecord(), _elapsed(started), None, _PARSE_FAILED)
    if usage is None:
        return ProviderResult(UsageRecord(), _elapsed(started), None, _PARSE_FAILED)
    return ProviderResult(usage, _elapsed(started), text)


def _elapsed(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)

