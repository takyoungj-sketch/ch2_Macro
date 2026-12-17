"""복합 회귀 화면(built / RegressionCard) 어댑터.

라우터가 쓰는 것: validate_query_scope, load, sanitize_context, evidence_text, SYSTEM_PROMPT,
answer_evidence, verification_rows, screen_checks, evidence_summary.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pandas as pd
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.built.schemas import RegressionRunRequest

from .evidence import with_built_labels
from .prompt import SYSTEM_PROMPT, build_text_parts
from .rows import error_tables, fetch_built_rows_with_ids, model_row_lookup
from .schemas import Ai2ContextEnvelope, Ai2VerificationItem, AnswerEvidence, ScreenData
from .screen_facts import sanitize_context_for_model as sanitize_context
from .transaction_view import INVALID as TRANSACTION_VIEW_INVALID
from .transaction_view import build_transaction_view_text
from .verify import built_answer_evidence

__all__ = [
    "SYSTEM_PROMPT", "answer_evidence", "build_text_parts", "evidence_summary", "evidence_text", "load",
    "sanitize_context", "screen_checks", "validate_query_scope", "verification_rows",
]


def validate_query_scope(scope: dict) -> None:
    allowed = {
        "asset_type", "addr1", "addr2", "addr3", "addr3_list", "addr4_list", "ri_pick",
        "region_codes", "region_code_level", "region_addrs",
        "contract_year_from", "contract_year_to", "as_of_month", "window_years",
        "zone_types", "building_uses", "road_width_labels", "gross_area_min",
        "gross_area_max", "land_area_min", "land_area_max", "building_age_min",
        "building_age_max", "road_code_min", "road_code_max",
        "exclude_outliers_iqr", "outlier_iqr_multiplier",
        "include_partial", "exclude_direct_trades", "regression",
    }
    unknown = set(scope) - allowed
    if unknown:
        raise HTTPException(422, "허용되지 않은 화면 조회 조건입니다.")
    for key in (
        "region_codes", "region_addrs", "addr3_list", "addr4_list", "ri_pick",
        "zone_types", "building_uses", "road_width_labels",
    ):
        value = scope.get(key, [])
        if not isinstance(value, list) or len(value) > 200 or any(not isinstance(item, str) for item in value):
            raise HTTPException(422, "화면 조회 조건 형식이 올바르지 않습니다.")
    regression = scope.get("regression")
    if regression is not None:
        try:
            req = RegressionRunRequest.model_validate(regression)
        except ValidationError as exc:
            raise HTTPException(422, "적용된 회귀 요청 형식이 올바르지 않습니다.") from exc
        if max(len(req.region_codes), len(req.region_addrs), len(req.ri_list), len(req.addr3_list), len(req.addr4_list)) > 200:
            raise HTTPException(422, "적용된 회귀 요청 지역 조건이 너무 많습니다.")


def load(db: Session, envelope: Ai2ContextEnvelope, *, gate: str = "") -> ScreenData:
    """거래 행을 조회하고 모델에 넣을 자료를 만든다. 원장 id는 이 함수 밖으로 나가지 않는다."""
    seed_text = json.dumps(envelope.query_scope, ensure_ascii=False, sort_keys=True)
    notes: dict[str, Any] = {}
    rows, total_rows, row_lookup, id_to_row_no = fetch_built_rows_with_ids(
        db, query_scope=envelope.query_scope, seed_text=seed_text, notes=notes
    )
    view_text = build_transaction_view_text(
        TRANSACTION_VIEW_INVALID if envelope.transaction_view_invalid else envelope.transaction_view,
        id_to_row_no=id_to_row_no,
        rows=rows,
    )
    tables, outside_rows, table_numbers = (
        error_tables(notes["fitted"], id_to_row_no) if notes.get("fitted") is not None else (None, {}, [])
    )
    return ScreenData(
        rows=rows,
        total_rows=total_rows,
        row_lookup=row_lookup,
        sensitive_values=_lookup_sensitive_values(row_lookup),
        evidence_context=_with_transaction_facts(
            with_built_labels(envelope.context.model_dump(mode="json"), envelope.query_scope),
            notes, id_to_row_no, envelope.query_scope.get("regression"), total_rows,
        ),
        transaction_view=view_text,
        transaction_mape=notes.get("mape"),
        error_tables=tables,
        outside_rows=outside_rows,
        table_numbers=table_numbers,
    )


def _with_transaction_facts(
    context: dict, notes: dict[str, Any], id_to_row_no: dict[int, int], regression: dict | None,
    total_rows: int | None = None,
) -> dict:
    """거래 행을 만들며 안 사실을 화면 근거에 더한다. 같은 이름으로 화면이 보낸 값은 버린다."""
    facts = {
        key: value for key, value in (context.get("facts") or {}).items()
        if key not in ("regression_partial_excluded", "regression_iqr", "transaction_prediction")
    }
    partial = facts.get("partial_tx_count")
    if partial is None and isinstance(facts.get("analysis_scope"), dict):
        partial = facts["analysis_scope"].get("partial_tx_count")
    if (
        regression is not None and not regression.get("include_partial")
        and isinstance(partial, (int, float)) and partial >= 1
    ):
        facts["regression_partial_excluded"] = _partial_counts(int(partial), regression, notes, total_rows)
    if notes.get("iqr"):
        facts["regression_iqr"] = notes["iqr"]
    if notes.get("prediction"):
        facts["transaction_prediction"] = notes["prediction"]
    residuals = facts.get("screen_residuals")
    if isinstance(residuals, dict) and isinstance(residuals.get("influential"), list):
        fitted = notes.get("fitted")
        influential = []
        for trade in residuals["influential"]:
            if isinstance(trade, dict):
                trade = {key: value for key, value in trade.items() if key != "row_no"}
                # 추출 전 적합 표본 전체에서 정확히 한 거래일 때만 그 거래의 행 번호를 붙인다.
                matches = [] if fitted is None else _same_trades(trade, fitted)
                if len(matches) == 1 and matches[0] in id_to_row_no:
                    trade["row_no"] = id_to_row_no[matches[0]]
            influential.append(trade)
        facts["screen_residuals"] = {**residuals, "influential": influential}
    return {**context, "facts": facts}


def _partial_counts(partial: int, regression: dict, notes: dict[str, Any], total_rows: int | None) -> int | dict:
    """지분 줄에 적을 건수. 지분을 포함한 합계는 화면 거래목록(지분·직거래·IQR을 빼지 않고 셈)과 같은 수다.

    합계를 맞게 셀 수 없는 조건이면 지분 건수만 둔다. 직거래 제외를 켜면 지분 건수가 직거래를 뺀 뒤의 수라
    직거래이면서 지분인 거래가 어디에도 안 잡히고, 통합회귀(pool_refit) 표본은 화면 거래목록과 범위가 다르다.
    연식 필터를 걸면 회귀는 대장 사용승인연도로 연식을 채운 뒤 거르고 거래목록은 원장 연식으로 걸러 건수가 다르다.
    """
    if (
        regression.get("exclude_direct_trades") or regression.get("pool_refit") is not None
        or regression.get("building_age_min") is not None or regression.get("building_age_max") is not None
    ):
        return partial
    if regression.get("exclude_outliers_iqr"):
        sample = (notes.get("iqr") or {}).get("before_n")  # 거래목록은 IQR을 빼지 않으므로 제외 전 건수
    else:
        sample = total_rows
    if not isinstance(sample, int) or isinstance(sample, bool) or sample < 1:
        return partial
    return {"excluded": partial, "with_partial": sample + partial, "sample": sample}


def _same_trades(trade: dict, fitted: pd.DataFrame) -> list[int]:
    """화면 영향 거래(소수 1자리 값)와 연도·금액·면적·예측이 모두 같은 적합 거래의 원장 id."""
    same = pd.Series(True, index=fitted.index)
    # 예측은 양쪽 다 반올림한 값이라 경계에서 한 자리 어긋날 수 있다.
    for name, gap in (("contract_year", 0), ("price", 0.05), ("gross_area", 0.05), ("land_area", 0.05), ("predicted", 0.1)):
        value = trade.get(name)
        column = pd.to_numeric(fitted[name], errors="coerce")
        if value is None:
            same &= column.isna()
        elif isinstance(value, (int, float)):
            same &= (column - value).abs() <= gap + 1e-6
        else:
            return []
    return [int(identifier) for identifier in fitted.loc[same, "transaction_id"]]


def evidence_text(context: dict[str, Any], data: ScreenData) -> tuple[str, str, list[dict[str, Any]]]:
    return build_text_parts(
        context=context,
        rows=data.rows,
        total_rows=data.total_rows,
        transaction_view=data.transaction_view,
        error_tables=data.error_tables,
    )


def answer_evidence(data: ScreenData) -> AnswerEvidence:
    evidence = built_answer_evidence(data.evidence_context)
    if not data.table_numbers:
        return evidence
    linked = evidence.linked_numbers
    return replace(
        evidence,
        numbers=[*evidence.numbers, *data.table_numbers],
        linked_numbers=None if linked is None else [*linked, *data.table_numbers],
    )


def verification_rows(data: ScreenData) -> dict[int, dict[str, Any]]:
    return {**model_row_lookup(data.rows), **data.outside_rows}


def screen_checks(envelope: Ai2ContextEnvelope, data: ScreenData) -> list[Ai2VerificationItem]:
    """화면이 말하는 건수·조건과 서버가 다시 조회한 거래 행의 차이."""
    items: list[Ai2VerificationItem] = []
    screen_count, fit_count = _screen_counts(envelope.context)
    if screen_count >= 0 and data.total_rows != screen_count:
        items.append(
            Ai2VerificationItem(
                kind="transaction_count",
                status="warning",
                message=f"거래 행 {data.total_rows}건과 화면 조회 {screen_count}건이 다릅니다.",
            )
        )
    if envelope.query_scope.get("regression") is not None and data.total_rows == len(data.rows) and fit_count >= 0:
        replay_fit = sum(row.get("fit") == "포함" for row in data.rows)
        if replay_fit != fit_count:
            items.append(
                Ai2VerificationItem(
                    kind="fit_count",
                    status="warning",
                    message=f"거래 행 적합 {replay_fit}건과 화면 적합 {fit_count}건이 다릅니다.",
                )
            )
    facts = envelope.context.facts if isinstance(envelope.context.facts, dict) else {}
    primary = facts.get("primary") if isinstance(facts.get("primary"), dict) else {}
    mape = primary.get("mape")
    if (
        data.transaction_mape is not None and isinstance(mape, (int, float))
        and abs(round(data.transaction_mape, 2) - mape) > 0.01 + 1e-9
    ):
        items.append(
            Ai2VerificationItem(
                kind="transaction_mape",
                status="warning",
                message=f"거래별 오차로 낸 MAPE {data.transaction_mape:.2f}%와 화면 MAPE {mape}%가 다릅니다.",
            )
        )
    for message in _scope_mismatches(envelope.context, envelope.query_scope):
        items.append(Ai2VerificationItem(kind="scope_mismatch", status="warning", message=message))
    return items


def evidence_summary(envelope: Ai2ContextEnvelope, data: ScreenData) -> dict[str, dict[str, int]]:
    screen_count, fit_count = _screen_counts(envelope.context)
    return {
        "structured": {"available": int(bool(envelope.context.facts))},
        "transactions": {
            "total": data.total_rows, "sent": len(data.rows), "screen_query": screen_count, "fit": fit_count,
        },
    }


def _screen_counts(context) -> tuple[int, int]:
    facts = context.facts if isinstance(context.facts, dict) else {}
    analysis_scope = facts.get("analysis_scope") if isinstance(facts.get("analysis_scope"), dict) else {}
    primary = facts.get("primary") if isinstance(facts.get("primary"), dict) else {}
    query = analysis_scope.get("scope_n_tx")
    fit = primary.get("n")
    query_count = int(query) if isinstance(query, (int, float)) and query >= 0 else -1
    fit_count = int(fit) if isinstance(fit, (int, float)) and fit >= 0 else -1
    return query_count, fit_count


def _scope_mismatches(context, query_scope: dict) -> list[str]:
    """서명된 화면 필터와 서버가 다시 조회한 조건의 차이를 알린다."""
    facts = context.facts if isinstance(context.facts, dict) else {}
    analysis_scope = facts.get("analysis_scope") if isinstance(facts.get("analysis_scope"), dict) else {}
    sample_filters = analysis_scope.get("sample_filters")
    sample_filters = sample_filters if isinstance(sample_filters, dict) else {}
    mismatches: list[str] = []

    screen_iqr = sample_filters.get("exclude_outliers_iqr")
    query_iqr = query_scope.get("exclude_outliers_iqr")
    if isinstance(screen_iqr, bool) and isinstance(query_iqr, bool) and screen_iqr != query_iqr:
        mismatches.append("화면 근거와 거래행 조회의 IQR 이상치 제외 조건이 다릅니다.")
    screen_multiplier = sample_filters.get("outlier_iqr_multiplier")
    query_multiplier = query_scope.get("outlier_iqr_multiplier")
    if (
        isinstance(screen_multiplier, (int, float))
        and not isinstance(screen_multiplier, bool)
        and isinstance(query_multiplier, (int, float))
        and not isinstance(query_multiplier, bool)
        and abs(float(screen_multiplier) - float(query_multiplier)) > 1e-9
    ):
        mismatches.append("화면 근거와 거래행 조회의 IQR 배수가 다릅니다.")

    screen_partial = analysis_scope.get("include_partial")
    query_partial = query_scope.get("include_partial")
    if isinstance(screen_partial, bool) and isinstance(query_partial, bool) and screen_partial != query_partial:
        mismatches.append("화면 근거와 거래행 조회의 지분 거래 포함 조건이 다릅니다.")
    screen_direct = analysis_scope.get("exclude_direct_trades")
    query_direct = query_scope.get("exclude_direct_trades")
    if isinstance(screen_direct, bool) and isinstance(query_direct, bool) and screen_direct != query_direct:
        mismatches.append("화면 근거와 거래행 조회의 직거래 제외 조건이 다릅니다.")
    return mismatches


def _lookup_sensitive_values(lookup: dict[int, dict]) -> tuple[str, ...]:
    values: set[str] = set()
    for row in lookup.values():
        for key in ("region", "lot_number"):
            value = row.get(key)
            if value not in (None, ""):
                values.add(str(value))
    return tuple(sorted(values))
