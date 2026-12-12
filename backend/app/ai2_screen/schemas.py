"""AI2 화면 API의 외부 계약."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.ai.schemas import AiContext

from .transaction_view import TransactionView


class Ai2Status(BaseModel):
    enabled: bool
    model: str
    image_detail: Literal["high"] = "high"
    max_images: int = 4
    max_image_bytes: int = 10 * 1024 * 1024
    transaction_limit: int = 2_000
    token_limit: int = 250_000


class Ai2EvidenceSummary(BaseModel):
    structured: dict[str, Any] = Field(default_factory=dict)
    transactions: dict[str, int] = Field(default_factory=dict)
    images: dict[str, int] = Field(default_factory=dict)
    # 모델 메시지에 실제로 넣은 블록. 글을 조립한 값에서 그대로 나온다.
    blocks: list[dict[str, Any]] = Field(default_factory=list)


class Ai2RowLookup(BaseModel):
    contract_date: str | None = None
    price: float | int | None = None
    gross_area: float | int | None = None
    land_area: float | int | None = None
    unit_price_gross: float | None = None
    unit_price_land: float | None = None
    building_use: str | None = None
    transaction_type: str | None = None
    region: str | None = None
    lot_number: str | None = None
    partial_ownership: str | None = None


class Ai2VerificationItem(BaseModel):
    kind: str
    status: Literal["pass", "warning", "unsupported"]
    message: str
    value: str | None = None
    row_numbers: list[int] | None = None
    answer_value: float | None = None
    row_values: dict[str, dict[str, float]] | None = None


class Ai2NumberSpan(BaseModel):
    # Offsets are UTF-16 so the browser can slice the original answer directly.
    start: int
    end: int
    kind: Literal["evidence_match", "row_match", "unsupported", "row_mismatch"]
    detail: str | None = None


class Ai2Verification(BaseModel):
    status: Literal["pass", "warning", "unsupported"]
    checked_numbers: int = 0
    transaction_matches: int = 0
    unsupported_numbers: list[str] = Field(default_factory=list)
    number_spans: list[Ai2NumberSpan] = Field(default_factory=list)
    items: list[Ai2VerificationItem] = Field(default_factory=list)


class Ai2Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_krw: float = 0.0
    elapsed_ms: int = 0
    budget_warning: bool = False


class Ai2AskResponse(BaseModel):
    request_id: str
    answer: str
    model: str
    evidence: Ai2EvidenceSummary
    verification: Ai2Verification
    usage: Ai2Usage
    row_lookup: dict[str, Ai2RowLookup] = Field(default_factory=dict)


class Ai2ContextEnvelope(BaseModel):
    """multipart의 context_json을 검증한 내부 형태."""

    context: AiContext
    query_scope: dict[str, Any] = Field(default_factory=dict)
    context_signature: str | None = None
    # AI2-009 거래목록 모달 상태. 운영 AI의 AiContext가 아니라 AI2 묶음에만 둔다.
    transaction_view: TransactionView | None = None
    transaction_view_invalid: bool = False


@dataclass(frozen=True)
class ScreenData:
    """화면 어댑터가 서버에서 조회해 만든 자료(서버 내부용)."""

    rows: list[dict[str, Any]]
    total_rows: int
    row_lookup: dict[int, dict[str, Any]]
    sensitive_values: tuple[str, ...]
    evidence_context: dict[str, Any]
    transaction_view: str | None
