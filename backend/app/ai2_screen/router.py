"""복합 회귀 화면의 관리자 전용 AI2 API."""

from __future__ import annotations

import json
import math
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.admin_auth import require_admin_access
from app.ai.structured_context import signatures_match, structured_bundle
from app.built.db import get_built_db
from app.built.schemas import RegressionRunRequest
from app.config import settings
from app.feature_gates import AI2_SCREEN, require_feature

from . import log
from .evidence import with_built_labels
from .prompt import build_messages
from .provider import MODEL, call
from .rows import fetch_built_rows_with_ids, model_row_lookup
from .schemas import (
    Ai2AskResponse,
    Ai2ContextEnvelope,
    Ai2EvidenceSummary,
    Ai2RowLookup,
    Ai2Status,
    Ai2Usage,
    Ai2VerificationItem,
)
from .transaction_view import INVALID as TRANSACTION_VIEW_INVALID
from .transaction_view import MAX_BYTES as TRANSACTION_VIEW_MAX_BYTES
from .transaction_view import TransactionView, build_transaction_view_text, parse_transaction_view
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
    view = parse_transaction_view(await _read_transaction_view(request))
    envelope.transaction_view = view if isinstance(view, TransactionView) else None
    envelope.transaction_view_invalid = view is TRANSACTION_VIEW_INVALID
    context = envelope.context
    if context.app != "built" or context.panel != "RegressionCard":
        raise HTTPException(400, "현재 1차 AI2는 복합 회귀 화면만 지원합니다.")
    _verify_signed_context(context.model_dump(mode="json"))
    _validate_query_scope(envelope.query_scope)
    image_data = await _read_images(images)
    seed_text = json.dumps(envelope.query_scope, ensure_ascii=False, sort_keys=True)
    rows, total_rows, row_lookup, id_to_row_no = fetch_built_rows_with_ids(
        db, query_scope=envelope.query_scope, seed_text=seed_text
    )
    view_text = build_transaction_view_text(
        TRANSACTION_VIEW_INVALID if envelope.transaction_view_invalid else envelope.transaction_view,
        id_to_row_no=id_to_row_no,
        rows=rows,
    )
    del id_to_row_no
    log_sensitive_values = _lookup_sensitive_values(row_lookup)
    context_data = context.model_dump(mode="json")
    evidence_context = with_built_labels(context_data, envelope.query_scope)
    messages = build_messages(
        context=evidence_context,
        rows=rows,
        total_rows=total_rows,
        question=question,
        images=image_data,
        transaction_view=view_text,
    )
    prompt_tokens = estimate_tokens(messages, transaction_view=view_text)
    estimated_cost = usage_cost_krw(
        UsageRecord(prompt_tokens=prompt_tokens, completion_tokens=_MAX_OUTPUT_TOKENS)
    )
    current_spend = log.monthly_spend()
    budget_warning = current_spend + estimated_cost >= _WARNING_KRW
    if prompt_tokens > _MAX_PROMPT_TOKENS:
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="token_limit", sensitive_values=log_sensitive_values,
        )
        raise HTTPException(413, "AI2 입력 토큰 상한을 초과했습니다.")
    if current_spend + estimated_cost > _STOP_KRW:
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="budget_stop", sensitive_values=log_sensitive_values,
        )
        raise HTTPException(429, "AI2 월 비용 한도에 도달했습니다.")
    if not (settings.openai_api_key or "").strip():
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="model_not_configured", sensitive_values=log_sensitive_values,
        )
        raise HTTPException(503, "AI2 모델이 설정되지 않았습니다.")

    result = call(api_key=settings.openai_api_key.strip(), messages=messages, max_output_tokens=_MAX_OUTPUT_TOKENS)
    # 모델 요청을 보낸 뒤에는 어떤 실패에도 JSONL을 정확히 한 줄 남긴다.
    # finally의 기록 인자는 여기서 미리 안전한 값으로 만들어 둔다(계산 자체가 실패하지 않게).
    used_prompt, used_completion, cost, elapsed_ms, usage_ok = _recorded_usage(result)
    response = None
    recorded_answer = None
    recorded_status = "failed"
    recorded_error = "response_processing_failed" if usage_ok else "usage_unavailable"
    try:
        if not usage_ok:
            raise ValueError("usage_unavailable")
        # 호출 결과의 판정은 여기서 한 번 정하고, 응답 분기와 기록이 같은 값을 쓴다.
        provider_error = _provider_error(result.error)
        answer = result.text or ""
        verification, matched_rows = verify_answer(answer, evidence_context, rows=model_row_lookup(rows))
        answer_row_lookup = {
            str(row_no): Ai2RowLookup.model_validate(row_lookup[row_no]) for row_no in sorted(matched_rows)
        }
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
        if envelope.query_scope.get("regression") is not None and total_rows == len(rows) and fit_count >= 0:
            replay_fit = sum(row.get("fit") == "포함" for row in rows)
            if replay_fit != fit_count:
                verification.items.append(Ai2VerificationItem(
                    kind="fit_count", status="warning",
                    message=f"거래 행 적합 {replay_fit}건과 화면 적합 {fit_count}건이 다릅니다.",
                ))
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
        if not provider_error:
            response = Ai2AskResponse(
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
                    prompt_tokens=used_prompt,
                    completion_tokens=used_completion,
                    estimated_krw=round(cost, 4),
                    elapsed_ms=elapsed_ms,
                    budget_warning=budget_warning,
                ),
                row_lookup=answer_row_lookup,
            )
        recorded_answer = answer
        recorded_status = verification.status
        recorded_error = provider_error
    except Exception:
        raise HTTPException(500, "AI2 응답 처리에 실패했습니다.") from None
    finally:
        log.record(
            request_id=request_id, question=question, answer=recorded_answer, context=context_data,
            row_total=total_rows, row_sent=len(rows), image_count=len(image_data),
            prompt_tokens=used_prompt, completion_tokens=used_completion,
            cost_krw=cost, elapsed_ms=elapsed_ms, verification=recorded_status, error=recorded_error,
            sensitive_values=log_sensitive_values,
        )
    if response is None:
        raise HTTPException(502, "AI2 모델 호출에 실패했습니다.")
    return response


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _provider_error(error: object) -> str | None:
    """공급자 오류 값을 정규화한다. None·문자열은 그대로, 그 밖 타입은 참·거짓과 무관하게 실패."""
    if error is None or isinstance(error, str):
        return error
    return "response_processing_failed"


def _recorded_usage(result: object) -> tuple[int, int, float, int, bool]:
    """모델 결과에서 기록할 사용량·비용·소요시간을 꺼낸다. 예외를 내지 않는다.

    사용량을 알 수 없거나(음수 포함) 비용 계산이 실패하면 추정하지 않고 0을 돌려주며 마지막 값이 False다.
    """
    try:
        elapsed = getattr(result, "elapsed_ms", 0)
        elapsed_ms = elapsed if _is_count(elapsed) and elapsed >= 0 else 0
    except Exception:
        elapsed_ms = 0
    try:
        usage = getattr(result, "usage", None)
        if not isinstance(usage, UsageRecord):
            raise TypeError
        prompt, cached, completion = usage.prompt_tokens, usage.cached_tokens, usage.completion_tokens
        if not all(_is_count(value) and value >= 0 for value in (prompt, cached, completion)):
            raise TypeError
        cost = float(usage_cost_krw(usage))
        if not math.isfinite(cost):
            raise ValueError
    except Exception:
        return 0, 0, 0.0, elapsed_ms, False
    return prompt, completion, cost, elapsed_ms, True


async def _read_transaction_view(request: Request) -> bytes | object | None:
    """`transaction_view` 파트는 FastAPI 타입 검증에 맡기지 않는다(422 응답에 원문이 되풀이되므로).

    JSON 파일 파트 한 개만 받는다. 텍스트 파트·파일명 없는 파트·여러 개면 형식 오류(INVALID)로,
    받은 값은 응답·로그에 싣지 않는다. 폼은 FastAPI가 이미 읽어 둔 것을 다시 쓴다.
    """
    parts = (await request.form()).getlist("transaction_view")
    if not parts:
        return None
    if len(parts) != 1 or not isinstance(parts[0], StarletteUploadFile):
        return TRANSACTION_VIEW_INVALID
    return await parts[0].read(TRANSACTION_VIEW_MAX_BYTES + 1)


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
