"""AI2 응답의 숫자·R² 라벨 검증(답변은 수정하지 않음)."""

from __future__ import annotations

from decimal import Decimal
import math
import re
from typing import Any

from .claims import SIGNED_NUMBER, answer_groups, claims_in, linked_rows, matching_rows, parse_number, row_values
from .prompt import sanitize_context_for_model
from .schemas import Ai2NumberSpan, Ai2Verification, Ai2VerificationItem

_ADJ_R2 = re.compile(rf"(?:조정\s*결정계수|조정\s*R\s*²|조정\s*R2|adjusted\s*R2)\D{{0,20}}?({SIGNED_NUMBER})", re.I)
_R2 = re.compile(rf"(?:결정계수|R\s*²|R2)\D{{0,20}}?({SIGNED_NUMBER})", re.I)
_ADJ_PREFIX = re.compile(r"조정\s{0,2}$", re.I)
_MATH_NUMBER_MARKUP = re.compile(r"\{,\}|\\[,;!]|(?<!\w)R\^(?:\{2\}|2(?!\d))")


def _normalize_math_numbers(answer: str) -> tuple[str, list[int] | None]:
    """Map each character used for verification back to its index in the answer."""
    if not _MATH_NUMBER_MARKUP.search(answer):
        return answer, None
    parts: list[str] = []
    source: list[int] = []
    cursor = 0
    for match in _MATH_NUMBER_MARKUP.finditer(answer):
        start, end = match.span()
        parts.append(answer[cursor:start])
        source.extend(range(cursor, start))
        if match[0] == "{,}":
            parts.append(",")
            source.append(start + 1)
        elif match[0].startswith("R"):
            parts.append("R²")
            source.extend((start, end - 1))
        elif not (start > 0 and end < len(answer) and answer[end].isdigit()
                  and (answer[start - 1].isdigit() or answer[start - 1] in "-−–")):
            parts.append(" ")
            source.append(start)
        cursor = end
    parts.append(answer[cursor:])
    source.extend(range(cursor, len(answer)))
    return "".join(parts), source


def _numbers(value: Any) -> list[float]:
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return [float(value)]
    if isinstance(value, str) and re.fullmatch(SIGNED_NUMBER, value.strip()):
        number = parse_number(value.strip())
        return [number] if math.isfinite(number) else []
    if isinstance(value, dict):
        return [item for child in value.values() for item in _numbers(child)]
    if isinstance(value, list):
        return [item for child in value for item in _numbers(child)]
    return []


def verify_answer(
    answer: str,
    context: dict[str, Any],
    *,
    rows: dict[int, dict] | None = None,
) -> tuple[Ai2Verification, set[int]]:
    facts = context.get("facts", {})
    values = _numbers(facts)
    model_facts = sanitize_context_for_model(context).get("facts")
    model_primary = model_facts.get("primary") if isinstance(model_facts, dict) else None
    warning = model_primary.get("warning") if isinstance(model_primary, dict) else None
    warning_claims = claims_in(warning) if isinstance(warning, str) else []
    scope = context.get("scope") or {}
    period = scope.get("period") or {}
    year_bounds = _numbers([period.get("contract_year_from"), period.get("contract_year_to")])
    as_of = period.get("as_of_month") or scope.get("as_of_month")
    if isinstance(as_of, str) and re.match(r"20\d{2}-", as_of):
        year_bounds.append(int(as_of[:4]))
    lookup = rows or {}
    row_numbers: set[int] = set()
    matched_rows: set[int] = set()
    unsupported: list[str] = []
    checked = 0
    spans: list[Ai2NumberSpan] = []
    items: list[Ai2VerificationItem] = []
    offsets = [0]
    for character in answer:
        offsets.append(offsets[-1] + (2 if ord(character) > 0xffff else 1))

    normalized, source = _normalize_math_numbers(answer)
    for group in answer_groups(normalized):
        linked = linked_rows(group, lookup)
        anchored = any(claim.kind in ("date", "row") for claim in group)
        row_numbers.update(linked)
        for claim in group:
            if claim.kind in ("date", "row"):
                continue
            start = source[claim.start] if source is not None else claim.start
            end = source[claim.end - 1] + 1 if source is not None else claim.end
            raw = answer[start:end]
            detail = None
            candidates = linked if anchored else lookup
            matches = matching_rows(claim, candidates)
            evidence_values = year_bounds if claim.kind == "year" else values
            if (not claim.fields or not anchored) and (
                any(claim.matches(candidate) for candidate in evidence_values)
                or any(claim.kind == item.kind and claim.matches(item.value) for item in warning_claims)
            ):
                kind = "evidence_match"
                checked += 1
            elif matches:
                checked += 1
                if linked or len(matches) == 1:
                    matched_rows.update(matches)
                kind = "row_match"
            elif linked and claim.kind in ("price", "area", "unit_price"):
                expected = {
                    str(number): evidence for number, row in linked.items()
                    if (evidence := row_values(claim, row))
                }
                if expected:
                    kind = "row_mismatch"
                    labels = {
                        "price": ("금액", "만원"), "gross_area": ("연면적", "㎡"),
                        "land_area": ("대지면적", "㎡"), "unit_price_gross": ("연면적 기준 단가", "만원/㎡"),
                        "unit_price_land": ("대지면적 기준 단가", "만원/㎡"),
                    }
                    detail = " · ".join(
                        f"{number}번 " + ", ".join(f"{labels[field][0]} {Decimal(str(value)).normalize():,f}{labels[field][1]}"
                                                  for field, value in fields.items())
                        for number, fields in expected.items()
                    )
                    items.append(Ai2VerificationItem(
                        kind="row_mismatch", status="warning", value=raw,
                        message=f"답의 {raw}와 거래 행 값이 다릅니다. {detail}.",
                        row_numbers=[int(number) for number in expected],
                        answer_value=claim.value, row_values=expected,
                    ))
                else:
                    kind = "unsupported"
            else:
                kind = "unsupported"
            if kind == "unsupported":
                unsupported.append(raw)
            spans.append(Ai2NumberSpan(
                start=offsets[start], end=offsets[end], kind=kind, detail=detail,
            ))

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
            for match in pattern.finditer(normalized):
                if label == "R²" and _ADJ_PREFIX.search(normalized[:match.start()]):
                    continue
                value = parse_number(match.group(1))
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
    if not spans and not values:
        status = "unsupported"
    return Ai2Verification(
        status=status,
        checked_numbers=checked,
        transaction_matches=len(matched_rows),
        number_spans=spans,
        unsupported_numbers=unsupported[:20],
        items=items,
    ), row_numbers
