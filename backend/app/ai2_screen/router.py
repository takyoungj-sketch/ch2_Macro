"""복합 회귀 화면의 관리자 전용 AI2 API."""

from __future__ import annotations

import json
import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from app.admin_auth import require_admin_access
from app.ai.structured_context import signatures_match, structured_bundle
from app.built.db import get_built_db
from app.config import settings
from app.feature_gates import AI2_SCREEN, require_feature

from . import log
from .prompt import build_messages
from .provider import MODEL, call
from .rows import fetch_built_rows_with_lookup
from .schemas import (
    Ai2AskResponse,
    Ai2ContextEnvelope,
    Ai2EvidenceSummary,
    Ai2RowLookup,
    Ai2Status,
    Ai2Usage,
    Ai2VerificationItem,
)
from .usage import UsageRecord, estimate_tokens, usage_cost_krw
from .verify import verify_answer

router = APIRouter(
    prefix="/lab/ai2",
    tags=["ai2-screen"],
    dependencies=[Depends(require_admin_access), Depends(require_feature(AI2_SCREEN))],
)

_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_IMAGES = 4
_MAX_PROMPT_TOKENS = 250_000
_MAX_OUTPUT_TOKENS = 2_000
_WARNING_KRW = 5_000.0
_STOP_KRW = 10_000.0
_ROW_NUMBER_GROUP = re.compile(r"(?<!\d)(\d{1,5}(?:\s*[·,]\s*\d{1,5})*)\s*번")
_DATE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
_AREA = re.compile(r"(?<![\d.])\d[\d,]*(?:\.\d+)?\s*㎡")
_DIRECT_WON_10K = re.compile(r"(?<![\d.])\d[\d,]*(?:\.\d+)?\s*만원")
_NUMBER_CLAIM = re.compile(r"(?<![\w.])-?\d+(?:,\d{3})*(?:\.\d+)?%?")
_EOK = re.compile(
    r"(?<![\d.])(\d[\d,]*(?:\.\d+)?)\s*억"
    r"(?:\s*(\d[\d,]*(?:\.\d+)?)\s*만(?:원)?)?"
)


@router.get("/status", response_model=Ai2Status)
def status() -> Ai2Status:
    return Ai2Status(enabled=True, model=MODEL)


@router.post("/ask", response_model=Ai2AskResponse)
async def ask(
    request: Request,
    question: Annotated[str, Form(min_length=1, max_length=4_000)],
    context_json: Annotated[str, Form()],
    query_scope_json: Annotated[str, Form()] = "{}",
    images: Annotated[list[UploadFile], File()] = [],
    db: Session = Depends(get_built_db),
) -> Ai2AskResponse:
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    envelope = _parse_context(context_json, query_scope_json)
    context = envelope.context
    if context.app != "built" or context.panel != "RegressionCard":
        raise HTTPException(400, "현재 1차 AI2는 복합 회귀 화면만 지원합니다.")
    _verify_signed_context(context.model_dump(mode="json"))
    _validate_query_scope(envelope.query_scope)
    image_data = await _read_images(images)
    seed_text = json.dumps(envelope.query_scope, ensure_ascii=False, sort_keys=True)
    rows, total_rows, row_lookup = fetch_built_rows_with_lookup(
        db, query_scope=envelope.query_scope, seed_text=seed_text
    )
    log_sensitive_values = _lookup_sensitive_values(row_lookup)
    messages = build_messages(
        context=context.model_dump(mode="json"),
        rows=rows,
        total_rows=total_rows,
        question=question,
        images=image_data,
    )
    prompt_tokens = estimate_tokens(messages)
    estimated_cost = usage_cost_krw(
        UsageRecord(prompt_tokens=prompt_tokens, completion_tokens=_MAX_OUTPUT_TOKENS)
    )
    current_spend = log.monthly_spend()
    budget_warning = current_spend + estimated_cost >= _WARNING_KRW
    if prompt_tokens > _MAX_PROMPT_TOKENS:
        log.record(
            request_id=request_id, question=question, answer=None, context=context.model_dump(mode="json"),
            row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="token_limit", sensitive_values=log_sensitive_values,
        )
        raise HTTPException(413, "AI2 입력 토큰 상한을 초과했습니다.")
    if current_spend + estimated_cost > _STOP_KRW:
        log.record(
            request_id=request_id, question=question, answer=None, context=context.model_dump(mode="json"),
            row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="budget_stop", sensitive_values=log_sensitive_values,
        )
        raise HTTPException(429, "AI2 월 비용 한도에 도달했습니다.")
    if not (settings.openai_api_key or "").strip():
        log.record(
            request_id=request_id, question=question, answer=None, context=context.model_dump(mode="json"),
            row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="model_not_configured", sensitive_values=log_sensitive_values,
        )
        raise HTTPException(503, "AI2 모델이 설정되지 않았습니다.")

    result = call(api_key=settings.openai_api_key.strip(), messages=messages, max_output_tokens=_MAX_OUTPUT_TOKENS)
    cost = usage_cost_krw(result.usage)
    answer = result.text or ""
    verification = verify_answer(
        answer,
        context.model_dump(mode="json"),
        transaction_claims=_answer_transaction_claims(answer, row_lookup),
    )
    answer_row_lookup = _answer_row_lookup(answer, row_lookup)
    verification.transaction_matches = _answer_transaction_matches(answer, row_lookup)
    screen_count, fit_count = _screen_counts(context)
    if screen_count >= 0 and total_rows != screen_count:
        verification.items.append(
            Ai2VerificationItem(
                kind="transaction_count",
                status="warning",
                message=f"거래 행 {total_rows}건과 화면 조회 {screen_count}건이 다릅니다.",
            )
        )
        verification.status = "warning"
    for message in _scope_mismatches(context, envelope.query_scope):
        verification.items.append(
            Ai2VerificationItem(
                kind="scope_mismatch",
                status="warning",
                message=message,
            )
        )
        verification.status = "warning"
    log.record(
        request_id=request_id, question=question, answer=answer, context=context.model_dump(mode="json"),
        row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
        prompt_tokens=result.usage.prompt_tokens, completion_tokens=result.usage.completion_tokens,
        cost_krw=cost, elapsed_ms=result.elapsed_ms, verification=verification.status, error=result.error,
        sensitive_values=log_sensitive_values,
    )
    if result.error:
        raise HTTPException(502, "AI2 모델 호출에 실패했습니다.")
    return Ai2AskResponse(
        request_id=request_id,
        answer=answer,
        model=MODEL,
        evidence=Ai2EvidenceSummary(
            structured={"available": int(bool(context.facts))},
            transactions={"total": total_rows, "sent": len(rows), "screen_query": screen_count, "fit": fit_count},
            images={"count": len(image_data)},
        ),
        verification=verification,
        usage=Ai2Usage(
            prompt_tokens=result.usage.prompt_tokens,
            completion_tokens=result.usage.completion_tokens,
            estimated_krw=round(cost, 4),
            elapsed_ms=result.elapsed_ms,
            budget_warning=budget_warning,
        ),
        row_lookup=answer_row_lookup,
    )


def _parse_context(context_json: str, query_scope_json: str) -> Ai2ContextEnvelope:
    try:
        context = json.loads(context_json)
        query_scope = json.loads(query_scope_json or "{}")
        return Ai2ContextEnvelope(context=context, query_scope=query_scope)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(422, "AI2 화면 근거 묶음이 올바르지 않습니다.") from exc


def _verify_signed_context(context: dict) -> None:
    facts = context.get("facts") if isinstance(context, dict) else None
    bundle = structured_bundle(facts)
    if bundle is not None and not signatures_match(bundle):
        raise HTTPException(409, "화면 근거 서명이 현재 분석 결과와 일치하지 않습니다.")


def _validate_query_scope(scope: dict) -> None:
    allowed = {
        "asset_type", "addr1", "addr2", "addr3", "addr3_list", "addr4_list", "ri_pick",
        "region_codes", "region_code_level", "region_addrs",
        "contract_year_from", "contract_year_to", "as_of_month", "window_years",
        "zone_types", "building_uses", "road_width_labels", "gross_area_min",
        "gross_area_max", "land_area_min", "land_area_max", "building_age_min",
        "building_age_max", "road_code_min", "road_code_max",
        "exclude_outliers_iqr", "outlier_iqr_multiplier",
        "include_partial", "exclude_direct_trades",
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
async def _read_images(images: list[UploadFile]) -> list[tuple[str, bytes]]:
    if len(images) > _MAX_IMAGES:
        raise HTTPException(413, "이미지는 최대 4장까지 첨부할 수 있습니다.")
    result: list[tuple[str, bytes]] = []
    for image in images:
        mime = (image.content_type or "").lower()
        if mime not in {"image/png", "image/jpeg"}:
            raise HTTPException(415, "PNG 또는 JPEG 이미지만 첨부할 수 있습니다.")
        data = await image.read(_MAX_IMAGE_BYTES + 1)
        if len(data) > _MAX_IMAGE_BYTES:
            raise HTTPException(413, "이미지 한 장은 10MB 이하여야 합니다.")
        if mime == "image/png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(415, "PNG 파일을 읽지 못했습니다.")
        if mime == "image/jpeg" and not data.startswith(b"\xff\xd8\xff"):
            raise HTTPException(415, "JPEG 파일을 읽지 못했습니다.")
        result.append((mime, data))
    return result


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


def _answer_row_numbers(answer: str) -> set[int]:
    numbers: set[int] = set()
    for match in _ROW_NUMBER_GROUP.finditer(answer or ""):
        for value in re.split(r"\s*[·,]\s*", match.group(1)):
            try:
                numbers.add(int(value))
            except ValueError:
                continue
    return numbers


def _answer_value_rows(answer: str, lookup: dict[int, dict]) -> set[int]:
    matched: set[int] = set()
    for clause, _ in _answer_clauses(answer):
        dates = _DATE.findall(clause)
        if not dates:
            continue
        amounts = _amounts_in_10k(clause)
        areas = _areas_in_sqm(clause)
        if not amounts and not areas:
            continue
        for row_no, row in lookup.items():
            row_date = str(row.get("contract_date") or "")[:10]
            if row_date not in dates:
                continue
            if any(_close_number(row.get("price"), amount) for amount in amounts) or any(
                _close_number(row.get("gross_area"), area, absolute=0.01) for area in areas
            ) or any(
                _close_number(row.get("land_area"), area, absolute=0.01) for area in areas
            ):
                matched.add(row_no)
    return matched


def _answer_transaction_matches(answer: str, lookup: dict[int, dict]) -> int:
    return len(_answer_value_rows(answer, lookup))


def _answer_clauses(answer: str) -> list[tuple[str, int]]:
    text = answer or ""
    clauses: list[tuple[str, int]] = []
    start = 0
    for delimiter in re.finditer(r"\r?\n|[.!?](?=\s|$)", text):
        if text[start:delimiter.end()].strip():
            clauses.append((text[start:delimiter.end()], start))
        start = delimiter.end()
    if text[start:].strip():
        clauses.append((text[start:], start))
    return clauses


def _answer_transaction_claims(answer: str, lookup: dict[int, dict]) -> set[tuple[int, int]]:
    claims: set[tuple[int, int]] = set()
    value_rows = _answer_value_rows(answer, lookup)
    if not value_rows:
        return claims
    for clause, offset in _answer_clauses(answer):
        dates = _DATE.findall(clause)
        if not dates:
            continue
        amounts = _amounts_in_10k(clause)
        areas = _areas_in_sqm(clause)
        for row_no in value_rows:
            row = lookup[row_no]
            row_date = str(row.get("contract_date") or "")[:10]
            if row_date not in dates:
                continue
            amount_matches = any(_close_number(row.get("price"), amount) for amount in amounts)
            area_matches = any(
                _close_number(row.get("gross_area"), area, absolute=0.01)
                or _close_number(row.get("land_area"), area, absolute=0.01)
                for area in areas
            )
            if not (amount_matches or area_matches):
                continue
            for date_match in _DATE.finditer(clause):
                if date_match.group() == row_date:
                    claims.update(
                        (
                            offset + date_match.start() + number.start(),
                            offset + date_match.start() + number.end(),
                        )
                        for number in _NUMBER_CLAIM.finditer(date_match.group())
                    )
            if amount_matches:
                for amount_match in _DIRECT_WON_10K.finditer(clause):
                    amount = _number(amount_match.group().split("만원")[0].strip())
                    if amount is not None and _close_number(row.get("price"), amount):
                        claims.update(
                            (
                                offset + amount_match.start() + number.start(),
                                offset + amount_match.start() + number.end(),
                            )
                            for number in _NUMBER_CLAIM.finditer(amount_match.group())
                        )
                for eok_match in _EOK.finditer(clause):
                    eok = _number(eok_match.group(1))
                    man = _number(eok_match.group(2)) if eok_match.group(2) else 0.0
                    if eok is not None and _close_number(row.get("price"), eok * 10_000 + man):
                        for group_index in (1, 2):
                            if eok_match.group(group_index):
                                group_start = eok_match.start(group_index)
                                claims.update(
                                    (
                                        offset + group_start + number.start(),
                                        offset + group_start + number.end(),
                                    )
                                    for number in _NUMBER_CLAIM.finditer(eok_match.group(group_index))
                                )
            if area_matches:
                for area_match in _AREA.finditer(clause):
                    area = _number(area_match.group().split("㎡")[0].strip())
                    if _close_number(row.get("gross_area"), area or 0, absolute=0.01) or _close_number(
                        row.get("land_area"), area or 0, absolute=0.01
                    ):
                        claims.update(
                            (
                                offset + area_match.start() + number.start(),
                                offset + area_match.start() + number.end(),
                            )
                            for number in _NUMBER_CLAIM.finditer(area_match.group())
                        )
    return claims


def _answer_row_lookup(answer: str, lookup: dict[int, dict]) -> dict[str, Ai2RowLookup]:
    matched = _answer_row_numbers(answer)
    matched.update(_answer_value_rows(answer, lookup))
    return {
        str(row_no): Ai2RowLookup.model_validate(lookup[row_no])
        for row_no in sorted(matched)
        if row_no in lookup
    }


def _number(text: str) -> float | None:
    try:
        return float(text.replace(",", ""))
    except ValueError:
        return None


def _amounts_in_10k(value: str) -> list[float]:
    amounts = [parsed for token in _DIRECT_WON_10K.findall(value) if (parsed := _number(token.split("만원")[0].strip())) is not None]
    for eok, man in _EOK.findall(value):
        eok_value = _number(eok)
        man_value = _number(man) if man else 0.0
        if eok_value is not None:
            amounts.append(eok_value * 10_000 + man_value)
    return amounts


def _areas_in_sqm(value: str) -> list[float]:
    result: list[float] = []
    for token in _AREA.findall(value):
        parsed = _number(token.split("㎡")[0].strip())
        if parsed is not None:
            result.append(parsed)
    return result


def _close_number(value: object, target: float, *, absolute: float = 0.5) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    return abs(float(value) - target) <= max(absolute, abs(float(value)) * 1e-6)

