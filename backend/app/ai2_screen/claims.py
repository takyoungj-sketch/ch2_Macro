"""Parse displayed quantities and associate transaction claims with answer rows."""

from dataclasses import dataclass, replace
import math
import re

_NUM = r"\d+(?:,\d{3})*(?:\.\d+)?"
_NEGATIVE = r"(?:-|[−–][ \t]*)"
SIGNED_NUMBER = rf"{_NEGATIVE}?{_NUM}"
_MINUS_TRANSLATION = str.maketrans("−–", "--")
# 숫자(+숫자에 직접 붙은 단위·%)에 바로 붙은 en dash(–)만 범위 표시로 본다.
# "-"와 "−"는 범위와 음수를 글자만으로 가를 수 없어 마이너스로 둔다.
_QUANTITY_ENDS = (r"\d", *(rf"\d{unit}" for unit in (
    "%", "%p", "㎡", "m²", "m", "[억만원년건위층개세곳명배점월일호]",
    "억원", "만원", "억 원", "만 원", "천원", "천만원", "백만원",
    "원/㎡", "만원/㎡", "만 원/㎡", "원/m²", "만원/m²",
)))
_SIGN = r"(?:-|−[ \t]*|" + "".join(f"(?<!{end})" for end in _QUANTITY_ENDS) + r"–[ \t]*)"
# 범위 en dash 뒤의 숫자. 0으로 시작하는 조각과 지번(12–3번지)은 읽지 않는다.
_AFTER_RANGE_DASH = (
    "(?:" + "|".join(f"(?<={end}–)" for end in _QUANTITY_ENDS) + ")"
    r"(?!0\d)(?!\d+[ \t]*번지)"
)
_MONEY = rf"(?:{_NUM}\s*억(?:\s*(?:{_NUM}\s*만\s*원|원))?|{_NUM}\s*만\s*원)"
_MONEY_PART = re.compile(rf"({_NUM})\s*(억|만)")
_MONEY_SHORT = rf"(?:{_NUM}[ \t]*억[ \t]*)?{_NUM}[ \t]*만"
_MONEY_RANGE_JOIN = r"[ \t*]*(?:[~～–]|부터)[ \t*]*"
_MONEY_PER_SUFFIX = r"\s*/\s*(?:㎡|m²|m2)|\s*(?:㎡|m²)\s*당"
_DATE = r"20\d{2}(?:-\d{2}-\d{2}|년[ \t]*\d{1,2}월(?:[ \t]*\d{1,2}일)?)"
_ROW_REF = (
    r"\d{1,5}[ \t]*번[ \t]*(?:부터|[~～])[ \t]*\d{1,5}[ \t]*번(?!지)"
    r"|(?:행[ \t]*|#)[0-9]{1,5}(?!\d)|\d{1,5}(?:[ \t]*[·,][ \t]*\d{1,5})*[ \t]*번(?!지)"
)
# 숫자·마침표 뒤에 붙은 "-"·"−" 다음의 쉼표 숫자도 토막 없이 음수로 읽는다.
# 금액·면적·행 번호처럼 뒤의 형식 토큰이 읽는 값은 가로채지 않는다.
_HYPHEN_COMMA = (
    r"[-−](?=\d{1,3}(?:,\d{3})+(?!\d))"
    rf"(?!{_MONEY_SHORT}{_MONEY_RANGE_JOIN}[-−–]?{_MONEY})(?!{_MONEY})(?!(?:{_ROW_REF}))"
    rf"(?!{_NUM}\s*원\s*/\s*(?:㎡|m²|m2))(?!{_NUM}\s*(?:㎡|m²|m2)(?!\s*당))"
)
_LIST_MARKER = re.compile(r"(?m)^[ \t]*(?:>[ \t]*)?(?:[-*][ \t]+)?(?:\*\*)?\d+[.)](?=[ \t])")
_RANGE_JOIN = re.compile(r"[ \t*]*(?:[~～]|부터)[ \t*]*")
_SPLIT = re.compile(r"\r?\n|[.!?](?=\s|$)")
_TOKEN = re.compile(
    rf"(?P<date>(?<![\d-]){_DATE}(?![\d-]))"
    rf"|(?P<row>(?<![\d.])(?:{_ROW_REF}))"
    rf"|(?<![\d.,])(?P<short_from>(?:{_SIGN})?{_MONEY_SHORT}){_MONEY_RANGE_JOIN}"
    rf"(?P<short_to>(?:{_SIGN})?{_MONEY})(?P<short_per>{_MONEY_PER_SUFFIX})?"
    rf"|(?<![\d.,])(?:(?P<per>㎡\s*당|m²\s*당)\s*(?:약\s*)?)?"
    rf"(?P<money>(?:{_SIGN})?{_MONEY})(?P<per_suffix>{_MONEY_PER_SUFFIX})?"
    rf"|(?P<assessed>(?<![\d.,])(?:{_SIGN})?{_NUM}\s*원\s*/\s*(?:㎡|m²|m2))"
    rf"|(?P<area>(?<![\d.,])(?:{_SIGN})?{_NUM}\s*(?:㎡|m²|m2)(?!\s*당))"
    rf"|(?P<year>(?<![\d.,])20\d{{2}}[ \t]*년)"
    rf"|(?P<age>(?<![\d.,])(?:{_SIGN})?\d{{1,3}}(?:\.\d+)?\s*년)"
    rf"|(?P<count>(?<![\d.,])(?:{_SIGN})?\d{{1,5}}\s*건)"
    # 쉼표 숫자는 천 단위 쉼표 뒤에서 읽기 시작하지 않고, 글자 뒤에서도 처음부터 읽는다.
    rf"|(?P<number>(?:(?<![\d.]){_SIGN}|(?<![\w.−–-])(?!(?<=\d,)\d{{3}}(?!\d))|{_AFTER_RANGE_DASH}"
    rf"|(?<![\d.,−–-])(?=\d{{1,3}}(?:,\d{{3}})+(?!\d))|{_HYPHEN_COMMA}){_NUM}%?)"
)
_MONEY_LABEL = re.compile(r"(개별공시지가|공시지가|연면적|대지면적|대지|연면적 기준|대지면적 기준)\s*[:=]?\s*(?:약\s*)?$")
# 값 바로 앞의 이름표. 거래 행의 거래금액·회귀 예측금액·오차율을 가른다.
_LABEL_END = r"(?:은|는|이|가)?[\s*:=]*(?:약\s*)?$"
_VALUE_LABELS = (
    ("price", "price", re.compile(r"(?:거래\s*금액|거래가|실거래가|실제\s*(?:금액|가격|값)?)" + _LABEL_END)),
    ("price", "predicted", re.compile(r"예측\s*(?:금액|가격|값|가)?" + _LABEL_END)),
    # 평균·중위 오차 같은 집계값은 한 거래의 오차율이 아니다. 집계 말이 앞에 있으면 첫 묶음이 잡힌다.
    ("number", "error_pct", re.compile(
        r"((?:평균|중위|중앙값?|전체|학습|검증)\s*)?(?:절대\s*)?(?:백분율\s*)?(?:오차|잔차)율?" + _LABEL_END)),
)


def _value_label(kind: str, before: str) -> str:
    for of, name, pattern in _VALUE_LABELS:
        if of == kind and (found := pattern.search(before)):
            return "" if found.lastindex else name
    return ""


_FIELDS = {
    "price": ("price",),
    "unit_price": ("unit_price_gross", "unit_price_land"),
    "area": ("gross_area", "land_area"),
    "age": ("building_age",),
    "assessed": ("assessed_land_price",),
}


def parse_number(raw: str) -> float:
    normalized = raw.translate(_MINUS_TRANSLATION).replace(",", "").rstrip("%")
    if normalized.startswith("-"):
        normalized = "-" + normalized[1:].lstrip()
    return float(normalized)


def _step(raw: str) -> float:
    return 10.0 ** (-len(raw.partition(".")[2]))


@dataclass(frozen=True)
class Claim:
    start: int
    end: int
    raw: str
    kind: str
    value: float | None = None
    step: float = 1
    fields: tuple[str, ...] = ()
    label: str = ""

    def matches(self, candidate: object) -> bool:
        return (
            isinstance(candidate, (int, float))
            and not isinstance(candidate, bool)
            and not (self.value < 0 < candidate or candidate < 0 < self.value)
            and abs(candidate - self.value) <= self.step / 2 + 1e-10
        )


def _money_claim(text: str, start: int, end: int, raw: str, kind: str, offset: int) -> Claim:
    parts = list(_MONEY_PART.finditer(raw))
    units = [10_000 if part[2] == "억" else 1 for part in parts]
    value = sum(parse_number(part[1]) * unit for part, unit in zip(parts, units))
    if raw[0] in "-−–":
        value = -value
    step = _step(parts[-1][1]) * units[-1]
    return Claim(start + offset, end + offset, text[start:end], kind, value, step, _FIELDS[kind])


def claims_in(text: str, offset: int = 0) -> list[Claim]:
    claims = []
    for match in _TOKEN.finditer(text):
        kind = match.lastgroup
        if match["short_from"] is not None:
            kind = "unit_price" if match["short_per"] else "price"
            first = _money_claim(text, match.start("short_from"), match.end("short_from"), match["short_from"], kind, offset)
            second = _money_claim(text, match.start("short_to"), match.end(), match["short_to"], kind, offset)
            label = _MONEY_LABEL.search(text[:match.start()])
            for claim in (first, second):
                if not math.isfinite(claim.value):
                    continue
                if kind == "unit_price" and label:
                    if label[1] in ("개별공시지가", "공시지가"):
                        claim = replace(claim, kind="assessed", fields=_FIELDS["assessed"],
                                        value=claim.value * 10_000, step=claim.step * 10_000)
                    else:
                        claim = replace(claim, fields=(claim.fields[int(label[1].startswith("대지"))],))
                claims.append(claim)
            continue
        if match["money"] is not None:
            start = match.start("money")
            raw = match["money"]
            kind = "unit_price" if match["per"] or match["per_suffix"] else "price"
            money = _money_claim(text, start, match.end(), raw, kind, offset)
            value, step = money.value, money.step
        else:
            start = match.start()
            raw = match.group()
            value, step = None, 1
            if kind not in ("date", "row"):
                digits = re.match(SIGNED_NUMBER, raw)[0]
                value, step = parse_number(digits), _step(digits)
        if value is not None and not math.isfinite(value):
            continue
        fields = _FIELDS.get(kind, ())
        preceding = _MONEY_LABEL.search(text[:match.start()])
        label = preceding[1] if preceding else ""
        if kind in ("area", "unit_price") and label:
            land = label.startswith("대지")
            if land or label.startswith("연면적"):
                fields = (fields[int(land)],)
        if kind == "unit_price" and label in ("개별공시지가", "공시지가"):
            kind, value, step, fields = "assessed", value * 10_000, step * 10_000, _FIELDS["assessed"]
        claims.append(Claim(
            start + offset, match.end() + offset, text[start:match.end()], kind, value, step, fields,
            _value_label(kind, text[:match.start()]),
        ))
    for index, (left, right) in enumerate(zip(claims, claims[1:])):
        connector = text[left.end - offset:right.start - offset]
        if left.kind == "number" and _RANGE_JOIN.fullmatch(connector):
            if right.kind in ("area", "age", "year", "count"):
                claims[index] = replace(left, kind=right.kind, fields=right.fields)
            elif right.kind in ("price", "unit_price", "assessed"):
                units = _MONEY_PART.findall(right.raw)
                if len(units) == 1 and right.kind != "assessed":
                    unit = 10_000 if units[0][1] == "억" else 1
                    claims[index] = replace(
                        left, kind=right.kind, fields=right.fields, value=left.value * unit, step=left.step * unit,
                    )
    return claims


def answer_groups(answer: str):
    """Keep independent examples apart when a line lists more than one date or row."""
    # Keep original offsets and remove ordinal prefixes before splitting on periods.
    answer = _LIST_MARKER.sub(lambda match: " " * len(match[0]), answer)
    start = 0
    for delimiter in (*_SPLIT.finditer(answer), None):
        end = delimiter.start() if delimiter is not None else len(answer)
        claims = claims_in(answer[start:end], start)
        start = delimiter.end() if delimiter is not None else end
        group = []
        anchors = set()
        for claim in claims:
            if claim.kind in ("date", "row") and claim.kind in anchors:
                yield group
                group, anchors = [], set()
            group.append(claim)
            if claim.kind in ("date", "row"):
                anchors.add(claim.kind)
        if group:
            yield group


def _fit_fields(claim: Claim, linked: bool) -> tuple[str, ...]:
    """회귀 예측이 있는 행에서 맞춰 볼 예측금액·오차율 칸.

    이름표가 없으면 그 행과 연결된 문장(linked)에서만 본다. 아무 행의 값과 우연히 맞는 것을 막는다.
    """
    percent = claim.raw.endswith("%")
    if claim.kind == "price" and (claim.label == "predicted" or linked and not claim.label):
        return ("predicted",)
    if claim.kind == "number" and percent and (linked or claim.label == "error_pct"):
        return ("error_pct",)
    if claim.kind == "number" and not percent and linked:
        return ("predicted", "error_pct") if claim.step < 1 else ("predicted",)
    return ()


def row_values(claim: Claim, row: dict, *, linked: bool = False) -> dict[str, float]:
    if claim.kind == "year":
        date = str(row.get("contract_date") or "")
        return {"contract_year": int(date[:4])} if re.match(r"20\d{2}-", date) else {}
    fields = claim.fields
    if claim.kind == "number" and not claim.raw.endswith("%"):
        fields = tuple(field for group in _FIELDS.values() for field in group)
    if "predicted" in row:
        fields = (() if claim.label == "predicted" else fields) + _fit_fields(claim, linked)
    return {field: row[field] for field in fields if row.get(field) is not None}


def _matches_any(claim: Claim, values: dict[str, float]) -> bool:
    # 오차율은 부호를 뗀 크기로 적어도 같은 값이다.
    return any(
        claim.matches(value) or (field == "error_pct" and claim.matches(abs(value))) for field, value in values.items()
    )


def matching_rows(claim: Claim, rows: dict[int, dict], *, linked: bool = False) -> set[int]:
    return {number for number, row in rows.items() if _matches_any(claim, row_values(claim, row, linked=linked))}


def date_key(raw: str) -> str:
    if "년" not in raw:
        return raw
    year, month, *day = re.findall(r"\d+", raw)
    return f"{year}-{int(month):02}" + (f"-{int(day[0]):02}" if day else "")


def linked_rows(group: list[Claim], lookup: dict[int, dict]) -> dict[int, dict]:
    explicit = {int(number) for claim in group if claim.kind == "row" for number in re.findall(r"\d+", claim.raw)}
    if explicit:
        return {number: lookup[number] for number in explicit if number in lookup}
    dates = tuple(date_key(claim.raw) for claim in group if claim.kind == "date")
    if not dates:
        return {}
    rows = {
        number: row for number, row in lookup.items()
        if str(row.get("contract_date") or "").startswith(dates)
    }
    if len(rows) == 1 and len(dates[0]) == 10 and any(claim.fields for claim in group):
        return rows
    scores = dict.fromkeys(rows, 0)
    for claim in group:
        if not claim.fields:
            continue
        for number in matching_rows(claim, rows):
            scores[number] += 1
    stated_count = max((int(claim.value) for claim in group if claim.kind == "count"), default=1)
    if not any(scores.values()):
        # 거래금액·면적 없이 날짜와 예측·오차율만 적은 문장
        for claim in group:
            fields = _fit_fields(claim, True)
            for number, row in rows.items():
                scores[number] += _matches_any(claim, {field: row[field] for field in fields if row.get(field) is not None})
    positive = sorted((score for score in scores.values() if score > 0), reverse=True)
    if not positive:
        return {}
    threshold = positive[min(max(1, stated_count), len(positive)) - 1]
    return {number: rows[number] for number, score in scores.items() if score >= threshold}
