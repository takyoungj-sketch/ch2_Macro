"""AI2 응답의 숫자·R² 라벨 검증(답변은 수정하지 않음)."""

from __future__ import annotations

import math
import re
from typing import Any

from .schemas import Ai2Verification, Ai2VerificationItem

_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:,\d{3})*(?:\.\d+)?%?")
_ADJ_R2 = re.compile(r"(?:조정\s*결정계수|조정\s*R\s*²|조정\s*R2|adjusted\s*R2)\D{0,20}(-?\d+(?:\.\d+)?)", re.I)
_R2 = re.compile(r"(?:결정계수|R\s*²|R2)\D{0,20}(-?\d+(?:\.\d+)?)", re.I)
_ADJ_PREFIX = re.compile(r"조정\s{0,2}$", re.I)


def _numbers(value: Any) -> list[float]:
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return [float(value)]
    if isinstance(value, dict):
        return [item for child in value.values() for item in _numbers(child)]
    if isinstance(value, list):
        return [item for child in value for item in _numbers(child)]
    return []


def _parse(raw: str) -> float:
    return float(raw.replace(",", "").rstrip("%"))


def verify_answer(
    answer: str,
    context: dict[str, Any],
    *,
    transaction_claims: set[tuple[int, int]] | None = None,
) -> Ai2Verification:
    facts = context.get("facts") if isinstance(context, dict) else {}
    values = _numbers(facts)
    claims = _NUMBER.findall(answer or "")
    transaction_claims = transaction_claims or set()
    unsupported: list[str] = []
    checked = 0
    for match in _NUMBER.finditer(answer or ""):
        raw = match.group()
        value = _parse(raw)
        tolerance = max(1e-6, abs(value) * 1e-5)
        if match.span() in transaction_claims or any(abs(value - candidate) <= tolerance for candidate in values):
            checked += 1
        else:
            unsupported.append(raw)

    items: list[Ai2VerificationItem] = []
    primary = facts.get("primary") if isinstance(facts, dict) else {}
    if isinstance(primary, dict):
        r_squared = primary.get("r_squared")
        adj_r_squared = primary.get("adj_r_squared")
        for pattern, label, expected in (
            (_ADJ_R2, "조정 R²", adj_r_squared),
            (_R2, "R²", r_squared),
        ):
            if expected is None:
                continue
            for match in pattern.finditer(answer or ""):
                if label == "R²" and _ADJ_PREFIX.search((answer or "")[:match.start()]):
                    continue
                value = _parse(match.group(1))
                other = r_squared if label == "조정 R²" else adj_r_squared
                if other is not None and abs(value - float(other)) <= max(1e-6, abs(float(other)) * 1e-5):
                    if abs(value - float(expected)) > max(1e-6, abs(float(expected)) * 1e-5):
                        items.append(
                            Ai2VerificationItem(
                                kind="r_squared_label",
                                status="warning",
                                message=f"{label} 표기가 근거의 다른 결정계수 값과 일치합니다.",
                                value=str(value),
                            )
                        )

    if unsupported:
        items.append(
            Ai2VerificationItem(
                kind="unsupported_numbers",
                status="warning",
                message="근거에 없는 숫자입니다. 직접 계산·이미지 판독·출처 없음일 수 있습니다.",
                value=", ".join(unsupported[:20]),
            )
        )
    status = "warning" if items else "pass"
    if not claims and not values:
        status = "unsupported"
    return Ai2Verification(
        status=status,
        checked_numbers=checked,
        unsupported_numbers=unsupported[:20],
        items=items,
    )

