"""유사도 요청과 응답 전용 DTO."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.built.enrichment_join import canonical_zone_label
from app.built.similarity.constants import MAX_ROWS, ROAD_GRADES, STRUCTURE_CODES, WEIGHT_LEVELS


def clean_label(value: str | None) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed if trimmed and trimmed.lower() != "nan" else None


class SimilaritySubject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    land_area: Annotated[float, Field(strict=True, gt=0, le=1_000_000)] | None = None
    gross_area: Annotated[float, Field(strict=True, gt=0, le=10_000_000)] | None = None
    assessed_land_price: Annotated[int, Field(strict=True, gt=0, le=1_000_000_000)] | None = None
    age: Annotated[float, Field(strict=True, ge=0, le=150)] | None = None
    zone_type: str | None = None
    road_width_label: str | None = None
    road_name: str | None = None
    building_use: str | None = None
    structure_group: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def blank_to_null(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("zone_type", "road_width_label", "road_name", "building_use", "structure_group")
    @classmethod
    def normalize_category(cls, value: str | None, info) -> str | None:
        label = clean_label(value)
        if label is None:
            return None
        if info.field_name == "zone_type":
            label = canonical_zone_label([label])
            if label is None:
                raise PydanticCustomError("similarity_zone", "세부 용도지역을 입력하세요")
        if info.field_name == "road_width_label" and label not in ROAD_GRADES:
            raise PydanticCustomError("similarity_road_grade", "도로 폭 등급이 올바르지 않습니다")
        if info.field_name == "structure_group" and label not in STRUCTURE_CODES:
            raise PydanticCustomError("similarity_structure", "구조 값이 올바르지 않습니다")
        return label

    @model_validator(mode="after")
    def require_input(self) -> Self:
        if all(value is None for _, value in self):
            raise PydanticCustomError("similarity_subject_empty", "비교할 항목을 하나 이상 입력하세요")
        return self


class SimilarityRow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    assessed_land_price: float | None = None
    land_area: float | None = None
    gross_area: float | None = None
    building_age: float | None = None
    approve_year: int | None = None
    contract_year: int | None = None
    road_width_label: str | None = None
    building_use: str | None = None
    structure_group: str | None = None
    road_name: str | None = None
    zone_type: str | None = None
    is_partial_ownership: bool | None = None
    match_tier: str | None = None


class SimilarityFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    same_zone: StrictBool
    land_ratio: StrictBool
    gross_ratio: StrictBool
    exclude_partial: StrictBool


Weight = Literal[0.5, 1, 2]


class SimilarityWeights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    land_area: Weight = 1
    gross_area: Weight = 1
    land_price: Weight = 1
    age: Weight = 1
    zone: Weight = 1
    road_grade: Weight = 1
    use: Weight = 1
    structure: Weight = 1
    road_name: Weight = 1

    @field_validator("*", mode="before")
    @classmethod
    def require_weight_level(cls, value):
        if type(value) not in (int, float) or value not in WEIGHT_LEVELS:
            raise PydanticCustomError("similarity_weight", "가중치는 0.5, 1, 2 중 하나여야 합니다")
        return value


class SimilarityRequest(BaseModel):
    subject: SimilaritySubject
    rows: Annotated[list[SimilarityRow], Field(min_length=1, max_length=MAX_ROWS)]
    filters: SimilarityFilters
    weights: SimilarityWeights = Field(default_factory=SimilarityWeights)

    @field_validator("rows")
    @classmethod
    def unique_ids(cls, rows: list[SimilarityRow]) -> list[SimilarityRow]:
        if len({row.id for row in rows}) != len(rows):
            raise PydanticCustomError("similarity_duplicate_id", "후보 거래 ID가 중복됩니다")
        return rows


Group = Literal["normal", "low_coverage", "excluded"]


class SimilarityFilterResult(BaseModel):
    requested: bool
    applied: bool
    reason: Literal["user_off", "not_input"] | None


class SimilarityItem(BaseModel):
    id: int
    group: Group
    similarity: int | None
    coverage: float
    reasons: list[str]
    age: float | None
    age_from_ledger: bool
    distances: dict[str, float]


class SimilarityCounts(BaseModel):
    normal: int
    low_coverage: int
    excluded: int
    unlinked_candidates: int


class SimilarityParams(BaseModel):
    caps: dict[str, float]
    area_ratio: tuple[float, float]
    coverage_min: float
    default_weights: dict[str, Weight]
    weight_levels: tuple[Weight, ...]
    road_grades: dict[str, int]
    use_groups: tuple[tuple[str, ...], ...]
    structure_codes: tuple[str, ...]
    structure_groups: tuple[tuple[str, ...], ...]
    zone_categories: dict[str, str]


class SimilarityResponse(BaseModel):
    engine_version: Literal["sim-v1"]
    params: SimilarityParams
    variables_used: list[str]
    weights_requested: dict[str, Weight]
    weights_applied: dict[str, float]
    weights_customized: bool
    weights_ignored: list[str]
    filters_applied: dict[str, SimilarityFilterResult]
    counts: SimilarityCounts
    items: list[SimilarityItem]
