"""거래목록 모달 화면 상태(AI2-009).

브라우저가 보낸 모달 상태에서 허용된 값만 골라 모델용 블록을 새로 만든다.
원장 id는 서버 안에서 거래 행 row_no로 바꾼 뒤 버린다. 도로명·지번·검색어·원문 문장은 넘기지 않는다.
"""

from __future__ import annotations

import json
import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, TypeAdapter, ValidationError

from app.built.similarity.constants import MAX_ROWS as SIMILARITY_MAX_ROWS
from app.built.similarity.constants import ROAD_GRADES, STRUCTURE_CODES, USE_GROUPS
from app.built.similarity.schemas import SimilaritySubject

MAX_IDS = 5_000
MAX_BYTES = 4 * 1024 * 1024

WEIGHT_KEYS = ("land_area", "gross_area", "land_price", "age", "zone", "road_grade", "use", "structure", "road_name")
FILTER_KEYS = ("same_zone", "land_ratio", "gross_ratio", "exclude_partial")
# 유사도 엔진(_exclusion_reasons)이 만드는 고정 문장만 통과시킨다.
ENGINE_REASONS = frozenset(
    {
        "용도지역 없음", "용도지역 불일치", "대지 없음", "대지 면적비 범위 밖",
        "연면적 없음", "연면적 면적비 범위 밖", "지분거래", "정보 부족",
    }
)
ZONE_LABELS = frozenset(
    {
        "제1종전용주거", "제2종전용주거", "제1종일반주거", "제2종일반주거", "제3종일반주거", "준주거",
        "중심상업", "일반상업", "근린상업", "유통상업", "전용공업", "일반공업", "준공업",
        "보전녹지", "생산녹지", "자연녹지", "보전관리", "생산관리", "계획관리", "농림", "자연환경보전",
    }
)
_GROUP_LABELS = {"normal": "일반", "low_coverage": "정보 부족", "excluded": "조건 밖"}
# 순번은 유사도 엔진 결과 배열 순서다. 모달 표의 정렬·점수 하한·검토만 보기와 무관하다.
RESULT_ORDER_NOTE = "계산 결과 순서: 일반→정보 부족→조건 밖, 그룹 안 점수 높은 순; 표 정렬·점수 하한·검토만 보기와 무관"
_STATUS_LABELS = {
    "not_calculated": "미계산",
    "calculating": "계산 중",
    "failed": "실패",
    "done": "완료",
    "stale": "다시 계산 전(stale)",
}
_STALE_LABELS = {"subject": "대상 입력 변경", "weights": "비중 변경", "filters": "조건 변경", "list": "거래목록 변경"}
_FILTER_REASON = {"user_off": "사용자가 끔", "not_input": "대상 값 미입력"}

# 점수표 수치: JSON 숫자만(문자열·불리언·NaN·Infinity 거부), 엔진 척도 0~1.
Unit = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]
# 대상 수치: 유사도 엔진 입력 검사(SimilaritySubject 필드 정의)를 그대로 쓴다. 값을 복사하지 않는다.
SUBJECT_NUMBER_FIELDS = ("land_area", "gross_area", "assessed_land_price", "age")
_SUBJECT_NUMBER_CHECK = {
    name: TypeAdapter(SimilaritySubject.model_fields[name].annotation) for name in SUBJECT_NUMBER_FIELDS
}
SUBJECT_NUMBER_INVALID_TEXT = "대상 입력 일부 형식 오류로 미전달"
Label = Annotated[str, Field(max_length=60)]


class _View(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SubjectView(_View):
    # 받은 그대로 두고 _subject_number()가 엔진 규칙으로 검사한다(형식 오류 칸은 블록에서 뺀다).
    land_area: Any = None
    gross_area: Any = None
    assessed_land_price: Any = None
    age: Any = None
    zone_type: Label | None = None
    road_width_label: Label | None = None
    building_use: Label | None = None
    structure_group: Label | None = None
    road_name_input: StrictBool = False


class FilterView(_View):
    requested: StrictBool
    applied: StrictBool
    reason: Literal["user_off", "not_input"] | None = None


class CountsView(_View):
    # 그룹 건수 상한 = 유사도 요청 최대 행 수(엔진 상수를 읽는다).
    normal: StrictInt = Field(ge=0, le=SIMILARITY_MAX_ROWS)
    low_coverage: StrictInt = Field(ge=0, le=SIMILARITY_MAX_ROWS)
    excluded: StrictInt = Field(ge=0, le=SIMILARITY_MAX_ROWS)
    unlinked_candidates: StrictInt = Field(ge=0, le=SIMILARITY_MAX_ROWS)


class ItemView(_View):
    id: StrictInt
    group: Literal["normal", "low_coverage", "excluded"]
    similarity: StrictInt | None = Field(default=None, ge=0, le=100)
    coverage: Unit
    reasons: Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=20)] = []
    distances: Annotated[dict[str, Unit], Field(max_length=20)] = {}


class SimilarityView(_View):
    status: Literal["not_calculated", "calculating", "failed", "done", "stale"]
    stale_reasons: Annotated[list[Literal["subject", "weights", "filters", "list"]], Field(max_length=4)] = []
    subject: SubjectView | None = None
    variables_used: Annotated[list[Label], Field(max_length=20)] = []
    weights_applied: Annotated[dict[str, Unit], Field(max_length=20)] = {}
    weights_ignored: Annotated[list[Label], Field(max_length=20)] = []
    weights_customized: StrictBool = False
    filters_applied: Annotated[dict[str, FilterView], Field(max_length=10)] = {}
    counts: CountsView | None = None
    items: Annotated[list[ItemView], Field(max_length=MAX_IDS)] = []


class TransactionView(_View):
    version: Literal[1]
    list_total: StrictInt = Field(ge=0)
    list_loaded: StrictInt = Field(ge=0, le=MAX_IDS)
    list_truncated: StrictBool
    selected_id: StrictInt | None = None
    reviewed_ids: Annotated[list[StrictInt], Field(max_length=MAX_IDS)] = []
    selected_outside_list: StrictBool = False
    reviewed_outside_list_count: StrictInt = Field(default=0, ge=0, le=MAX_IDS)
    reviewed_only: StrictBool = False
    min_score: StrictInt | None = Field(default=None, ge=0, le=100)
    similarity: SimilarityView | None = None


INVALID = object()
INVALID_TEXT = "거래목록 화면 상태: 형식이 올바르지 않아 받지 않음."


def parse_transaction_view(raw: bytes | str | object | None) -> TransactionView | object | None:
    """없으면 None, 형식이 틀리면 INVALID. 예외 문장에 받은 값을 싣지 않는다."""
    if raw is INVALID:
        return INVALID
    if raw is None or raw in (b"", ""):
        return None
    if len(raw) > MAX_BYTES:
        return INVALID
    try:
        data = json.loads(raw)
        return TransactionView.model_validate(data)
    except (ValueError, TypeError, ValidationError, RecursionError):
        return INVALID


def _round(value: float) -> float:
    return round(float(value), 4)


_INVALID_NUMBER = object()


def _subject_number(name: str, value: Any) -> Any:
    """엔진 규칙을 통과하면 받은 값 그대로(반올림·형 변환 없음), 미입력이면 None, 아니면 _INVALID_NUMBER."""
    try:
        _SUBJECT_NUMBER_CHECK[name].validate_python(value)
    except ValidationError:
        return _INVALID_NUMBER
    return value


def _subject(subject: SubjectView | None, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if subject is None:
        return None
    zones = ZONE_LABELS | {row["zone_type"] for row in rows if isinstance(row.get("zone_type"), str)}
    uses = {label for group in USE_GROUPS for label in group} | {
        (row.get("features") or {}).get("building_use") for row in rows
    }

    def label(value: str | None, allowed) -> str | None:
        if value is None or not value.strip():
            return "미입력"
        return value if value in allowed else "목록 밖 값(미전달)"

    numbers = {
        "land_area(㎡)": _subject_number("land_area", subject.land_area),
        "gross_area(㎡)": _subject_number("gross_area", subject.gross_area),
        "assessed_land_price(원/㎡)": _subject_number("assessed_land_price", subject.assessed_land_price),
        "age(년)": _subject_number("age", subject.age),
    }
    out: dict[str, Any] = {
        key: "미입력" if value is None else value
        for key, value in numbers.items()
        if value is not _INVALID_NUMBER
    }
    out["zone_type"] = label(subject.zone_type, zones)
    out["road_width"] = label(subject.road_width_label, ROAD_GRADES)
    out["building_use"] = label(subject.building_use, uses)
    out["structure_group"] = label(subject.structure_group, STRUCTURE_CODES)
    out["road_name"] = "입력 있음(값 미전달)" if subject.road_name_input else "미입력"
    if any(value is _INVALID_NUMBER for value in numbers.values()):
        out["형식_오류"] = SUBJECT_NUMBER_INVALID_TEXT
    return out


def _road_name_state(similarity: SimilarityView, item: ItemView) -> str:
    if "road_name" not in similarity.variables_used:
        return "비교 안 함"
    distance = item.distances.get("road_name")
    if distance is None:
        return "확인 불가"
    return "일치" if distance == 0 else "불일치"


def _rank_ranges(ranks: list[int]) -> str:
    """오름차순 순위를 연속 구간으로 묶는다. 예: 1~4·6~12·14."""
    spans: list[str] = []
    start = previous = ranks[0]
    for rank in ranks[1:] + [None]:
        if rank is not None and rank == previous + 1:
            previous = rank
            continue
        spans.append(str(start) if start == previous else f"{start}~{previous}")
        if rank is not None:
            start = previous = rank
    return "·".join(spans)


def _score_runs(scores: list[int | None]) -> str:
    """연달아 같은 점수는 85×3처럼 묶는다. 점수가 없으면 '없음'(괄호 '(점수 …)' 안에 들어간다)."""
    runs: list[str] = []
    index = 0
    while index < len(scores):
        end = index
        while end + 1 < len(scores) and scores[end + 1] == scores[index]:
            end += 1
        count = end - index + 1
        token = "없음" if scores[index] is None else str(scores[index])
        runs.append(token if count == 1 else f"{token}×{count}")
        index = end + 1
    return "·".join(runs)


def _unmatched_rank_line(entries: list[tuple[int, ItemView]]) -> str:
    """대응 안 된 점수 거래의 유사도 결과 순위·점수·그룹만 적는다(상세값 없음)."""
    parts = []
    for group in ("normal", "low_coverage", "excluded"):
        chosen = [(rank, item) for rank, item in entries if item.group == group]
        if not chosen:
            continue
        partial = sum(1 for _, item in chosen if "지분거래" in item.reasons)
        head = f"{_GROUP_LABELS[group]} {len(chosen)}건" + (f"(지분거래 {partial}건)" if partial else "")
        ranks = _rank_ranges([rank for rank, _ in chosen])
        scores = _score_runs([item.similarity for _, item in chosen])
        parts.append(f"{head}: 순위 {ranks}(점수 {scores})")
    return f"유사도 결과 순위({RESULT_ORDER_NOTE}) 중 AI2 거래 행에 없는 거래: {len(entries)}건 — " + " / ".join(parts)


def build_transaction_view_text(
    view: TransactionView | object | None,
    *,
    id_to_row_no: dict[int, int],
    rows: list[dict[str, Any]],
) -> str | None:
    """모델용 블록 텍스트. 받은 상태가 없으면 None."""
    if view is None:
        return None
    if view is INVALID or not isinstance(view, TransactionView):
        return INVALID_TEXT

    def row_no(identifier: int | None) -> int | None:
        return None if identifier is None else id_to_row_no.get(identifier)

    reviewed = list(dict.fromkeys(view.reviewed_ids))
    reviewed_rows = sorted(n for n in (row_no(i) for i in reviewed) if n is not None)
    selected_row = row_no(view.selected_id)
    similarity = view.similarity
    done = similarity is not None and similarity.status == "done"
    items = list({item.id: item for item in similarity.items}.values()) if done else []
    matched_items = [(row_no(item.id), item) for item in items]
    # 유사도 결과 순위 = 엔진 결과 배열 순번(1부터). 모달 표의 정렬·필터와는 무관하다.
    ranks = {item.id: rank for rank, item in enumerate(items, start=1)}
    scored = [(n, item) for n, item in matched_items if n is not None]
    unscored = [(ranks[item.id], item) for n, item in matched_items if n is None]
    modal_ids = {item.id for item in items} | set(reviewed) | ({view.selected_id} if view.selected_id is not None else set())
    matched_ids = {i for i in modal_ids if row_no(i) is not None}

    block: dict[str, Any] = {
        "출처": "거래목록 화면 상태 — 관리자 브라우저에서 만든 값. 유사도 점수는 화면의 유사물건 계산 결과(서버 재계산 안 함).",
        "범위": {
            "모달_조회_전체": view.list_total,
            "모달_불러온_건수": view.list_loaded,
            "모달_5000건_잘림": view.list_truncated,
            "AI2_근거_거래_행": len(rows),
            "상태에_나온_거래": len(modal_ids),
            "거래_행에_대응된_거래": len(matched_ids),
            "거래_행에_대응_안_된_거래": len(modal_ids) - len(matched_ids),
        },
        "selected_row_no": "없음" if view.selected_id is None else (selected_row or "대응 안 됨"),
        "reviewed_by_user_row_nos": reviewed_rows,
        "reviewed_by_user_count": len(reviewed),
        "reviewed_only_view": view.reviewed_only,
    }
    outside = []
    if view.selected_outside_list:
        outside.append("선택 1건")
    if view.reviewed_outside_list_count:
        outside.append(f"검토 {view.reviewed_outside_list_count}건")
    if outside:
        block["현재_목록에_없는_선택_검토"] = ", ".join(outside) + "(현재 거래목록에 없어 행 번호 미전달)"
    unmatched_parts = []
    if view.selected_id is not None and selected_row is None:
        unmatched_parts.append("선택 1건")
    if len(reviewed_rows) != len(reviewed):
        unmatched_parts.append(f"검토 {len(reviewed) - len(reviewed_rows)}건")
    top_unmatched = sum(1 for n, item in matched_items if n is None and item.group == "normal")
    if top_unmatched:
        unmatched_parts.append(f"유사도 일반 그룹 {top_unmatched}건")
    if unmatched_parts:
        block["범위_불완전"] = (
            "유사도·검토·선택 거래 중 AI2 거래 행에 대응되지 않은 거래가 있어 이 상태의 분석 범위가 불완전("
            + ", ".join(unmatched_parts) + ")."
        )

    if similarity is None:
        block["유사물건"] = {"상태": _STATUS_LABELS["not_calculated"]}
    elif not done:
        state: dict[str, Any] = {"상태": _STATUS_LABELS[similarity.status]}
        if similarity.status == "stale" and similarity.stale_reasons:
            state["바뀐_항목"] = [_STALE_LABELS[key] for key in dict.fromkeys(similarity.stale_reasons)]
        block["유사물건"] = state
    else:
        variables = [key for key in similarity.variables_used if key in WEIGHT_KEYS]
        filters = {
            key: ("적용" if value.applied else "적용 안 함(" + _FILTER_REASON.get(value.reason or "", "사유 없음") + ")")
            for key, value in similarity.filters_applied.items()
            if key in FILTER_KEYS
        }
        block["유사물건"] = {
            "상태": _STATUS_LABELS["done"],
            "대상_입력": _subject(similarity.subject, rows),
            "점수_척도": "similarity 0~100 정수(높을수록 유사), coverage 0~1(비교 가능 비중), distance 0~1(0=같음, 소수 넷째 자리 반올림)",
            "계산_변수": variables,
            "적용_비중": {k: _round(v) for k, v in similarity.weights_applied.items() if k in WEIGHT_KEYS},
            "무시된_비중": [key for key in similarity.weights_ignored if key in WEIGHT_KEYS],
            "비중_조정함": similarity.weights_customized,
            "조건": filters,
            "건수": similarity.counts.model_dump() if similarity.counts else None,
            "점수_하한_보기": view.min_score,
            "대응된_거래_수": len(scored),
            "대응_안_된_거래_수": len(items) - len(scored),
        }
    text = "거래목록 화면 상태: " + json.dumps(block, ensure_ascii=False, separators=(",", ":"))
    if unscored:
        text += "\n" + _unmatched_rank_line(unscored)
    if scored:
        distance_keys = [key for key in block["유사물건"]["계산_변수"] if key != "road_name"]
        header = ["row_no", "group", "similarity", "coverage", *[f"d_{key}" for key in distance_keys]]
        if "road_name" in block["유사물건"]["계산_변수"]:
            header.append("road_name")
        header += ["reasons", "result_rank"]
        lines = ["|".join(header)]
        for n, item in scored:
            values: list[Any] = [n, _GROUP_LABELS[item.group], item.similarity, _round(item.coverage)]
            values += [_round(item.distances[key]) if key in item.distances else None for key in distance_keys]
            if "road_name" in block["유사물건"]["계산_변수"]:
                values.append(_road_name_state(similarity, item))
            values.append(",".join(reason for reason in item.reasons if reason in ENGINE_REASONS))
            values.append(ranks[item.id])
            lines.append("|".join("" if value is None else str(value) for value in values))
        text += (
            f"\n유사물건 점수(거래 행 row_no 기준, 유사도 결과 순서 — {RESULT_ORDER_NOTE};"
            " result_rank = 이 순서의 순위):\n" + "\n".join(lines)
        )
    return text
