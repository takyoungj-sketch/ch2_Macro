"""모든 화면이 같이 쓰는 모델 입력 공통부: 화면 근거 비식별화와 message 조립."""

from __future__ import annotations

import base64
import re
from typing import Any, Callable


_MODEL_CONTEXT_KEYS = ("app", "panel", "purpose", "scope", "facts", "explain")
_FORBIDDEN_CONTEXT_KEY = re.compile(
    r"(?i)(?:address|주소|지번|소재지|addr[1-5]|display_address|lot|parcel|road|"
    r"(^|_)id$|(^|_)hash$|transaction_id|transaction_hash|building_key|"
    r"buyer|seller|^recovered_|^points$|^latitude$|^longitude$|"
    r"^code$|(?:^|_)region_codes?$|^region_addrs$|signature)"
)
_PARCEL_VALUE = re.compile(
    r"(?<!\d)(?:산\s*\d+(?:-\d+)?|\d{1,5}(?:-\d{1,5})?\s*번지)(?!\d)"
)
_DROP = object()


def _sanitize_model_value(value: Any, key: str | None = None) -> Any:
    if key and _FORBIDDEN_CONTEXT_KEY.search(key):
        return _DROP
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for child_key, child_value in value.items():
            sanitized = _sanitize_model_value(child_value, str(child_key))
            if sanitized is not _DROP:
                result[str(child_key)] = sanitized
        return result
    if isinstance(value, list):
        return [
            sanitized
            for item in value
            if (sanitized := _sanitize_model_value(item)) is not _DROP
        ]
    if isinstance(value, str):
        return _PARCEL_VALUE.sub("[지번 제거]", value)
    return value


def sanitize_context(
    context: dict[str, Any],
    *,
    scope_keys: tuple[str, ...],
    fact_keys: tuple[str, ...],
    explain_keys: tuple[str, ...] = (),
    project_facts: Callable[[dict[str, Any]], dict[str, Any]] = dict,
) -> dict[str, Any]:
    """모델에 보낼 화면 근거를 어댑터가 준 허용 키와 비식별 값으로 새로 만든다.

    허용 키의 순서가 결과의 키 순서가 된다.
    """
    if not isinstance(context, dict):
        return {}
    result: dict[str, Any] = {}
    for key in _MODEL_CONTEXT_KEYS:
        if key not in context:
            continue
        value = context[key]
        if key == "scope" and isinstance(value, dict):
            value = {child_key: value[child_key] for child_key in scope_keys if child_key in value}
        elif key == "facts" and isinstance(value, dict):
            value = project_facts({child_key: value[child_key] for child_key in fact_keys if child_key in value})
        elif key == "explain" and isinstance(value, dict):
            value = {child_key: value[child_key] for child_key in explain_keys if child_key in value}
        sanitized = _sanitize_model_value(value, key)
        if sanitized is not _DROP:
            result[key] = sanitized
    return result


def scrub_text(value: str) -> str:
    """글 하나에서 지번 표기를 지운다."""
    return _PARCEL_VALUE.sub("[지번 제거]", value)


def build_messages(
    *,
    system_prompt: str,
    evidence: str,
    question_label: str,
    question: str,
    images: list[tuple[str, bytes]],
) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [{"type": "text", "text": evidence}]
    for mime, data in images:
        encoded = base64.b64encode(data).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}", "detail": "high"},
            }
        )
    content.append({"type": "text", "text": question_label + question})
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": content}]
