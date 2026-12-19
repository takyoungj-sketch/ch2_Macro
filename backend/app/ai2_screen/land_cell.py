"""토지 셀 모달(연도별·거래 목록 등)이 열려 있을 때 그 셀의 거래 행을 모델 근거에 붙인다.

서버가 셀 요청 본문을 직접 만든다(브라우저의 모달 본문은 받지 않는다). 행은 화면 거래 목록과 같은 함수
`paid._fetch_matrix_cell_filtered_transactions`를 부르기만 한다. 새로 집계하지 않는다.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.routers import paid
from app.schemas import MatrixYearlyRequest

from . import land_query
from .land_query import BasicQuery, CellKey, LandResult

log = logging.getLogger(__name__)

# 매트릭스 count가 이보다 크면 행을 가져오지 않는다(행당 약 8~10ms, 3,000건 약 25~30초).
CELL_BIG = 3_000
# 모델이 받는 행의 상한(복합 회귀와 같다).
CELL_ROW_LIMIT = 1_800
# 셀 조회 마감은 재계산 마감(LandResult.deadline)의 남은 시간이다. 마감이 없는 경로에서만 이 값을 쓴다.
CELL_SECONDS_WITHOUT_DEADLINE = 30.0
SORT_TOP = 10
# 셀 안에서 값이 둘 이상인 칸(용도지역·지목)은 값마다 단가 순 표를 더 둔다.
SUB_TOP = 5
SUB_DIMENSIONS: tuple[tuple[str, str], ...] = (("용도지역", "zone_type"), ("지목", "land_category"))

# 상태: rows(행 있음) | absent(서버 매트릭스에 셀 없음·0건) | big | timeout | empty(셀 거래 0건) | failed
ROWS, ABSENT, BIG, TIMEOUT, EMPTY, FAILED = "rows", "absent", "big", "timeout", "empty", "failed"

# 정렬 표: (이름, 행 키, 내림차순, 표시 칸 자릿수)
SORT_TABLES: tuple[tuple[str, str, bool], ...] = (
    ("단가 높은 순(만원/㎡)", "unit_price", True),
    ("단가 낮은 순(만원/㎡)", "unit_price", False),
    ("면적 큰 순(㎡)", "area", True),
    ("면적 작은 순(㎡)", "area", False),
    ("금액 큰 순(만원)", "price", True),
)
_DECIMALS = {"area": 2, "price": 1, "unit_price": 1}


@dataclass(frozen=True)
class CellData:
    """셀 거래 행 조회 결과. 모델 행은 최근 계약 순이며 행 번호는 1부터 서버가 붙인다."""

    key: CellKey
    status: str
    matrix_count: int = 0
    # 셀 전체(서버가 가져온 전부) 건수. 행을 가져오지 않았으면 0.
    total: int = 0
    # 모델이 받은 행.
    rows: list[dict[str, Any]] = field(default_factory=list)
    recent: int = 0
    # 서버 정렬 표: 이름 -> [(행 번호, 값)]
    tables: list[tuple[str, list[tuple[int, float]]]] = field(default_factory=list)
    by_year: list[tuple[int, int]] = field(default_factory=list)
    # 하위 분류별 건수: 칸 이름 -> [(값, 셀 전체 건수)]. 값이 하나뿐인 칸은 넣지 않는다.
    groups: list[tuple[str, list[tuple[str, int]]]] = field(default_factory=list)
    # 하위 분류별 단가 정렬 표: 이름 -> [(행 번호, 단가)]
    sub_tables: list[tuple[str, list[tuple[int, float]]]] = field(default_factory=list)
    distinct_land_category: int = 0
    distinct_zone_type: int = 0
    lots: tuple[str, ...] = ()
    seconds: float = 0.0

    @property
    def sent(self) -> int:
        return len(self.rows)


def rounded(value: float | None, kind: str) -> float | None:
    if value is None:
        return None
    return round(float(value), _DECIMALS[kind])


def shown(value: float | None, kind: str) -> str:
    """모델 행에 적는 숫자. 검증 대조값(`rounded`)과 같은 자릿수."""
    number = rounded(value, kind)
    if number is None:
        return ""
    return f"{number:.{_DECIMALS[kind]}f}".rstrip("0").rstrip(".")


def _codes_upper(db: Session, level: str, code: str) -> list[str]:
    """시도·시(city) 코드는 `region_codes` 표의 활성 법정동·리 코드로 만든다(화면도 같은 목록을 보낸다)."""
    column = {
        "sido": "sido_code::text = :c",
        "sigungu": "sigungu_code::text = :c",
        "eupmyeondong": "eupmyeondong_code::text = :c",
        "city": "(floor(nullif(btrim(sigungu_code::text),'')::numeric/10)*10)::int::text = ltrim(:c,'0')",
    }[level]
    rows = db.execute(
        text(f"select distinct btrim(beopjungri_code::text) from region_codes where {column} and coalesce(is_active,true)"),
        {"c": code},
    ).fetchall()
    return sorted(row[0] for row in rows)


def server_body(db: Session, result: LandResult, key: CellKey) -> MatrixYearlyRequest:
    """서버가 만든 셀 요청 본문(실측 AI2-013 §B-1: 화면 본문과 거래 id·순서가 같았다)."""
    query, response = result.query, result.response
    if not isinstance(query, BasicQuery):
        body = query.request.model_dump()
        body["region_selections"] = None
        # 분석 기반 캐시 키는 쓰지 않는다(그 확인이 표 만들기를 먼저 하므로 읽기 전용 연결에서 못 쓴다).
        body["base_cache_key"] = None
        body.update(zone_type=key.zone_type, land_category=key.land_category)
        return MatrixYearlyRequest(**body)
    if query.route == "upper" and query.level in ("sigungu", "eupmyeondong"):
        selections, codes = [{"scope_type": query.level, "code": query.region_codes[0]}], None
    elif query.route == "upper":
        selections, codes = None, _codes_upper(db, query.level, query.region_codes[0])
    else:
        selections = None
        codes = [item.strip() for item in response.beopjungri_code.split(",") if item.strip()]
    body: dict[str, Any] = dict(
        basic_stats_cell=True, region_selections=selections, region_codes=codes,
        rolling_matrix_period_start=response.period_start, rolling_matrix_period_end=response.period_end,
        rolling_bucket_count=response.window_years, rolling_stats_reference_date=response.stats_reference_date,
        year_from=None, year_to=None, years=None, base_cache_key=None,
        exclude_partial=False, exclude_outlier=False, outlier_iqr_multiplier=3.0,
        zone_type=key.zone_type, land_category=key.land_category, matrix_mode=query.matrix_mode,
    )
    if query.row_axis == "zone_group":
        body["row_axis"] = "zone_group"
    return MatrixYearlyRequest(**body)


def load_cell(db: Session, result: LandResult, key: CellKey, matrix_count: int | None) -> CellData:
    """셀 행을 가져온다. 어떤 경우에도 예외로 답 전체를 막지 않는다(사유를 상태로 돌려준다)."""
    if not matrix_count:
        return CellData(key, ABSENT)
    if matrix_count > CELL_BIG:
        return CellData(key, BIG, matrix_count=matrix_count)
    # 재계산이 쓰고 남은 시간 전부.
    seconds = (result.deadline - time.monotonic()) if result.deadline else CELL_SECONDS_WITHOUT_DEADLINE
    if seconds <= 0:
        return CellData(key, TIMEOUT, matrix_count=matrix_count)
    started = time.monotonic()
    deadline = started + seconds
    try:
        with land_query._deadline_session(db, deadline) as session:
            body = server_body(session, result, key)
            fetched = paid._fetch_matrix_cell_filtered_transactions(body, session, trait_enrich=False)
        if time.monotonic() >= deadline:
            raise land_query._DeadlineExceeded
    except HTTPException as exc:
        if exc.status_code == 404:
            return CellData(key, EMPTY, matrix_count=matrix_count)
        log.warning("AI2 land cell rows failed: HTTPException %s", exc.status_code)
        return CellData(key, FAILED, matrix_count=matrix_count)
    except Exception as exc:  # 통계 함수가 취소 오류를 다른 오류로 바꿀 수 있어 남은 시간도 본다.
        timed_out = (
            time.monotonic() >= deadline or isinstance(exc, land_query._DeadlineExceeded) or land_query._is_cancelled(exc)
        )
        log.warning("AI2 land cell rows failed: %s timed_out=%s", type(exc).__name__, timed_out)
        return CellData(key, TIMEOUT if timed_out else FAILED, matrix_count=matrix_count)
    return build_cell(key, matrix_count, fetched, round(time.monotonic() - started, 2))


def _sort_key(kind: str) -> str:
    return {"unit_price": "unit_price_per_sqm", "area": "area_sqm", "price": "total_price_10k"}[kind]


def _sub_picks(fetched: list[dict[str, Any]]) -> tuple[list, list[tuple[str, list[int]]]]:
    """값이 둘 이상인 칸의 (값별 건수, 값별 단가 순 표의 행 위치). 같은 단가는 최근 계약이 먼저(안정 정렬)."""
    groups, picked = [], []
    for label, field_name in SUB_DIMENSIONS:
        members: dict[str, list[int]] = {}
        for index, row in enumerate(fetched):
            members.setdefault(str(row.get(field_name) or "미표시"), []).append(index)
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda value: (-len(members[value]), value))
        groups.append((label, [(value, len(members[value])) for value in ordered]))
        for value in ordered:
            priced = [index for index in members[value] if fetched[index].get("unit_price_per_sqm") is not None]
            for title, descending in (("높은", True), ("낮은", False)):
                best = sorted(priced, key=lambda index: fetched[index]["unit_price_per_sqm"], reverse=descending)
                picked.append((f"{value} 단가 {title} 순(만원/㎡)", best[:SUB_TOP]))
    return groups, picked


def build_cell(key: CellKey, matrix_count: int, fetched: list[dict[str, Any]], seconds: float = 0.0) -> CellData:
    """가져온 셀 전체 행(최근 계약 순)에서 서버 정렬 표와 모델 행을 만든다."""
    total = len(fetched)
    # 서버 정렬 표: 셀 전체에서 정렬한다. 같은 값은 최근 계약이 먼저(안정 정렬).
    picked: list[tuple[str, list[int]]] = []
    for name, kind, descending in SORT_TABLES:
        field_name = _sort_key(kind)
        indexed = [(index, row[field_name]) for index, row in enumerate(fetched) if row.get(field_name) is not None]
        indexed.sort(key=lambda item: -item[1] if descending else item[1])
        picked.append((name, [index for index, _ in indexed[:SORT_TOP]]))
    groups, sub_picked = _sub_picks(fetched)
    in_tables = {index for _, indexes in picked + sub_picked for index in indexes}
    # 표에 나온 거래는 받은 행에 꼭 넣고, 남는 자리를 최근 계약 순으로 채운다.
    if total <= CELL_ROW_LIMIT:
        chosen = list(range(total))
        recent = total
    else:
        recent = CELL_ROW_LIMIT - len(in_tables)
        chosen = sorted(in_tables | set(range(recent)))
        # 표에 있는 거래가 최근 구간과 겹치면 최근 구간을 그만큼 넓힌다(받은 행은 늘 상한).
        while len(chosen) < CELL_ROW_LIMIT:
            recent += 1
            chosen = sorted(in_tables | set(range(recent)))
    number_of = {index: position + 1 for position, index in enumerate(chosen)}
    rows = [_model_row(number_of[index], fetched[index]) for index in chosen]
    tables = [
        (name, [(number_of[index], rounded(fetched[index][_sort_key(kind)], kind)) for index in indexes])
        for (name, kind, _), (_, indexes) in zip(SORT_TABLES, picked)
    ]
    sub_tables = [
        (name, [(number_of[index], rounded(fetched[index]["unit_price_per_sqm"], "unit_price")) for index in indexes])
        for name, indexes in sub_picked
    ]
    years = Counter(
        row["contract_year"] for row in fetched if row.get("contract_year") is not None
    )
    lots = tuple(sorted({
        str(row["lot_display"]).strip() for row in fetched
        if row.get("lot_display") and any(char.isdigit() or char == "산" for char in str(row["lot_display"]))
    }))
    return CellData(
        key=key, status=ROWS, matrix_count=matrix_count, total=total, rows=rows, recent=min(recent, total),
        tables=tables, by_year=sorted(years.items()), groups=groups, sub_tables=sub_tables,
        distinct_land_category=len({row.get("land_category") for row in fetched}),
        distinct_zone_type=len({row.get("zone_type") for row in fetched}),
        lots=lots, seconds=seconds,
    )


def _date(row: dict[str, Any]) -> str:
    value = row.get("contract_date")
    if value is not None:
        return value.isoformat() if hasattr(value, "isoformat") else str(value)[:10]
    return f"{row['contract_year']}-{int(row['contract_month']):02d}"


def _partial(row: dict[str, Any]) -> str:
    label = (row.get("partial_ownership_label") or "").strip()
    if label:
        return label
    return "지분" if row.get("is_partial_ownership") else "-"


def _model_row(number: int, row: dict[str, Any]) -> dict[str, Any]:
    """모델에 줄 행. id·지번·원장 보강 칸은 넣지 않는다(지번은 대조표용 `lot_number`로만 따로 둔다)."""
    return {
        "row_no": number,
        "date": _date(row),
        "sigungu": row.get("sigungu_name") or "",
        "eupmyeondong": row.get("eupmyeondong_name") or "",
        "ri": row.get("beopjungri_name") or "",
        "area": rounded(row.get("area_sqm"), "area"),
        "price": rounded(row.get("total_price_10k"), "price"),
        "unit_price": rounded(row.get("unit_price_per_sqm"), "unit_price"),
        "road": row.get("road_condition") or "",
        "partial": _partial(row),
        "deal": row.get("deal_type") or "",
        "land_category": row.get("land_category") or "",
        "zone_type": row.get("zone_type") or "",
        "_lot": row.get("lot_display"),
    }


def model_row_lookup(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """답 검증이 읽는 값. 모델 CSV와 같은 자릿수이며 복합과 같은 칸 이름을 쓴다."""
    return {
        row["row_no"]: {
            "contract_date": row["date"],
            "price": row["price"],
            "land_area": row["area"],
            "unit_price_land": row["unit_price"],
            "region": " ".join(part for part in (row["eupmyeondong"], row["ri"]) if part) or None,
            "transaction_type": row["deal"] or None,
            "partial_ownership": row["partial"],
        }
        for row in rows
    }


def answer_row_lookup(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """응답 `row_lookup`(답에 나온 행만): 검증 칸 + 지번(가린 모양 그대로). 원장 id는 두지 않는다."""
    lookup = model_row_lookup(rows)
    for row in rows:
        lookup[row["row_no"]]["lot_number"] = row.get("_lot") or None
    return lookup


def csv_text(cell: CellData) -> str:
    """받은 행 CSV. 지목·용도지역 칸은 셀 안에서 값이 갈릴 때만 넣는다."""
    with_land = cell.distinct_land_category > 1
    with_zone = cell.distinct_zone_type > 1
    headers = ["행", "계약일", "시군구", "읍면동", "리", "면적㎡", "금액만원", "단가만원/㎡", "도로조건", "지분", "거래유형"]
    if with_land:
        headers.append("지목")
    if with_zone:
        headers.append("용도지역")
    lines = ["|".join(headers)]
    for row in cell.rows:
        values = [
            str(row["row_no"]), row["date"], row["sigungu"], row["eupmyeondong"], row["ri"],
            shown(row["area"], "area"), shown(row["price"], "price"), shown(row["unit_price"], "unit_price"),
            row["road"], row["partial"], row["deal"],
        ]
        if with_land:
            values.append(row["land_category"])
        if with_zone:
            values.append(row["zone_type"])
        lines.append("|".join(str(value).replace("|", " ") for value in values))
    return "\n".join(lines)


def table_text(cell: CellData) -> list[str]:
    lines: list[str] = []
    for name, entries in cell.tables:
        lines.append(f"{name}:")
        kind = next(kind for title, kind, _ in SORT_TABLES if title == name)
        lines.append("순위|행|값")
        lines += [f"{rank}|{number}|{shown(value, kind)}" for rank, (number, value) in enumerate(entries, 1)]
    return lines


def sub_table_text(cell: CellData) -> list[str]:
    lines: list[str] = []
    for name, entries in cell.sub_tables:
        lines.append(f"{name}:")
        lines.append("순위|행|값")
        lines += [f"{rank}|{number}|{shown(value, 'unit_price')}" for rank, (number, value) in enumerate(entries, 1)]
    return lines


def cell_numbers(cell: CellData) -> list[float]:
    """근거 글에 적힌 건수(답 검증이 근거 숫자로 받는다)."""
    numbers: list[float] = [CELL_BIG, CELL_ROW_LIMIT, SORT_TOP, cell.matrix_count, cell.total, cell.sent, cell.recent]
    for year, count in cell.by_year:
        numbers.extend((year, count))
    for _, values in cell.groups:
        numbers.extend(count for _, count in values)
    if cell.groups:
        numbers.append(SUB_TOP)
    return numbers
