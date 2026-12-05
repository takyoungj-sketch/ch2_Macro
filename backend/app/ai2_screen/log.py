"""AI2 질문·답변·비용 메타데이터 기록."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.ai.usage_log import usage_dir

_LOCK = threading.Lock()
_SENSITIVE = re.compile(
    r"(?:[가-힣]{2,}(?:시|군|구|읍|면|동|리)|\d{1,5}(?:-\d{1,5})?\s*(?:번지)?|"
    r"(?:건물\s*key|building_key|transaction_hash|원본\s*id)\s*[:=]\s*[A-Za-z0-9_-]+)",
    re.I,
)


def redact(value: str) -> str:
    return _SENSITIVE.sub("[식별정보 제거]", value or "")


def _path(now: datetime) -> Path:
    return usage_dir() / f"ai2-questions-{now.strftime('%Y-%m')}.jsonl"


def monthly_spend(now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    path = _path(now)
    if not path.exists():
        return 0.0
    total = 0.0
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                total += max(0.0, float(json.loads(line).get("cost_krw") or 0))
            except (ValueError, TypeError, json.JSONDecodeError):
                continue
    except OSError:
        return 0.0
    return total


def record(
    *,
    request_id: str,
    question: str,
    answer: str | None,
    context: dict[str, Any],
    row_total: int,
    row_sent: int,
    image_count: int,
    prompt_tokens: int,
    completion_tokens: int,
    cost_krw: float,
    elapsed_ms: int,
    verification: str,
    error: str | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    scope = {
        "app": context.get("app"),
        "panel": context.get("panel"),
        "purpose": context.get("purpose"),
        "region": redact(str((context.get("scope") or {}).get("region_label") or "")),
    }
    row = {
        "ts": now.isoformat(timespec="seconds"),
        "request_id": request_id,
        "question": redact(question),
        "answer": redact(answer or ""),
        "scope": scope,
        "transaction_total": row_total,
        "transaction_sent": row_sent,
        "image_count": image_count,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost_krw": round(cost_krw, 4),
        "elapsed_ms": elapsed_ms,
        "verification": verification,
        "error": error,
    }
    path = _path(now)
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        # 사용량 로그 장애가 답변 자체를 실패시키지 않도록 한다.
        return

