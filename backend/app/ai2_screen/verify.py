"""AI2 응답의 숫자·R² 라벨 검증(답변은 수정하지 않음)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import math
import re
from typing import Any

from .claims import (
    SIGNED_NUMBER, answer_groups, claims_in, date_key, linked_rows, matching_rows, parse_number, row_values,
)
from .schemas import Ai2NumberSpan, Ai2Verification, Ai2VerificationItem, AnswerEvidence
from .screen_facts import sanitize_context_for_model

_ADJ_R2 = re.compile(rf"(?:조정\s*결정계수|조정\s*R\s*²|조정\s*R2|adjusted\s*R2)\D{{0,20}}?({SIGNED_NUMBER})", re.I)
_R2 = re.compile(rf"(?:결정계수|R\s*²|R2)\D{{0,20}}?({SIGNED_NUMBER})", re.I)
_ADJ_PREFIX = re.compile(r"조정\s{0,2}$", re.I)
_MATH_NUMBER_MARKUP = re.compile(r"\{,\}|\\[,;!]|(?<!\w)R\^(?:\{2\}|2(?!\d))|[-−–][ \t]+(?=\d)")
_SPACED_MINUS = re.compile(r"[-−–][ \t]+")
_MATH_BLOCK = re.compile(r"\\\[.*?\\\]|\\\(.*?\\\)|\$\$.*?\$\$|(?<![\\$])\$(?![$\s])[^$\r\n]+\$", re.S)
_UNARY_PREFIX = re.compile(r"(?:[=(+]|\\[\[(]|\$\$?)[ \t&{}]*$")
_COEFFICIENT_TAIL = re.compile(rf"{SIGNED_NUMBER}[ \t]*(?:[×*(]|\\(?:cdot|times|,)|[ID](?:\(|_))")
# 단위 없이 적은 네 자리 연도("2021", "2021은")는 "2021년"과 같게 본다. 뒤에 단위가 오면 연도로 보지 않는다.
_YEAR_TAIL = re.compile(
    r"(?:은|는|이|가|을|를|과|와|도|의|에|에는|에서|부터|까지)?(?![\w%㎡²]|[.,]\d)"
    r"(?!\s*(?:%|㎡|[A-Za-z]|[천만억]|건|개|원|세대|호|명|층|번|배|점|평|곳|동|필지|가구|위|일|월))"
)
_BINARY_PREFIX = re.compile(r"(?:\d(?:[ \t]*(?:억|만원|원|㎡|%))?|[)\]])[ \t]*$")


# 답의 마크다운 표: 「순위」 열의 정수는 순서를 세는 글자, 「행 번호」 열의 정수는 행 참조다.
_RANK_HEADERS = frozenset({"순위"})
_ROW_HEADERS = frozenset({"행 번호", "행번호", "row_no"})
_TABLE_SEPARATOR = re.compile(r"[ \t]*\|?(?:[ \t]*:?-+:?[ \t]*\|)+(?:[ \t]*:?-+:?[ \t]*)?")
_TABLE_INTEGER = re.compile(r"([ \t*]*)(\d{1,5})(위?)[ \t*]*")
# 본문의 「row 92」「row_no 92」「행 번호 92」는 「92번」과 같은 행 참조다.
_ROW_WORD = re.compile(r"(?<![\w])(row_no|row|행[ \t]*번호)([ \t]*:?[ \t]*)(\d{1,5})(?![\d,.]\d|\d|-\d)", re.I)
_TABLE_COUNT = re.compile(r"(?<![\d.,])(\d{1,5})\s*건")


def _cells(line: str) -> list[tuple[int, int]]:
    """표 한 줄의 칸 위치(줄 안의 시작·끝). 줄 앞뒤의 바깥 막대 밖은 칸이 아니다."""
    edges = [-1, *(index for index, character in enumerate(line) if character == "|"), len(line)]
    cells = [(left + 1, right) for left, right in zip(edges, edges[1:])]
    if cells and not line[:cells[0][1]].strip():
        cells = cells[1:]
    if cells and not line[cells[-1][0]:].strip():
        cells = cells[:-1]
    return cells


def _read_tables(text: str, rows: dict[int, dict]) -> tuple[str, set[int]]:
    """답의 표를 읽어 순위 칸은 지우고, 있는 행 번호 칸은 「#N」 행 참조로 바꾼다(글자 수는 그대로).

    함께 돌려주는 위치는 표 바로 앞 문단에서 그 표의 본문 행 수와 같은 「N건」의 시작 위치다.
    """
    chars = list(text)
    starts, position = [], 0
    lines = text.split("\n")
    for line in lines:
        starts.append(position)
        position += len(line) + 1
    counts: set[int] = set()
    index = 0
    while index + 1 < len(lines):
        header, separator = lines[index], lines[index + 1]
        if "|" not in header or not _TABLE_SEPARATOR.fullmatch(separator):
            index += 1
            continue
        names = [header[a:b].strip().strip("*").strip() for a, b in _cells(header)]
        body = index + 2
        while body < len(lines) and "|" in lines[body] and lines[body].strip():
            body += 1
        # 순위는 1부터 서버 표의 최대 길이(20)나 이 표의 행 수까지만 순서를 세는 글자로 본다.
        last_rank = max(20, body - index - 2)
        for line_no in range(index + 2, body):
            line = lines[line_no]
            cells = _cells(line)
            if len(cells) != len(names):
                continue  # 칸이 밀린 줄은 어느 열인지 알 수 없어 숫자를 그대로 대조한다.
            for name, (a, b) in zip(names, cells):
                found = _TABLE_INTEGER.fullmatch(line, a, b)
                if found is None:
                    continue
                at = starts[line_no] + found.start(2)
                if name in _RANK_HEADERS and 1 <= int(found[2]) <= last_rank:
                    chars[at:at + len(found[2]) + len(found[3])] = " " * (len(found[2]) + len(found[3]))
                elif name.lower() in _ROW_HEADERS and int(found[2]) in rows and found[1]:
                    chars[at - 1] = "#"  # 숫자 앞 칸 안의 공백·별표 한 글자. 없는 번호는 숫자로 남아 대조된다.
        # 표 바로 앞 문단(빈 줄 사이에 낀 줄들)의 건수
        above = index - 1
        while above >= 0 and not lines[above].strip():
            above -= 1
        first = above
        while first - 1 >= 0 and lines[first - 1].strip() and "|" not in lines[first - 1]:
            first -= 1
        if above >= 0 and "|" not in lines[above]:
            for line_no in range(first, above + 1):
                for found in _TABLE_COUNT.finditer(lines[line_no]):
                    if int(found[1]) == body - index - 2:
                        counts.add(starts[line_no] + found.start(1))
        index = body
    text = "".join(chars)

    def row_word(found: re.Match) -> str:
        if int(found[3]) not in rows:
            return found[0]
        return "행" + " " * (len(found[1]) - 1 + len(found[2])) + found[3]

    return _ROW_WORD.sub(row_word, text), counts


def _unary_minus(answer: str, start: int, end: int, math_blocks: list[re.Match]) -> bool:
    line_before = answer[answer.rfind("\n", 0, start) + 1:start]
    if _UNARY_PREFIX.search(line_before):
        return True
    if line_before.strip(" \t&"):
        return False
    return (any(block.start() < start < block.end() for block in math_blocks)
            or _COEFFICIENT_TAIL.match(answer, end) is not None)


def _without_category_labels(answer: str, labels: object) -> str:
    if not isinstance(labels, dict):
        return answer
    patterns = set()
    for options in labels.values():
        if not isinstance(options, list):
            continue
        for label in options:
            if not isinstance(label, str) or not re.search(r"\d", label) or not any(c.isalpha() for c in label):
                continue
            parts = re.split(r"[ \t]+|(?<=[mM])(?=[가-힣])|(?<=\d)(?=[mM](?:[ \t]|[가-힣]))", label.strip())
            patterns.add(r"[ \t]*".join(map(re.escape, parts)))
    if not patterns:
        return answer
    ending = r"(?:(?!\w)|(?=(?:은|는|이|가|을|를|과|와|도|의|에|에서|으로|로|보다|이며|이고|인)(?!\w)))"
    pattern = re.compile(r"(?<![\w.,])(?:" + "|".join(sorted(patterns, key=lambda item: (-len(item), item))) + ")" + ending)
    return pattern.sub(lambda match: " " * len(match[0]), answer)


def _normalize_math_numbers(answer: str) -> tuple[str, list[int] | None]:
    """Map each character used for verification back to its index in the answer."""
    if not _MATH_NUMBER_MARKUP.search(answer):
        return answer, None
    parts: list[str] = []
    source: list[int] = []
    cursor = 0
    math_blocks = list(_MATH_BLOCK.finditer(answer))
    for match in _MATH_NUMBER_MARKUP.finditer(answer):
        start, end = match.span()
        parts.append(answer[cursor:start])
        source.extend(range(cursor, start))
        if _SPACED_MINUS.fullmatch(match[0]):
            if _unary_minus(answer, start, end, math_blocks):
                parts.append(match[0][0])
                source.append(start)
            else:
                before = answer[answer.rfind("\n", 0, start) + 1:start]
                parts.append(" " * len(match[0]) if _BINARY_PREFIX.search(before) else match[0])
                source.extend(range(start, end))
        elif match[0] == "{,}":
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
        return [item for key, child in value.items()
                if key not in ("regression_category_labels", "category_labels", "row_no") for item in _numbers(child)]
    if isinstance(value, list):
        return [item for child in value for item in _numbers(child)]
    return []


def built_answer_evidence(context: dict[str, Any]) -> AnswerEvidence:
    """복합 회귀 화면 근거에서 답과 대조할 값을 꺼낸다."""
    model_context = sanitize_context_for_model(context)
    facts = model_context.get("facts") or {}
    values = _numbers(facts)
    residuals = facts.get("screen_residuals") or {}
    linked_values = _numbers({**facts, "screen_residuals": {**residuals, "influential": [
        {key: value for key, value in trade.items() if key not in ("predicted", "error_pct")}
        for trade in residuals.get("influential", [])
    ]}})
    primary = facts.get("primary") or {}
    scope = model_context.get("scope") or {}
    period = scope.get("period") or {}
    year_bounds = _numbers([period.get("contract_year_from"), period.get("contract_year_to")])
    year_bounds.extend(
        row["contract_year"] for row in (facts.get("screen_residuals") or {}).get("influential", [])
        if isinstance(row.get("contract_year"), int)
    )
    as_of = period.get("as_of_month") or scope.get("as_of_month")
    if isinstance(as_of, str) and re.match(r"20\d{2}-", as_of):
        year_bounds.append(int(as_of[:4]))
    return AnswerEvidence(
        numbers=values,
        linked_numbers=linked_values,
        years=year_bounds,
        category_labels=[
            facts.get("regression_category_labels"),
            *(upper.get("category_labels") for upper in facts.get("screen_upper_refits") or []),
        ],
        primary=primary,
    )


def verify_answer(
    answer: str,
    evidence: AnswerEvidence | dict[str, Any],
    *,
    rows: dict[int, dict] | None = None,
) -> tuple[Ai2Verification, set[int]]:
    """어댑터가 넘긴 근거로 답의 숫자를 대조한다. dict는 복합 화면 근거로 읽는다."""
    if not isinstance(evidence, AnswerEvidence):
        evidence = built_answer_evidence(evidence)
    values = evidence.numbers
    year_bounds = evidence.years
    primary = evidence.primary
    # 날짜·행 번호와 함께 적힌 값은 거래 행과 맞춘다. 거래 행을 보내지 않는 화면은 화면 근거와 맞춘다.
    has_transactions = evidence.has_transactions
    warning = primary.get("warning")
    warning_claims = claims_in(warning) if isinstance(warning, str) else []
    lookup = rows or {}
    has_predictions = any("predicted" in row for row in lookup.values())
    linked_values = evidence.linked_numbers if has_predictions and evidence.linked_numbers is not None else values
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
    for labels in evidence.category_labels:
        normalized = _without_category_labels(normalized, labels)
    normalized, table_counts = _read_tables(normalized, {number: row for number, row in lookup.items() if number > 0})
    for group in answer_groups(normalized):
        linked = linked_rows(group, lookup)
        anchored = has_transactions and any(claim.kind in ("date", "row") for claim in group)
        # 음수 번호는 오차 표에만 있는(추출 밖) 거래라 거래 행 번호로 내보내지 않는다.
        row_numbers.update(number for number in linked if number > 0)
        # 행 번호로 거래를 고른 묶음에 적힌 날짜는 그 거래의 계약일과 맞춰 본다(날짜만으로 고른 묶음은 그대로).
        contract_dates = {
            number: str(row["contract_date"])[:10] for number, row in linked.items() if row.get("contract_date")
        } if anchored and any(claim.kind == "row" for claim in group) else {}
        for claim in group:
            if claim.kind == "row" or claim.kind == "date" and (
                not contract_dates or any(day.startswith(date_key(claim.raw)) for day in contract_dates.values())
            ):
                continue
            start = source[claim.start] if source is not None else claim.start
            end = source[claim.end - 1] + 1 if source is not None else claim.end
            raw = answer[start:end]
            detail = None
            if claim.kind == "date":
                detail = " · ".join(f"{number}번 계약일 {day}" for number, day in contract_dates.items())
                items.append(Ai2VerificationItem(
                    kind="row_mismatch", status="warning", value=raw,
                    message=f"답의 날짜 {raw}와 거래 행 계약일이 다릅니다. {detail}.",
                    row_numbers=[number for number in contract_dates if number > 0],
                ))
                spans.append(Ai2NumberSpan(start=offsets[start], end=offsets[end], kind="row_mismatch", detail=detail))
                continue
            candidates = linked if anchored else lookup
            matches = matching_rows(claim, candidates, linked=anchored)
            evidence_values = year_bounds if claim.kind == "year" else linked_values if anchored else values
            if claim.kind == "number" and re.fullmatch(r"20\d{2}", claim.raw) and _YEAR_TAIL.match(normalized, claim.end):
                evidence_values = [*evidence_values, *year_bounds]
                matches |= matching_rows(replace(claim, kind="year"), candidates)
            if claim.kind == "count" and claim.start in table_counts:
                kind = "evidence_match"
                checked += 1
            elif (not claim.fields or not anchored) and (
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
                    if (evidence := row_values(claim, row, linked=True))
                }
                if expected:
                    kind = "row_mismatch"
                    labels = {
                        "price": ("금액", "만원"), "predicted": ("예측금액", "만원"),
                        "gross_area": ("연면적", "㎡"),
                        "land_area": ("대지면적", "㎡"), "unit_price_gross": ("연면적 기준 단가", "만원/㎡"),
                        "unit_price_land": ("대지면적 기준 단가", "만원/㎡"),
                    }
                    detail = " · ".join(
                        ("추출 밖 거래 " if number.startswith("-") else f"{number}번 ")
                        + ", ".join(f"{labels[field][0]} {Decimal(str(value)).normalize():,f}{labels[field][1]}"
                                    for field, value in fields.items())
                        for number, fields in expected.items()
                    )
                    items.append(Ai2VerificationItem(
                        kind="row_mismatch", status="warning", value=raw,
                        message=f"답의 {raw}와 거래 행 값이 다릅니다. {detail}.",
                        row_numbers=[int(number) for number in expected if int(number) > 0],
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
