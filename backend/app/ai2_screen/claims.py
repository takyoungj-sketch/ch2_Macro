"""Parse displayed quantities and associate transaction claims with answer rows."""

from dataclasses import dataclass, replace
import math
import re

_NUM = r"\d+(?:,\d{3})*(?:\.\d+)?"
_NEGATIVE = r"(?:-|[−–][ \t]*)"
SIGNED_NUMBER = rf"{_NEGATIVE}?{_NUM}"
_MINUS_TRANSLATION = str.maketrans("−–", "--")
# 숫자(+단위·%)에 바로 붙은 대시는 마이너스가 아니라 범위·빼기 표시다.
_QUANTITY_ENDS = (
    r"[\d%㎡]", r"%p", r"m²", r"\d[억만원년건위층개세곳명배점월일호m]",
    r"억원", r"만원", r"억 원", r"만 원",
)
_SIGN = "".join(f"(?<!{end})" for end in _QUANTITY_ENDS) + _NEGATIVE
# 그 대시 뒤의 숫자. 날짜 조각(2023-05)과 지번(12-3번지)은 읽지 않는다.
_AFTER_RANGE_DASH = (
    "(?:" + "|".join(f"(?<={end}[-−–])" for end in _QUANTITY_ENDS) + ")"
    r"(?!0\d)(?!(?<=20\d\d-)1[0-2](?![\d,]))(?!\d+[ \t]*번지)"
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
    rf"|(?<![\d.,−–-])(?=\d{{1,3}}(?:,\d{{3}})+(?!\d))){_NUM}%?)"
)
_DECREASE_WORD = r"(?:감소|하락)"
_DECREASE_AFTER = re.compile(rf"[ \t*]*(?:(?:가량|정도)[ \t]*)?(?:{_DECREASE_WORD}|낮)")
_DECREASE_BEFORE = re.compile(rf"{_DECREASE_WORD}(?:(?:폭|율)[은는이가]?)?[ \t*:]*(?:약[ \t]*)?$")
_MONEY_LABEL = re.compile(r"(개별공시지가|공시지가|연면적|대지면적|대지|연면적 기준|대지면적 기준)\s*[:=]?\s*(?:약\s*)?$")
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
    decrease: bool = False  # 부호 없는 %에 감소 방향 말이 붙은 경우

    def matches(self, candidate: object) -> bool:
        if not isinstance(candidate, (int, float)) or isinstance(candidate, bool):
            return False
        value = -self.value if self.decrease and candidate < 0 else self.value
        return (
            not (value < 0 < candidate or candidate < 0 < value)
            and abs(candidate - value) <= self.step / 2 + 1e-10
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
        decrease = (
            kind == "number" and raw.endswith("%") and raw[0].isdigit()
            and bool(_DECREASE_AFTER.match(text, match.end()) or _DECREASE_BEFORE.search(text[:start]))
        )
        claims.append(Claim(start + offset, match.end() + offset, text[start:match.end()], kind, value, step, fields,
                            decrease))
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


def row_values(claim: Claim, row: dict) -> dict[str, float]:
    if claim.kind == "year":
        date = str(row.get("contract_date") or "")
        return {"contract_year": int(date[:4])} if re.match(r"20\d{2}-", date) else {}
    fields = claim.fields
    if claim.kind == "number" and not claim.raw.endswith("%"):
        fields = tuple(field for group in _FIELDS.values() for field in group)
    return {field: row[field] for field in fields if row.get(field) is not None}


def matching_rows(claim: Claim, rows: dict[int, dict]) -> set[int]:
    return {number for number, row in rows.items() if any(claim.matches(v) for v in row_values(claim, row).values())}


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
    positive = sorted((score for score in scores.values() if score > 0), reverse=True)
    if not positive:
        return {}
    threshold = positive[min(max(1, stated_count), len(positive)) - 1]
    return {number: rows[number] for number, score in scores.items() if score >= threshold}
