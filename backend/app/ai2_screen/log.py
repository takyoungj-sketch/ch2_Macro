"""AI2 질문·답변·비용 메타데이터 기록."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.ai.usage_log import usage_dir

_LOCK = threading.Lock()
_PARCEL = re.compile(r"(?<!\d)(?:산\s*\d{1,5}(?:-\d{1,5})?|\d{1,5}(?:-\d{1,5})?\s*번지)(?!\d)")
_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)(?<![\w])(?:display_address|address|주소|지번|소재지|addr[1-5]|lot_number|lot|"
    r"road_name|road|transaction_id|transaction_hash|building_key|"
    r"buyer(?:_type)?|seller(?:_type)?|recovered_[a-z0-9_]*|id|hash)"
    r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)"
)


def redact(value: str, sensitive_values: Iterable[str] = ()) -> str:
    result = _SENSITIVE_ASSIGNMENT.sub("[민감정보 제거]", value or "")
    result = _PARCEL.sub("[지번 제거]", result)
    for sensitive in sorted(
        {str(item) for item in sensitive_values if item not in (None, "")},
        key=len,
        reverse=True,
    ):
        result = result.replace(sensitive, "[소재지 제거]")
    return result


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
    sensitive_values: Iterable[str] = (),
    blocked_rules: Iterable[str] = (),
) -> None:
    now = datetime.now(timezone.utc)
    sensitive_values = tuple(sensitive_values)
    scope = {
        "app": context.get("app"),
        "panel": context.get("panel"),
        "purpose": context.get("purpose"),
        "region": redact(
            str((context.get("scope") or {}).get("region_label") or ""),
            sensitive_values,
        ),
    }
    row = {
        "ts": now.isoformat(timespec="seconds"),
        "request_id": request_id,
        "question": redact(question, sensitive_values),
        "answer": redact(answer or "", sensitive_values),
        "scope": scope,
        "transaction_total": row_total,
        "transaction_sent": row_sent,
        "image_count": image_count,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost_krw": round(cost_krw, 4),
        "elapsed_ms": elapsed_ms,
        "verification": verification,
        "error": redact(error or "", sensitive_values) if error else error,
    }
    if blocked_rules:
        # 최종 비식별 검사에 걸린 규칙 이름만. 걸린 글과 위치는 남기지 않는다.
        row["blocked_rules"] = list(blocked_rules)
    path = _path(now)
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        # 사용량 로그 장애가 답변 자체를 실패시키지 않도록 한다.
        return

