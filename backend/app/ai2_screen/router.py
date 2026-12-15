"""관리자 전용 AI2 화면 API. 화면마다 다른 부분은 등록된 어댑터가 맡는다."""

from __future__ import annotations

import json
import math
import re
import uuid
from types import ModuleType
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.admin_auth import require_admin_access
from app.ai.structured_context import signatures_match, structured_bundle
from app.built.db import get_built_db
from app.config import settings
from app.db import get_db
from app.feature_gates import AI2_SCREEN, gate_profile, require_feature

from . import built_regression, land_matrix, log
from .final_check import identifier_rules
from .model_input import build_messages
from .provider import MODEL, call
from .schemas import (
    Ai2AskResponse,
    Ai2ContextEnvelope,
    Ai2EvidenceSummary,
    Ai2RowLookup,
    Ai2Status,
    Ai2Usage,
    ScreenLoadError,
)
from .transaction_view import INVALID as TRANSACTION_VIEW_INVALID
from .transaction_view import MAX_BYTES as TRANSACTION_VIEW_MAX_BYTES
from .transaction_view import TransactionView, parse_transaction_view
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
# 요청 번호는 JSONL과 응답에 남는다. 복합 밖 화면은 번호 꼴이 아닌 글자를 받지 않는다.
_REQUEST_ID = re.compile(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")

# (app, panel) -> (화면 어댑터 모듈, 쓰는 DB 세션 이름)
_SCREENS = {
    ("built", "RegressionCard"): (built_regression, "built"),
    ("land", "LandMatrix"): (land_matrix, "land"),
}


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
    land_db: Session = Depends(get_db),
) -> Ai2AskResponse:
    request_id = request.headers.get("x-request-id")
    envelope = _parse_context(context_json, query_scope_json)
    view = parse_transaction_view(await _read_transaction_view(request))
    envelope.transaction_view = view if isinstance(view, TransactionView) else None
    envelope.transaction_view_invalid = view is TRANSACTION_VIEW_INVALID
    context = envelope.context
    registered = _SCREENS.get((context.app, context.panel))
    if registered is None:
        raise HTTPException(400, "현재 1차 AI2는 복합 회귀 화면만 지원합니다.")
    screen, session_name = registered
    if not request_id or (screen is not built_regression and not _REQUEST_ID.fullmatch(request_id)):
        request_id = uuid.uuid4().hex
    _verify_signed_context(context.model_dump(mode="json"))
    screen.validate_query_scope(envelope.query_scope)
    image_data = await _read_images(images)
    # DB 조회와 모델 호출은 오래 걸린다. 이벤트 루프를 막지 않게 작업 스레드 하나에서 끝까지 돈다.
    # 호출과 기록이 같은 스레드에 있어 기다리던 요청이 끊겨도 기록은 남는다.
    return await run_in_threadpool(
        _answer,
        screen=screen,
        db={"built": db, "land": land_db}[session_name],
        gate=gate_profile(request),
        request_id=request_id,
        question=question,
        envelope=envelope,
        image_data=image_data,
    )


def _answer(
    *,
    screen: ModuleType,
    db: Session,
    gate: str,
    request_id: str,
    question: str,
    envelope: Ai2ContextEnvelope,
    image_data: list[tuple[str, bytes]],
) -> Ai2AskResponse:
    """화면 자료 조회 → 근거 글 → 모델 호출 → 답 검증 → 기록."""
    context_data = envelope.context.model_dump(mode="json")
    # 복합은 화면의 지역 이름표를 그대로 기록한다. 그 밖 화면은 서버가 만든 이름만, 알기 전에는 빈 값을 기록한다.
    server_region = screen is not built_regression
    if server_region:
        context_data["scope"] = {"region_label": ""}
    try:
        data = screen.load(db, envelope, gate=gate)
        if server_region:
            context_data["scope"]["region_label"] = data.region_label
        # 어댑터의 글 조립에는 공통 비식별화를 거친 화면 근거만 넘긴다.
        evidence_text, question_label, evidence_blocks = screen.evidence_text(
            screen.sanitize_context(data.evidence_context), data
        )
    except ScreenLoadError as exc:
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=0, row_sent=0, image_count=len(image_data),
            prompt_tokens=0, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error=exc.error,
        )
        raise HTTPException(exc.status_code, exc.detail) from None
    if blocked_rules := identifier_rules(evidence_text):
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=data.total_rows, row_sent=len(data.rows), image_count=len(image_data),
            prompt_tokens=0, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="sanitize_blocked", sensitive_values=data.sensitive_values,
            blocked_rules=blocked_rules,
        )
        raise HTTPException(500, "AI2 근거의 비식별 검사에 걸려 모델을 호출하지 않았습니다.")
    messages = build_messages(
        system_prompt=screen.SYSTEM_PROMPT,
        evidence=evidence_text,
        question_label=question_label,
        question=question,
        images=image_data,
    )
    prompt_tokens = estimate_tokens(messages, transaction_view=data.transaction_view)
    estimated_cost = usage_cost_krw(
        UsageRecord(prompt_tokens=prompt_tokens, completion_tokens=_MAX_OUTPUT_TOKENS)
    )
    current_spend = log.monthly_spend()
    budget_warning = current_spend + estimated_cost >= _WARNING_KRW
    if prompt_tokens > _MAX_PROMPT_TOKENS:
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=data.total_rows, row_sent=len(data.rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="token_limit", sensitive_values=data.sensitive_values,
        )
        raise HTTPException(413, "AI2 입력 토큰 상한을 초과했습니다.")
    if current_spend + estimated_cost > _STOP_KRW:
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=data.total_rows, row_sent=len(data.rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="budget_stop", sensitive_values=data.sensitive_values,
        )
        raise HTTPException(429, "AI2 월 비용 한도에 도달했습니다.")
    if not (settings.openai_api_key or "").strip():
        log.record(
            request_id=request_id, question=question, answer=None, context=context_data,
            row_total=data.total_rows, row_sent=len(data.rows), image_count=len(image_data),
            prompt_tokens=prompt_tokens, completion_tokens=0, cost_krw=0, elapsed_ms=0,
            verification="failed", error="model_not_configured", sensitive_values=data.sensitive_values,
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
        verification, matched_rows = verify_answer(
            answer, screen.answer_evidence(data), rows=screen.verification_rows(data)
        )
        answer_row_lookup = {
            str(row_no): Ai2RowLookup.model_validate(data.row_lookup[row_no]) for row_no in sorted(matched_rows)
        }
        checks = screen.screen_checks(envelope, data)
        if checks:
            verification.items.extend(checks)
            verification.status = "warning"
        if not provider_error:
            response = Ai2AskResponse(
                request_id=request_id,
                answer=answer,
                model=MODEL,
                evidence=Ai2EvidenceSummary(
                    **screen.evidence_summary(envelope, data),
                    images={"count": len(image_data)},
                    blocks=[*evidence_blocks, {"name": "images", "count": len(image_data)}],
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
            row_total=data.total_rows, row_sent=len(data.rows), image_count=len(image_data),
            prompt_tokens=used_prompt, completion_tokens=used_completion,
            cost_krw=cost, elapsed_ms=elapsed_ms, verification=recorded_status, error=recorded_error,
            sensitive_values=data.sensitive_values,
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
