"""토지 매트릭스 화면의 시스템 프롬프트와 근거 글. 숫자는 서버가 다시 계산한 응답에서만 가져온다."""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.jimok_group import JIMOK_GROUP_ORDER
from app.schemas import MatrixCell, PaidAnalysisRequest, StatsResult, YearlyTradeStat
from app.stats_utils import MIN_RELIABLE_COUNT
from app.zone_group import ZONE_GROUPS

from . import land_cell
from .land_query import BasicQuery, LandResult
from .model_input import scrub_text

SYSTEM_PROMPT = """CH2 Macro의 관리자 전용 분석 보조입니다. 사용자는 감정평가사입니다.
이번 요청에는 두 가지 자료가 있습니다. (1) 현재 화면의 토지 기본통계 매트릭스(서버가 다시 계산한 값), (2) 사용자가 첨부한 화면 캡처(있을 때).
매트릭스 셀의 각 행은 머리줄의 항목 순서를 따릅니다. 가격 지표는 토지 거래 단가(만원/㎡)입니다. 건수는 거래 건수이고, 신뢰 기준은 근거에 적힌 최소 건수 충족 여부입니다.
개별 부동산의 적정가격을 확정하거나 매수·매도를 권유하지 않습니다. 미래 가격을 단정하지 않습니다. 자료에 없는 수치를 지어내지 않습니다.
p값을 우연일 확률이나 귀무가설이 참일 확률로 말하지 않습니다. 결정계수(R²)와 조정 결정계수(조정 R²)는 다른 지표입니다.
연관과 원인, 단가와 총액, 통제한 관계와 실제 분포는 다릅니다. 금리·정책·뉴스 같은 외부 자료는 조회하지 않았습니다.
지번·주소·원본 식별자를 추측하거나 복원하지 않습니다."""

PRICE_FIELDS = ("mean", "std", "ci_lower", "ci_upper", "min", "p25", "median", "p75", "max")
_STAT_HEADER = (
    "건수|평균(만원/㎡)|표준편차|95% 신뢰구간 하한|상한|최소|25%값|중위|75%값|최대|신뢰 기준(충족/미달)"
)
_OTHER_MEMBERS = "그 밖"
# 화면 범례(frontend/src/constants/jimokGroup.ts JIMOK_GROUP_MEMBERS)와 같은 표기.
# 분류 기준은 db/037_land_jimok_group_map.sql이며 시험이 둘과 같은지 확인한다.
JIMOK_GROUP_MEMBERS: dict[str, tuple[str, ...]] = {
    "agri": ("전", "답", "과", "양", "목"),
    "forest": ("임",),
    "dev": ("대", "장", "학", "차", "주", "창", "잡"),
    "infra": ("도", "철", "제", "구", "수"),
    "water": ("천", "유"),
    "special": ("공", "체", "원", "종", "사적지", "묘", "광천지", "염전"),
}
# 화면 필터 값(frontend/src/constants/paidFilters.ts)과 같은 목록. 시험이 화면·pipeline/constants.py와 맞는지 확인한다.
ROAD_CONDITIONS = ("25이상", "25미만", "12미만", "8미만", "-")
AREA_CATEGORIES = ("광소", "정상", "광대")
DEAL_TYPES = ("중개거래", "직거래")
_ZONES = frozenset(zone for _, _, zones in ZONE_GROUPS for zone in zones)
_JIMOKS = frozenset(member for members in JIMOK_GROUP_MEMBERS.values() for member in members)


def display_number(value: float | None) -> Decimal | None:
    """화면 표시 자릿수(소수 첫째 자리)로 반올림한 값."""
    if value is None or not math.isfinite(value):
        return None
    return Decimal(repr(float(value))).quantize(Decimal("0.1"), ROUND_HALF_UP)


def _price(value: float | None) -> str:
    shown = display_number(value)
    return "" if shown is None else f"{shown:,}"


def scaled_10k(value: float) -> float:
    """연도표의 억·만㎡ 표시값. 화면(YearlyStatsTable)의 Math.round와 같은 식."""
    return math.floor(value / 10_000 * 10 + 0.5) / 10


@dataclass(frozen=True)
class MatrixView:
    """서버 응답을 화면과 같은 축·순서로 읽은 것."""

    result: LandResult
    row_axis: str
    matrix_mode: str
    cells: list[MatrixCell]
    rows: list[str]
    cols: list[str]

    @property
    def basic(self) -> bool:
        return isinstance(self.result.query, BasicQuery)

    @property
    def row_name(self) -> str:
        return "용도군" if self.row_axis == "zone_group" else "용도지역"

    @property
    def col_name(self) -> str:
        return "지목군" if self.matrix_mode == "group" else "지목"

    @property
    def zone_groups(self) -> list[Any]:
        return list(self.result.response.zone_groups or [])

    @property
    def yearly(self) -> list[YearlyTradeStat]:
        """화면이 그리는 연도표: 기본통계는 달력연도 참고표, 필터는 필터 결과 표본."""
        response = self.result.response
        return response.by_year_calendar_reference if self.basic else response.by_year

    def totals(self, axis: str) -> dict[str, StatsResult | int]:
        """축별 합계. 필터 응답에는 단독 차원 통계가 없어 화면처럼 셀 건수만 더한다."""
        response = self.result.response
        given = response.by_zone if axis == "zone_type" else response.by_land_category
        order = self.rows if axis == "zone_type" else self.cols
        if self.basic and given:
            return {label: given[label] for label in order if label in given}
        counts = Counter()
        for cell in self.cells:
            counts[getattr(cell, axis)] += cell.stats.count
        return {label: counts[label] for label in order}


def matrix_view(result: LandResult) -> MatrixView:
    response = result.response
    # 용도지역 축이면 응답에서 row_axis 키가 빠진다.
    row_axis = response.row_axis or "zone"
    matrix_mode = response.matrix_mode if isinstance(result.query, BasicQuery) else response.request.matrix_mode
    cells = [cell for cell in response.matrix if cell.stats.count > 0]
    row_counts, col_counts = Counter(), Counter()
    for cell in cells:
        row_counts[cell.zone_type] += cell.stats.count
        col_counts[cell.land_category] += cell.stats.count
    group_order = [group.label for group in response.zone_groups or []]

    def row_key(label: str) -> tuple[int, int, str]:
        group = group_order.index(label) if label in group_order else len(group_order)
        return group, -row_counts[label], label

    rows = sorted(row_counts, key=row_key)
    cols = sorted(col_counts, key=lambda label: (-col_counts[label], label))
    row_rank = {label: index for index, label in enumerate(rows)}
    col_rank = {label: index for index, label in enumerate(cols)}
    cells.sort(key=lambda cell: (row_rank[cell.zone_type], col_rank[cell.land_category]))
    return MatrixView(result, row_axis, matrix_mode, cells, rows, cols)


# 기본통계는 마트·원장 재집계 모두 지분·이상치를 거르지 않고 해제 거래만 뺀다.
# 근거: pipeline/build_stats_v2.py·build_upper_stats_v2.py, routers/free_v2.py·upper_stats.py의 거래 조건.
_CANCELLED_EXCLUDED = "해제 거래 제외"
_BASIC_CONDITIONS = ("지분거래 포함", "이상치 제외 안 함", _CANCELLED_EXCLUDED)


def _listed_filters(view: MatrixView) -> list[tuple[str, list[str], int]]:
    """(필터 이름, 서버 목록에 있는 값, 목록 밖 값 수). 목록 밖 글자는 브라우저 값이라 옮기지 않는다."""
    request, response = view.result.response.request, view.result.response
    compositions = [cell.zone_composition for cell in view.cells] + list((response.zone_group_composition or {}).values())
    zones = _ZONES.union(view.rows, *(composition or {} for composition in compositions))
    result = []
    for label, values, known in (
        ("용도지역", request.zone_types, zones),
        ("지목", request.land_categories, _JIMOKS.union(view.cols)),
        ("도로조건", request.road_conditions, ROAD_CONDITIONS),
        ("면적구분", request.area_categories, AREA_CATEGORIES),
        ("거래유형", request.deal_types, DEAL_TYPES),
    ):
        listed = [value for value in values or [] if value in known]
        result.append((label, listed, len(values or []) - len(listed)))
    return result


def unlisted_filter_counts(view: MatrixView) -> list[int]:
    """근거 글에 "목록 밖 값 N개"로 적힌 숫자."""
    return [] if view.basic else [unlisted for _, _, unlisted in _listed_filters(view) if unlisted]


def filter_conditions(view: MatrixView) -> list[str]:
    """서버가 실제로 쓴 요청의 기간 말고 다른 조건. 화면 필터 이름을 쓰고, 걸지 않은 조건도 적는다."""
    request: PaidAnalysisRequest = view.result.response.request
    parts: list[str] = []
    for label, listed, unlisted in _listed_filters(view):
        names = listed + ([f"목록 밖 값 {unlisted}개"] if unlisted else [])
        parts.append(f"{label} {'·'.join(names) or '전체'}")
    low, high = request.area_sqm_min, request.area_sqm_max
    bounds = [f"{low:,g}㎡ 이상" if low is not None else "", f"{high:,g}㎡ 이하" if high is not None else ""]
    parts.append("계약면적 " + (" ".join(bound for bound in bounds if bound) or "전체"))
    parts.append("지분거래 " + ("제외" if request.exclude_partial else "포함"))
    parts.append("이상치 제외" + (
        f"(IQR {request.outlier_iqr_multiplier:g}배)" if request.exclude_outlier else " 안 함"
    ))
    parts.append(_CANCELLED_EXCLUDED)
    return parts


def _period(view: MatrixView) -> dict[str, Any]:
    response = view.result.response
    if view.basic:
        return {
            "방식": f"롤링 {response.window_years}년",
            "기준월": f"{response.as_of_month:%Y-%m}",
            "계약일": f"{response.period_start} ~ {response.period_end}",
        }
    request = response.request
    if request.rolling_matrix_period_start and request.rolling_matrix_period_end:
        return {"계약일": f"{request.rolling_matrix_period_start} ~ {request.rolling_matrix_period_end}"}
    if request.years:
        return {"계약연도": "·".join(str(year) for year in request.years)}
    if request.year_from is not None or request.year_to is not None:
        return {"계약연도": f"{request.year_from or ''} ~ {request.year_to or ''}"}
    return {"계약연도": "제한 없음"}


def _composition(composition: dict[str, int] | None, order: list[str]) -> str:
    """화면 표기(formatZoneComposition): 군 정의 순서, 없는 값은 뒤에 이름순."""
    counts = {zone: count for zone, count in (composition or {}).items() if count > 0}
    zones = sorted(counts, key=lambda zone: (order.index(zone) if zone in order else len(order), zone))
    return " · ".join(f"{zone} {counts[zone]:,}" for zone in zones)


def _stat_line(labels: list[str], stats: StatsResult | int, composition: str | None) -> str:
    if isinstance(stats, int):
        values = [f"{stats:,}", *[""] * len(PRICE_FIELDS), ""]
    else:
        values = [
            f"{stats.count:,}",
            *(_price(getattr(stats, name)) for name in PRICE_FIELDS),
            "충족" if stats.count >= MIN_RELIABLE_COUNT else "미달",
        ]
    if composition is not None:
        values.append(composition)
    return "|".join([*(label.replace("|", " ") for label in labels), *values])


def build_text(
    view: MatrixView, context: dict[str, Any], comparison_line: str, cell_data: land_cell.CellData | None = None
) -> tuple[str, str, list[dict[str, Any]]]:
    """근거 글, 질문 머리말, 그 글에 실제로 넣은 블록 목록."""
    response = view.result.response
    grouped = view.row_axis == "zone_group"
    mode = f"{view.row_name}×{view.col_name}"
    state: dict[str, Any] = {
        "결과 종류": "기본통계" if view.basic else "필터 결과",
        "지역": view.result.region.label,
        "지역 수": view.result.region_count,
        "기간": _period(view),
        "모드": mode,
    }
    outlier = False
    if view.basic:
        state["필터 조건"] = list(_BASIC_CONDITIONS)
    else:
        state["필터 조건"] = [scrub_text(part) for part in filter_conditions(view)]
        state["필터 입력 변경 후 미실행"] = (context.get("facts") or {}).get("filters_changed") is True
        outlier = response.request.exclude_outlier
    count = len(view.cells)
    lines = [
        "현재 화면 상태(토지 기본통계 매트릭스): " + json.dumps(state, ensure_ascii=False, separators=(",", ":")),
        f"근거에 포함된 화면 자료: 매트릭스({mode}) 거래 있는 셀 {count:,}개 — 서버 재계산, "
        f"{view.row_name}별·{view.col_name}별 합계, 전체 합계, 연도표. "
        "포함되지 않음: 거래 행, 셀 연도별 모달, 회귀.",
    ]
    zones_by_group: dict[str, list[str]] = {}
    if grouped:
        zones_by_group = {group.label: list(group.zones) for group in view.zone_groups}
        lines.append("용도군 구성: " + " / ".join(
            f"{group.label}={_OTHER_MEMBERS if group.key == 'other' else '·'.join(group.zones)}"
            for group in view.zone_groups
        ))
    if view.matrix_mode == "group":
        lines.append("지목군 구성: " + " / ".join(
            f"{label}={'·'.join(JIMOK_GROUP_MEMBERS[code]) if code in JIMOK_GROUP_MEMBERS else _OTHER_MEMBERS}"
            for code, label in JIMOK_GROUP_ORDER
        ))
    lines.append(
        f"매트릭스 분류 범위: 행 {' / '.join(view.rows)}, 열 {' / '.join(view.cols)}. "
        "범위 안 조합 중 줄이 없는 셀은 거래 0건."
    )
    lines.append(f"신뢰 기준: 거래 {MIN_RELIABLE_COUNT}건 이상.")
    if outlier:
        lines.append("이상치 제외: 전체·연도·셀마다 따로 제외해 건수 합이 서로 다를 수 있음.")
    lines += [
        "화면 대조: " + comparison_line,
        "AI2 실행 조건: 계산·코드 실행 도구 없음. 근거 통계는 서버가 계산한 값.",
        "",
        f"매트릭스 셀(거래 있는 셀 {count:,}개):",
        f"{view.row_name}|{view.col_name}|{_STAT_HEADER}" + ("|구성(용도지역별 건수)" if grouped else ""),
    ]
    for cell in view.cells:
        composition = _composition(cell.zone_composition, zones_by_group.get(cell.zone_type, [])) if grouped else None
        lines.append(_stat_line([cell.zone_type, cell.land_category], cell.stats, composition))

    row_compositions = response.zone_group_composition or {}
    for axis, name in (("zone_type", view.row_name), ("land_category", view.col_name)):
        totals = view.totals(axis)
        counts_only = any(isinstance(stats, int) for stats in totals.values())
        with_composition = grouped and axis == "zone_type"
        lines += [
            "",
            f"{name}별 합계" + ("(셀 건수의 합, 가격 통계는 화면에 없음):" if counts_only else ":"),
            f"{name}|{_STAT_HEADER}" + ("|구성(용도지역별 건수)" if with_composition else ""),
        ]
        for label, stats in totals.items():
            composition = (
                _composition(row_compositions.get(label), zones_by_group.get(label, [])) if with_composition else None
            )
            lines.append(_stat_line([label], stats, composition))
    lines += ["", "전체 합계:", _STAT_HEADER, _stat_line([], response.total, None)]

    note = (
        "달력연도 전체, 셀 표본과 기간이 다름" if view.basic else "필터 결과 표본, 화면 위쪽 연도표와 다름"
    )
    lines += ["", f"연도표({note}):", "연도|건수|총거래액(억)|총면적(만㎡)|단가(만원/㎡)"]
    for row in view.yearly:
        lines.append("|".join([
            str(row.year), f"{row.count:,}",
            f"{scaled_10k(row.total_price_10k_sum):,.1f}", f"{scaled_10k(row.area_sqm_sum):,.1f}",
            _price(row.unit_price_per_sqm),
        ]))
    blocks = [
        {"name": "screen_state"},
        {"name": "matrix_cells", "count": count, "row_axis": view.row_axis, "matrix_mode": view.matrix_mode},
        {"name": "totals"},
        {"name": "yearly", "count": len(view.yearly)},
    ]
    if cell_data is None:
        return "\n".join(lines), "사용자 질문:\n", blocks
    # 셀 블록은 기존 근거 글 뒤에 붙인다(셀이 없으면 위 글과 바이트까지 같다).
    lines += cell_lines(view, cell_data)
    blocks.append({
        "name": "cell", "status": cell_data.status, "total": cell_data.total, "sent": cell_data.sent,
        "count": cell_data.matrix_count,
    })
    return "\n".join(lines), "사용자 질문:\n", blocks


_CELL_NOTES = {
    land_cell.ABSENT: "선택한 셀이 서버가 다시 계산한 매트릭스에 없거나 거래 0건이라 거래 행을 붙이지 않음(매트릭스 통계는 그대로)",
    land_cell.TIMEOUT: "셀 거래 조회가 시간 안에 끝나지 않아 행을 붙이지 않음(매트릭스 통계는 그대로)",
    land_cell.FAILED: "셀 거래 조회에 실패해 행을 붙이지 않음(매트릭스 통계는 그대로)",
    land_cell.EMPTY: "셀 거래 0건(조건·이상치 제외를 적용한 뒤 남은 거래 없음)이라 거래 행이 없음(매트릭스 통계는 그대로)",
}


def _cell_conditions(view: MatrixView) -> str:
    if view.basic:
        return "이상치 제외 안 함, 지분거래 포함, 해제 거래 제외"
    request = view.result.response.request
    outlier = (
        f"이상치 제외 켬(IQR {request.outlier_iqr_multiplier:g}배, 셀 안에서 따로 제외해 전체·연도표 합과 다를 수 있음)"
        if request.exclude_outlier else "이상치 제외 안 함"
    )
    return f"{outlier}, 지분거래 {'제외' if request.exclude_partial else '포함'}, 해제 거래 제외"


def cell_lines(view: MatrixView, cell: land_cell.CellData) -> list[str]:
    """셀 블록: 머리(사실만), 받은 행 CSV, 서버가 정렬한 표. 셀 이름은 서버 매트릭스에 있는 칸일 때만 적는다."""
    lines = ["", "열린 셀 모달의 거래 자료(위 매트릭스 근거에 더해짐):"]
    if cell.status == land_cell.ABSENT:
        lines.append(_CELL_NOTES[cell.status])
        return lines
    name = f"{view.row_name} {scrub_text(cell.key.zone_type)} × {view.col_name} {scrub_text(cell.key.land_category)}"
    lines.append(f"셀: {name}. 매트릭스 count {cell.matrix_count:,}건.")
    if cell.status == land_cell.BIG:
        lines.append(
            f"이 셀은 거래 {cell.matrix_count:,}건이라 거래 행을 붙이지 않음(매트릭스 통계는 그대로)."
        )
        return lines
    if cell.status != land_cell.ROWS:
        lines.append(_CELL_NOTES[cell.status] + ".")
        return lines
    same = cell.matrix_count == cell.total
    lines.append(
        f"셀 거래 {cell.total:,}건" + (" — 매트릭스 count = 거래 목록 = 연도(구간) 탭 합." if same
                                        else f"(매트릭스 count {cell.matrix_count:,}건과 다름).")
    )
    lines.append("적용 조건: " + _cell_conditions(view) + ".")
    if cell.sent < cell.total:
        extra = cell.sent - cell.recent
        lines.append(
            f"받은 행 {cell.sent:,}건(셀 거래 {cell.total:,}건 중): 계약 연월이 최근인 순(같은 달 안은 화면 거래 목록 순서) {cell.recent:,}건"
            + (f"과 아래 서버 정렬 표에만 나온 거래 {extra:,}건." if extra else ".")
        )
    else:
        lines.append(f"받은 행 {cell.sent:,}건(셀 거래 전부), 계약 연월이 최근인 순(같은 달 안은 화면 거래 목록 순서).")
    lines.append("셀 전체 기준: 화면 거래 목록 안의 표 필터·정렬은 반영하지 않음. 위 「포함되지 않음」의 거래 행은 이 셀에 한해 아래에 있음.")
    if cell.distinct_land_category <= 1 and view.matrix_mode == "group":
        lines.append("지목 칸은 셀 안에서 모두 같아 행에서 뺌.")
    if cell.distinct_zone_type <= 1 and view.row_axis == "zone_group":
        lines.append("용도지역 칸은 셀 안에서 모두 같아 행에서 뺌.")
    lines += [
        "",
        f"셀 계약연도별 건수(달력연도, 셀 거래 {cell.total:,}건 기준): "
        + ", ".join(f"{year} {count:,}건" for year, count in cell.by_year),
        *(f"셀 안 {label}별 건수: " + ", ".join(f"{value} {count:,}" for value, count in values)
          for label, values in cell.groups),
        "",
        "셀 거래 행(행 번호는 1부터, 지번·원장 식별자는 뺌):",
        land_cell.csv_text(cell),
        "",
        f"서버 정렬 표(셀 전체 {cell.total:,}건에서 정렬한 상위 {land_cell.SORT_TOP}건, 행 번호는 위 행 번호):",
        *land_cell.table_text(cell),
    ]
    if cell.sub_tables:
        labels = "·".join(label for label, _ in cell.groups)
        lines += [
            f"셀 안 {labels}별 서버 정렬 표(셀 전체에서 값마다 따로 정렬, 최대 {land_cell.SUB_TOP}건):",
            *land_cell.sub_table_text(cell),
        ]
    return lines
