"""토지 매트릭스 화면의 조회 조건 검증과 서버 재계산.

통계는 화면이 부르는 함수(기본통계 3개, 필터 분석)를 그대로 불러 얻는다. 여기서 새로 집계하지 않는다.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Iterator, Literal, Optional, Union

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.routers import free_v2, paid, upper_stats
from app.schemas import (
    FreeStatsV2BulkRequest,
    FreeStatsV2Response,
    PaidAnalysisRequest,
    PaidAnalysisResponse,
    RegionLevel,
    UpperStatsV2Response,
)
from app.v2_stats_windows import stats_ui_reference_date

from .schemas import ScreenLoadError

log = logging.getLogger(__name__)

RECALC_SECONDS = 60.0
MAX_BULK_CODES = 200
# 전국 법정동·리(2026-12 로컬 활성 18,865곳)를 모두 골라도 들어가는 값.
MAX_FILTER_CODES = 25_000
_MAX_FILTER_VALUES = 200
_CODE_LENGTH = {"sido": 2, "sigungu": 5, "city": 5, "eupmyeondong": 8}

BasicResponse = Union[FreeStatsV2Response, UpperStatsV2Response]


class BasicQuery(BaseModel):
    """기본통계: 화면이 마지막으로 받은 응답의 조건."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["basic"]
    route: Literal["upper", "single", "bulk"]
    level: Optional[RegionLevel] = None
    region_codes: list[Annotated[str, StringConstraints(pattern=r"^[0-9]{2,10}$")]] = Field(
        min_length=1, max_length=MAX_BULK_CODES
    )
    window_years: Literal[3, 5, 7]
    as_of_month: date
    matrix_mode: Literal["category", "group"]
    row_axis: Literal["zone", "zone_group"] = "zone"

    @model_validator(mode="after")
    def _route_matches_codes(self) -> "BasicQuery":
        if self.as_of_month.day != 1:
            raise ValueError("as_of_month")
        if (self.route == "upper") != (self.level is not None):
            raise ValueError("level")
        if self.route != "bulk" and len(self.region_codes) != 1:
            raise ValueError("region_codes")
        length = _CODE_LENGTH[self.level] if self.level else 10
        if any(len(code) != length for code in self.region_codes):
            raise ValueError("region_codes")
        return self


class FilteredQuery(BaseModel):
    """필터 결과: 서버가 돌려준 실행 요청. 지역은 법정동·리 코드 목록으로만 받는다."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["filtered"]
    request: PaidAnalysisRequest

    @model_validator(mode="after")
    def _limits(self) -> "FilteredQuery":
        request = self.request
        codes = request.region_codes or []
        if request.region_selections or not 1 <= len(codes) <= MAX_FILTER_CODES:
            raise ValueError("region_codes")
        if any(len(code) != 10 or not (code.isascii() and code.isdigit()) for code in codes):
            raise ValueError("region_codes")
        for values in (
            request.years, request.road_conditions, request.area_categories,
            request.land_categories, request.zone_types, request.deal_types,
        ):
            if values and (len(values) > _MAX_FILTER_VALUES or any(len(str(value)) > 60 for value in values)):
                raise ValueError("filters")
        return self


Query = Union[BasicQuery, FilteredQuery]


def parse_query(scope: dict) -> Query:
    """조회 조건을 검증한다. 받은 값은 오류 문구에 되풀이하지 않는다."""
    model = {"basic": BasicQuery, "filtered": FilteredQuery}.get(scope.get("kind")) if _is_text(scope.get("kind")) else None
    if model is None:
        raise HTTPException(422, "토지 화면 조회 조건이 올바르지 않습니다.")
    try:
        query = model.model_validate(scope)
    except ValidationError:
        raise HTTPException(422, "토지 화면 조회 조건이 올바르지 않습니다.") from None
    if isinstance(query, FilteredQuery):
        # 화면과 같은 규칙(연도 칩·면적 직접 범위 우선)으로 실제 실행 조건을 정한다.
        query.request = paid._effective_paid_request(query.request)
    return query


def _is_text(value: object) -> bool:
    return isinstance(value, str)


@dataclass(frozen=True)
class LandResult:
    """서버가 다시 계산한 화면 응답."""

    query: Query
    response: Union[BasicResponse, PaidAnalysisResponse]
    region_count: int
    cache_hit: bool = False


class _DeadlineExceeded(Exception):
    pass


@contextmanager
def _deadline_session(db: Session, deadline: float) -> Iterator[Session]:
    """남은 시간을 문장마다 `statement_timeout`으로 거는 세션.

    시간이 다 되면 DB가 쿼리를 멈춘다. SET LOCAL이라 트랜잭션이 끝나면 풀리고 공용 연결에 남지 않는다.
    """
    with db.get_bind().connect() as connection:

        def limit(conn, cursor, statement, parameters, context, executemany) -> None:
            left_ms = int((deadline - time.monotonic()) * 1000)
            if left_ms <= 0:
                raise _DeadlineExceeded
            cursor.execute(f"SET LOCAL statement_timeout = {left_ms}")

        event.listen(connection, "before_cursor_execute", limit)
        with Session(bind=connection, autoflush=False) as session:
            yield session


def recalculate(db: Session, query: Query, *, gate: str) -> LandResult:
    """화면과 같은 함수로 다시 계산한다. 실패하면 모델을 부르지 않도록 ScreenLoadError를 낸다."""
    deadline = time.monotonic() + RECALC_SECONDS
    try:
        with _deadline_session(db, deadline) as session:
            result = _basic(session, query) if isinstance(query, BasicQuery) else _filtered(session, query, gate)
        if time.monotonic() >= deadline:
            raise _DeadlineExceeded
        return result
    except Exception as exc:
        # 통계 함수가 취소 오류를 삼키거나 다른 오류로 바꿀 수 있어 남은 시간도 본다.
        timed_out = time.monotonic() >= deadline or isinstance(exc, _DeadlineExceeded) or _is_cancelled(exc)
        # SQL·지역 코드가 든 오류 글은 남기지 않는다.
        log.warning("AI2 land recalculation failed: %s timed_out=%s", type(exc).__name__, timed_out)
        if timed_out:
            raise ScreenLoadError(504, "screen_data_timeout", "화면 통계 재계산이 시간 안에 끝나지 않았습니다.") from None
        raise ScreenLoadError(500, "screen_data_failed", "화면 통계를 다시 계산하지 못했습니다.") from None


def _is_cancelled(exc: Exception) -> bool:
    return isinstance(exc, DBAPIError) and getattr(exc.orig, "pgcode", None) == "57014"


def _basic(db: Session, query: BasicQuery) -> LandResult:
    # 라우트 함수는 인자를 빼면 기본값 자리에 Query 객체가 들어가므로 전부 적는다.
    row_axis = None if query.row_axis == "zone" else query.row_axis
    if query.route == "upper":
        response = upper_stats.get_upper_stats(
            level=query.level, code=query.region_codes[0], window_years=query.window_years,
            as_of_month=query.as_of_month, matrix_mode=query.matrix_mode, row_axis=row_axis, db=db,
        )
        return LandResult(query, response, 1)
    if query.route == "single":
        response = free_v2.get_basic_stats_v2(
            beopjungri_code=query.region_codes[0], db=db, window_years=query.window_years,
            as_of_month=query.as_of_month, matrix_mode=query.matrix_mode, row_axis=row_axis,
        )
        return LandResult(query, response, 1)
    response = free_v2.get_basic_stats_v2_bulk(
        payload=FreeStatsV2BulkRequest(
            region_codes=query.region_codes, window_years=query.window_years,
            as_of_month=query.as_of_month, matrix_mode=query.matrix_mode, row_axis=row_axis,
        ),
        db=db,
    )
    return LandResult(query, response, len(response.beopjungri_code.split(",")))


def _filtered(db: Session, query: FilteredQuery, gate: str) -> LandResult:
    """`paid.analyze`와 같은 순서. 분석 캐시는 읽기만 하고 사용 기록은 남기지 않는다."""
    units = paid._normalize_region_units(query.request)
    codes = paid.expand_region_units(units, db)
    request = query.request.model_copy(update={"base_cache_key": _valid_base_key(db, query.request.base_cache_key)})
    cache_request = PaidAnalysisRequest(
        **request.model_dump() | {"region_selections": units, "region_codes": sorted(codes)}
    )
    as_of, published_at = paid._paid_v2_snapshot(db)
    key = paid._make_cache_key(cache_request, as_of=as_of, published_at=published_at, gate=gate)
    response = _read_cache(db, key)
    cache_hit = response is not None
    if response is None:
        response = paid._analyze_core(request, resolved_codes=codes, db=db)
    response = response.model_copy(
        update={"as_of_month": as_of, "stats_reference_date": stats_ui_reference_date(as_of) if as_of else None}
    )
    return LandResult(query, response, len(codes), cache_hit)


def _select_one(db: Session, sql: str, key: str) -> Any:
    """캐시 표 한 행. 표가 없거나 권한이 없으면 캐시가 없는 것으로 본다."""
    try:
        return db.execute(text(sql), {"key": key}).fetchone()
    except DBAPIError as exc:
        if _is_cancelled(exc):
            raise
        db.rollback()
        return None


def _valid_base_key(db: Session, base_key: str | None) -> str | None:
    """`has_valid_analysis_base_cache`와 같은 조건. 그 함수는 표 만들기(DDL)를 먼저 하므로 부르지 않는다."""
    key = (base_key or "").strip()
    sql = (
        "SELECT 1 FROM analysis_base_cache "
        "WHERE cache_key = :key AND expires_at > NOW() AND cardinality(row_ids) > 0 LIMIT 1"
    )
    return base_key if key and _select_one(db, sql, key) else None


def _read_cache(db: Session, key: str) -> PaidAnalysisResponse | None:
    """`paid._get_cache`는 적중 수를 고치고 깨진 행을 지운다. 여기서는 SELECT만 한다."""
    row = _select_one(
        db, "SELECT result_json FROM analysis_cache WHERE cache_key = :key AND expires_at > NOW()", key
    )
    payload = paid._cache_row_payload(row[0]) if row else None
    if payload is None:
        return None
    try:
        return PaidAnalysisResponse.model_validate(payload)
    except ValidationError:
        return None
