"""AI2 화면 API의 외부 계약."""

from __future__ import annotations

from dataclasses import dataclass, field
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
    # 서버가 만든 지역 이름. 있으면 JSONL의 지역 값으로 쓴다.
    region_label: str = field(default="", kw_only=True)
    # 거래별 오차로 낸 MAPE(%). 화면 값과 대조만 하고 모델에 보내지 않는다.
    transaction_mape: float | None = field(default=None, kw_only=True)
    # 오차 순위표 글과, 그 표에만 있는(추출 밖) 거래의 대조 값. 번호는 음수다.
    error_tables: str | None = field(default=None, kw_only=True)
    outside_rows: dict[int, dict[str, Any]] = field(default_factory=dict, kw_only=True)
    # 오차 표 글에만 있는 숫자(레버리지 1 건수). 답 검증 근거에 더한다.
    table_numbers: list[float] = field(default_factory=list, kw_only=True)


@dataclass(frozen=True)
class AnswerEvidence:
    """답의 숫자를 대조할 근거. 화면 어댑터가 만든다."""

    numbers: list[float]
    years: list[float]
    # 묶음 이름 -> 라벨 목록. 숫자가 든 라벨("2주")을 숫자로 읽지 않게 한다.
    category_labels: list[dict[str, list[str]] | None] = field(default_factory=list)
    # 회귀 화면의 결정계수·경고. 없으면 빈 값.
    primary: dict[str, Any] = field(default_factory=dict)
    # 거래 행을 보내는 화면인지. 조회 결과가 0행인 것과는 다르다.
    has_transactions: bool = True
    # 화면 근거에서 영향 거래의 예측·오차율을 뺀 숫자. 거래 행과 연결된 문장은 그 행의 값과만 맞춘다.
    linked_numbers: list[float] | None = None


class ScreenLoadError(Exception):
    """어댑터가 화면 자료를 만들지 못함. 모델을 부르지 않고 JSONL 한 줄을 남긴다."""

    def __init__(self, status_code: int, error: str, detail: str) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.error = error
        self.detail = detail
