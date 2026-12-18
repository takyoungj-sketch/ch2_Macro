"""토지 기본통계 매트릭스 화면(land / LandMatrix) 어댑터.

브라우저가 보낸 숫자는 서버 재계산 값과 대조할 때만 쓰고 모델 근거에는 넣지 않는다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.schemas import StatsResult
from app.stats_utils import MIN_RELIABLE_COUNT

from . import land_cell, model_input
from .land_query import parse_query, recalculate
from .land_text import (
    PRICE_FIELDS, SYSTEM_PROMPT, MatrixView, build_text, display_number, matrix_view, scaled_10k, unlisted_filter_counts,
)
from .schemas import Ai2ContextEnvelope, Ai2VerificationItem, AnswerEvidence, ScreenData, ScreenLoadError

__all__ = [
    "SYSTEM_PROMPT", "answer_evidence", "evidence_summary", "evidence_text", "load", "sanitize_context",
    "screen_checks", "validate_query_scope", "verification_rows",
]

log = logging.getLogger(__name__)

# 운영 AI 화면 근거(aiContext.ts)가 싣는 셀 상한. 이보다 많이 온 값은 보지 않는다.
_SCREEN_CELL_LIMIT = 120
_SHOWN_DIFFERENCES = 10
_PRICE_TOLERANCE = Decimal("0.1")
_FAILED = (500, "screen_data_failed", "화면 통계를 다시 계산하지 못했습니다.")


@dataclass(frozen=True)
class Difference:
    """화면이 보낸 값과 서버 값의 차이 하나."""

    label: str
    screen: str
    server: str


@dataclass(frozen=True)
class Comparison:
    status: str  # match | mismatch | unavailable
    differences: list[Difference] = field(default_factory=list)
    # 화면이 보냈지만 서버 결과에 없는 셀 수. 라벨은 브라우저 값이라 옮기지 않는다.
    unknown_cells: int = 0


@dataclass(frozen=True)
class LandScreenData(ScreenData):
    view: MatrixView
    comparison: Comparison
    # 열린 셀 모달의 거래 행. 셀 조건이 없으면 None이고 그때의 동작은 이전과 같다.
    cell: land_cell.CellData | None = None


def validate_query_scope(scope: dict) -> None:
    parse_query(scope)


def load(db: Session, envelope: Ai2ContextEnvelope, *, gate: str = "") -> LandScreenData:
    query = parse_query(envelope.query_scope)
    result = recalculate(db, query, gate=gate)
    context = envelope.context.model_dump(mode="json")
    try:
        view = matrix_view(result)
        comparison = _compare(context.get("facts") or {}, view)
    except Exception as exc:
        log.warning("AI2 land evidence failed: %s", type(exc).__name__)
        raise ScreenLoadError(*_FAILED) from None
    cell = None
    if query.cell is not None:
        # 셀 조회는 실패해도 답 전체를 막지 않는다(load_cell이 사유를 상태로 돌려준다).
        counts = {(item.zone_type, item.land_category): item.stats.count for item in view.cells}
        cell = land_cell.load_cell(db, result, query.cell, counts.get((query.cell.zone_type, query.cell.land_category)))
    rows = cell.rows if cell is not None and cell.status == land_cell.ROWS else []
    return LandScreenData(
        rows=rows, total_rows=cell.total if cell is not None else 0,
        row_lookup=land_cell.answer_row_lookup(rows), sensitive_values=cell.lots if cell is not None else (),
        evidence_context=context, transaction_view=None, view=view, comparison=comparison,
        region_label=result.region.label, cell=cell,
    )


def sanitize_context(context: dict[str, Any]) -> dict[str, Any]:
    """근거 글이 화면에서 가져다 쓰는 것은 필터 미실행 여부뿐이다. 지역 이름은 서버가 만든다."""
    return model_input.sanitize_context(context, scope_keys=(), fact_keys=("filters_changed",))


def evidence_text(context: dict[str, Any], data: LandScreenData) -> tuple[str, str, list[dict[str, Any]]]:
    try:
        text, question_label, blocks = build_text(data.view, context, _comparison_line(data.comparison), data.cell)
    except Exception as exc:
        log.warning("AI2 land evidence failed: %s", type(exc).__name__)
        raise ScreenLoadError(*_FAILED) from None
    return text, question_label, [*blocks, {"name": "comparison", "status": data.comparison.status}]


def answer_evidence(data: LandScreenData) -> AnswerEvidence:
    """답의 숫자를 대조할 값: 근거 글에 적힌 서버 값 전부(상한 없음)."""
    view, response = data.view, data.view.result.response
    numbers: list[float] = [len(view.cells), view.result.region_count, MIN_RELIABLE_COUNT, 95, 25, 75]
    region = view.result.region
    numbers += [*region.counts, *unlisted_filter_counts(view)]
    years: set[int] = set()

    def add(stats: StatsResult | int) -> None:
        if isinstance(stats, int):
            numbers.append(stats)
            return
        numbers.append(stats.count)
        numbers.extend(float(shown) for name in PRICE_FIELDS if (shown := display_number(getattr(stats, name))) is not None)

    for cell in view.cells:
        add(cell.stats)
        numbers.extend((cell.zone_composition or {}).values())
    for axis in ("zone_type", "land_category"):
        for stats in view.totals(axis).values():
            add(stats)
    for composition in (response.zone_group_composition or {}).values():
        numbers.extend(composition.values())
    add(response.total)
    for row in view.yearly:
        years.add(row.year)
        numbers.append(row.count)
        for shown in (scaled_10k(row.total_price_10k_sum), scaled_10k(row.area_sqm_sum)):
            # 답은 "억"·"만㎡"를 붙이거나(만원·㎡로 읽힘) 숫자만 적는다.
            numbers.extend((shown, shown * 10_000))
        if (shown := display_number(row.unit_price_per_sqm)) is not None:
            numbers.append(float(shown))
    if view.basic:
        numbers.append(response.window_years)
        periods = [response.as_of_month, response.period_start, response.period_end]
    else:
        request = response.request
        periods = [request.rolling_matrix_period_start, request.rolling_matrix_period_end]
        years.update(year for year in (*(request.years or []), request.year_from, request.year_to) if year is not None)
        numbers.extend(value for value in (request.area_sqm_min, request.area_sqm_max) if value is not None)
        if request.exclude_outlier:
            numbers.append(request.outlier_iqr_multiplier)
    years.update(period.year for period in periods if period is not None)
    if data.cell is not None:
        cell_values = land_cell.cell_numbers(data.cell)
        numbers.extend(cell_values)
        years.update(year for year, _ in data.cell.by_year)
    zones = {zone for group in view.zone_groups for zone in group.zones}
    zones.update(zone for cell in view.cells for zone in (cell.zone_composition or {}))
    return AnswerEvidence(
        numbers=[float(number) for number in numbers],
        years=sorted(float(year) for year in years),
        category_labels=[{"rows": view.rows, "cols": view.cols, "zones": sorted(zones),
                          "regions": region.label.replace(",", " ").split()}],
        # 셀 거래 행을 보낸 화면만 날짜·행 번호와 함께 적힌 값을 행과 맞춘다.
        has_transactions=bool(data.rows),
    )


def verification_rows(data: LandScreenData) -> dict[int, dict[str, Any]]:
    return land_cell.model_row_lookup(data.rows) if data.rows else {}


def screen_checks(envelope: Ai2ContextEnvelope, data: LandScreenData) -> list[Ai2VerificationItem]:
    comparison = data.comparison
    if comparison.status == "unavailable":
        messages = ["화면이 보낸 통계가 없어 서버 값과 대조하지 못했습니다."]
    else:
        messages = [
            f"{item.label}: 화면 {item.screen} / 서버 {item.server}" for item in comparison.differences[:_SHOWN_DIFFERENCES]
        ]
        if (hidden := len(comparison.differences) - _SHOWN_DIFFERENCES) > 0:
            messages.append(f"화면과 서버 값이 다른 항목이 {hidden}건 더 있습니다.")
        if comparison.unknown_cells:
            messages.append(f"화면의 셀 {comparison.unknown_cells}개가 서버 결과에 없습니다.")
    return [Ai2VerificationItem(kind="screen_comparison", status="warning", message=message) for message in messages]


def evidence_summary(envelope: Ai2ContextEnvelope, data: LandScreenData) -> dict[str, dict[str, int]]:
    summary = {"structured": {"available": 1, "cells": len(data.view.cells)}}
    if data.cell is not None:
        summary["transactions"] = {"total": data.cell.total, "sent": data.cell.sent}
    return summary


def _compare(facts: dict[str, Any], view: MatrixView) -> Comparison:
    """전체 건수와 화면이 보낸 상위 셀의 건수·평균·중위를 화면 표시 자릿수로 대조한다."""
    screen_total = facts.get("total")
    screen_cells = facts.get("cells")
    if not isinstance(screen_total, dict) or not isinstance(screen_cells, list):
        return Comparison("unavailable")
    differences: list[Difference] = []
    _check_count(differences, "전체 건수", screen_total.get("count"), view.result.response.total.count)
    server = {(cell.zone_type, cell.land_category): cell.stats for cell in view.cells}
    unknown = 0
    for cell in screen_cells[:_SCREEN_CELL_LIMIT]:
        key = (cell.get("zone_type"), cell.get("land_category")) if isinstance(cell, dict) else (None, None)
        stats = server.get(key) if all(isinstance(part, str) for part in key) else None
        if stats is None:
            unknown += 1
            continue
        name = "×".join(key)
        _check_count(differences, f"{name} 건수", cell.get("count"), stats.count)
        _check_price(differences, f"{name} 평균", cell.get("mean"), stats.mean)
        _check_price(differences, f"{name} 중위", cell.get("median"), stats.median)
    return Comparison("mismatch" if differences or unknown else "match", differences, unknown)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_count(found: list[Difference], label: str, screen: object, server: int) -> None:
    if not _is_number(screen) or screen != server:
        found.append(Difference(label, f"{screen:,}" if _is_number(screen) else "없음", f"{server:,}"))


def _check_price(found: list[Difference], label: str, screen: object, server: float | None) -> None:
    shown = display_number(screen) if _is_number(screen) else None
    expected = display_number(server)
    if shown == expected:
        return
    # 같은 통계를 다시 계산해도 반올림 경계에서 표시값이 0.1 갈릴 수 있다.
    if shown is not None and expected is not None and abs(shown - expected) <= _PRICE_TOLERANCE:
        return
    found.append(Difference(
        label, "없음" if shown is None else f"{shown:,}", "없음" if expected is None else f"{expected:,}"
    ))


def _comparison_line(comparison: Comparison) -> str:
    """모델에는 다른 항목의 이름과 서버 값만 적는다. 화면이 보낸 값은 답 아래 검증 항목에만 보인다."""
    if comparison.status == "match":
        return "일치"
    if comparison.status == "unavailable":
        return "화면이 보낸 통계가 없어 대조하지 못함"
    parts = [f"{item.label}(서버 {item.server})" for item in comparison.differences[:_SHOWN_DIFFERENCES]]
    if (hidden := len(comparison.differences) - _SHOWN_DIFFERENCES) > 0:
        parts.append(f"외 {hidden}건")
    if comparison.unknown_cells:
        parts.append(f"서버 결과에 없는 화면 셀 {comparison.unknown_cells}개")
    return "불일치: " + ", ".join(parts) + ". 근거의 값은 서버 값."
