"""집합상가·집합공장 API 스키마."""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field
from app.regression_contracts import RegressionAnalysisContext, RegressionComparisonContext, RegressionValidationContext

from app.collective.schemas import AnalysisExplain, ContinuousRange, ModelComparison, RegressionCoeff
from app.collective.schemas import AnalysisFeatures, AreaRollingSeries, FloorIndexCell, FloorIndexDiagnostics

CommercialAssetType = Literal["collective_shop", "collective_factory"]


class CommercialFilterMeta(BaseModel):
    asset_types: list[str]
    contract_years: list[int]
    addr1_list: list[str]


class CommercialClusterRow(BaseModel):
    cluster_key: str
    display_label: str
    asset_type: str
    road_name: Optional[str] = None
    addr3: Optional[str] = None
    addr4: Optional[str] = None
    zone_type: Optional[str] = None
    building_use: Optional[str] = None
    building_year: Optional[int] = None
    area_bucket_label: Optional[str] = None
    confidence_tier: Optional[str] = None
    resolution_mode: Optional[str] = None
    count: int
    mean: Optional[float] = None
    median: Optional[float] = None
    ci_lower: Optional[float] = None
    ci_upper: Optional[float] = None
    is_reliable: bool = False


class CommercialAddressRow(BaseModel):
    lot_number: str
    addr3: Optional[str] = None
    addr4: Optional[str] = None
    count: int
    mean: Optional[float] = None
    median: Optional[float] = None
    ci_lower: Optional[float] = None
    ci_upper: Optional[float] = None
    is_reliable: bool = False


class CommercialAddressListResponse(BaseModel):
    cluster_key: str
    road_name: Optional[str] = None
    total: int
    items: list[CommercialAddressRow]


class CommercialClusterListResponse(BaseModel):
    total: int
    items: list[CommercialClusterRow]
    data_source: Literal["mart", "live"] = "live"
    as_of_month: Optional[str] = None
    stats_reference_date: Optional[str] = None
    stats_as_of_label: Optional[str] = None
    window_years: Optional[int] = None
    period_start: Optional[str] = None
    period_end: Optional[str] = None


class CommercialTransactionRow(BaseModel):
    id: int
    asset_type: str
    cluster_key: str
    addr3: Optional[str] = None
    addr4: Optional[str] = None
    lot_number: Optional[str] = None
    contract_year: Optional[int] = None
    contract_month: Optional[int] = None
    contract_date: Optional[str] = None
    price: float
    gross_area: Optional[float] = None
    land_area: Optional[float] = None
    unit_price: Optional[float] = None
    floor: Optional[float] = None
    building_year: Optional[int] = None
    building_age: Optional[float] = None
    zone_type: Optional[str] = None
    building_use: Optional[str] = None
    area_bucket_label: Optional[str] = None
    road_name: Optional[str] = None
    road_code: Optional[float] = None
    road_width_label: Optional[str] = None


class CommercialTransactionListResponse(BaseModel):
    total: int
    items: list[CommercialTransactionRow]


class CommercialYearlyStatPoint(BaseModel):
    year: int
    count: int
    mean: Optional[float] = None
    median: Optional[float] = None
    p25: Optional[float] = None
    p75: Optional[float] = None


class CommercialYearlyStatsResponse(BaseModel):
    cluster_key: str
    display_label: str
    points: list[CommercialYearlyStatPoint]
    data_source: Literal["mart", "live"] = "live"


class CommercialRollingStatPoint(BaseModel):
    bucket_index: int
    period_start: str
    period_end: str
    label: str
    count: int
    mean: Optional[float] = None
    median: Optional[float] = None
    p25: Optional[float] = None
    p75: Optional[float] = None


class CommercialRollingStatsResponse(BaseModel):
    cluster_key: str
    display_label: str
    window_years: int
    as_of_month: Optional[str] = None
    stats_as_of_label: Optional[str] = None
    points: list[CommercialRollingStatPoint]
    data_source: Literal["mart", "live"] = "live"


class CommercialAreaRollingResponse(BaseModel):
    cluster_key: str
    display_label: str
    window_years: int
    as_of_month: Optional[str] = None
    stats_as_of_label: Optional[str] = None
    area_rule: str
    series: list[AreaRollingSeries]
    data_source: Literal["live"] = "live"


class CommercialHistogramBin(BaseModel):
    lo: float
    hi: float
    count: int


class CommercialHistogramResponse(BaseModel):
    cluster_key: str
    bins: list[CommercialHistogramBin]
    n: int = 0
    contract_year: Optional[int] = None
    unit: str = "만원/㎡"
    min_unit_price: Optional[float] = None
    p25_unit_price: Optional[float] = None
    median_unit_price: Optional[float] = None
    p75_unit_price: Optional[float] = None
    max_unit_price: Optional[float] = None


class CommercialRegressionSpec(BaseModel):
    gross_area: bool = True
    land_area: bool = False
    building_age: bool = True
    floor: bool = True
    zone_type: bool = True
    building_use: bool = True
    road_width: bool = True
    road_code: bool = False
    addr4: bool = False
    floor_mode: Literal["linear", "dummy", "grouped", "relative", "shop", "factory"] = "relative"
    contract_period: bool = True
    # 화면에서 고르지 않는다. 대표필지 행이 없어 회귀는 이 값을 무시한다.
    assessed_land_price: bool = False


class CommercialRegressionRequest(BaseModel):
    addr1: Optional[str] = None
    addr2: Optional[str] = None
    addr3_list: list[str] = Field(default_factory=list)
    addr4_list: list[str] = Field(default_factory=list)
    contract_year_from: Optional[int] = None
    contract_year_to: Optional[int] = None
    contract_date_from: Optional[date] = None
    contract_date_to: Optional[date] = None
    variables: CommercialRegressionSpec = Field(default_factory=CommercialRegressionSpec)
    exclude_outliers_iqr: bool = False
    outlier_iqr_multiplier: float = 3.0
    experiment: bool = False
    model_type: Literal["log", "linear"] = "linear"


class CommercialModelCandidate(BaseModel):
    cv_diagnostics: RegressionValidationContext | None = None
    comparison: RegressionComparisonContext | None = None
    rank: int
    purpose: Literal["predictive", "explanatory"] = "predictive"
    blocks: list[str] = Field(default_factory=list)
    model_type: Literal["log", "linear"]
    n: int
    adj_r_squared: Optional[float] = None
    mape: Optional[float] = None
    cv_mape: Optional[float] = None


class CommercialRegressionResponse(BaseModel):
    analysis: RegressionAnalysisContext | None = None
    cluster_key: str
    display_label: str
    n: int
    model_type: Literal["log", "linear"] = "linear"
    r_squared: Optional[float] = None
    adj_r_squared: Optional[float] = None
    price_adj_r_squared: Optional[float] = None
    mape: Optional[float] = None
    in_sample_mape: Optional[float] = None
    cv_mape: Optional[float] = None
    metric_basis: Literal["cv", "insample"] = "insample"
    f_p_value: Optional[float] = None
    significant_count: int = 0
    equation: str = ""
    coefficients: list[RegressionCoeff] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    predict_options: Optional["CommercialPredictOptions"] = None
    model_comparison: Optional[ModelComparison] = None
    model_candidates: list[CommercialModelCandidate] = Field(default_factory=list)
    explain: Optional[AnalysisExplain] = None
    time_reference: Optional[str] = None


class CommercialPredictOptions(BaseModel):
    contract_periods: list[str] = Field(default_factory=list)
    contract_period_reference: Optional[str] = None
    gross_area: Optional[ContinuousRange] = None
    building_age: Optional[ContinuousRange] = None
    floor: Optional[ContinuousRange] = None
    max_floor: Optional[float] = None
    floor_mode: str = "relative"
    floor_reference: Optional[str] = None
    floor_reference_label: Optional[str] = None
    road_code: Optional[ContinuousRange] = None
    zone_types: list[str] = Field(default_factory=list)
    zone_type_reference: Optional[str] = None
    building_uses: list[str] = Field(default_factory=list)
    building_use_reference: Optional[str] = None
    road_width_labels: list[str] = Field(default_factory=list)
    road_width_reference: Optional[str] = None
    assessed_land_price: Optional[ContinuousRange] = None


class CommercialRegressionPredictInputs(BaseModel):
    contract_period: Optional[str] = None
    gross_area: Optional[float] = None
    building_age: Optional[float] = None
    floor: Optional[float] = None
    road_code: Optional[float] = None
    zone_type: Optional[str] = None
    building_use: Optional[str] = None
    road_width_label: Optional[str] = None
    assessed_land_price: Optional[float] = None


class CommercialRegressionPredictRequest(CommercialRegressionRequest):
    expected_model_signature: Optional[str] = None
    inputs: CommercialRegressionPredictInputs = Field(default_factory=CommercialRegressionPredictInputs)
    interval_level: Optional[Literal[0.70, 0.80, 0.95]] = None


class CommercialRegressionPredictResponse(BaseModel):
    applied_contract_period: Optional[str] = None
    n: int
    model_type: Literal["log", "linear"] = "linear"
    y_hat: float
    pi_lower: float
    pi_upper: float
    ci_lower: float
    ci_upper: float
    unit_price_hat: Optional[float] = None
    interval_level: float = 0.95
    warnings: list[str] = Field(default_factory=list)


class CommercialFloorIndexResponse(BaseModel):
    cluster_key: str
    display_label: str
    asset_type: str
    dimension: str
    method: Optional[str] = None
    floor_mode: Optional[str] = None
    reference_floor: Optional[str] = None
    regression_reference_floor: Optional[str] = None
    controls: list[str] = Field(default_factory=list)
    n_total: int
    n_regression: Optional[int] = None
    r_squared: Optional[float] = None
    baseline_median: Optional[float] = None
    cells: list[FloorIndexCell] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    explain: Optional[AnalysisExplain] = None
    diagnostics: Optional[FloorIndexDiagnostics] = None
    analysis: AnalysisFeatures = Field(default_factory=AnalysisFeatures)


class CommercialCohortClusterSummary(BaseModel):
    cluster_key: str
    display_label: str
    count: int


class CommercialCohortAnalysisRequest(BaseModel):
    cluster_keys: list[str] = Field(..., min_length=1, max_length=10)
    asset_type: Optional[CommercialAssetType] = None
    contract_year_from: Optional[int] = None
    contract_year_to: Optional[int] = None
    contract_date_from: Optional[date] = None
    contract_date_to: Optional[date] = None
    variables: CommercialRegressionSpec = Field(default_factory=CommercialRegressionSpec)
    model_type: Literal["log", "linear"] = "linear"
    dimension: Literal["floor", "area"] = "floor"
    exclude_outliers_iqr: bool = False
    outlier_iqr_multiplier: float = 3.0
    experiment: bool = False


class CommercialCohortRegressionPredictRequest(CommercialRegressionPredictRequest):
    cluster_keys: list[str] = Field(..., min_length=1, max_length=10)


class CommercialCohortRegressionResponse(CommercialRegressionResponse):
    cluster_keys: list[str] = Field(default_factory=list)
    cohort_clusters: list[CommercialCohortClusterSummary] = Field(default_factory=list)


class CommercialCohortYearlySeries(BaseModel):
    cluster_key: str
    display_label: str
    points: list[CommercialYearlyStatPoint]
    data_source: Literal["mart", "live"] = "live"


class CommercialCohortYearlyStatsResponse(BaseModel):
    cluster_keys: list[str]
    series: list[CommercialCohortYearlySeries]
    data_source: Literal["live"] = "live"


class CommercialCohortHistogramResponse(BaseModel):
    cluster_keys: list[str]
    bins: list[CommercialHistogramBin]
    n: int = 0
    contract_year: Optional[int] = None
    data_source: Literal["live"] = "live"
    min_unit_price: Optional[float] = None
    p25_unit_price: Optional[float] = None
    median_unit_price: Optional[float] = None
    p75_unit_price: Optional[float] = None
    max_unit_price: Optional[float] = None


class CommercialCohortTransactionsRequest(CommercialCohortAnalysisRequest):
    page: int = Field(1, ge=1)
    page_size: int = Field(25, ge=1, le=200)
    contract_year: Optional[int] = None


class CommercialCohortTransactionsResponse(BaseModel):
    cluster_keys: list[str]
    total: int
    items: list[CommercialTransactionRow]
    data_source: Literal["live"] = "live"


class CommercialCohortFloorIndexResponse(BaseModel):
    cluster_keys: list[str]
    cohort_clusters: list[CommercialCohortClusterSummary]
    asset_type: str
    dimension: str
    method: Optional[str] = None
    floor_mode: Optional[str] = None
    reference_floor: Optional[str] = None
    controls: list[str] = Field(default_factory=list)
    n_total: int
    n_regression: Optional[int] = None
    r_squared: Optional[float] = None
    baseline_median: Optional[float] = None
    cells: list[FloorIndexCell] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    explain: Optional[AnalysisExplain] = None
    analysis: AnalysisFeatures = Field(default_factory=AnalysisFeatures)
    diagnostics: Optional[FloorIndexDiagnostics] = None


class CommercialRoadGeocodeRequest(BaseModel):
    """선택 cluster 도로명 → 지도 라벨용 좌표 (Road-B)."""

    addr1: str = Field(..., min_length=1)
    addr2: str = Field(..., min_length=1)
    road_name: str = Field(..., min_length=1)
    addr3: Optional[str] = None
    addr4: Optional[str] = None
    cluster_key: Optional[str] = None
    label: Optional[str] = None


class CommercialRoadGeocodeResponse(BaseModel):
    ok: bool
    query: str
    longitude: Optional[float] = None
    latitude: Optional[float] = None
    matched_name: Optional[str] = None
    category: Optional[str] = None
    label: Optional[str] = None
    cluster_key: Optional[str] = None
    error: Optional[str] = None


class CommercialRoadMapPointRequest(BaseModel):
    """도로명 cluster 대표점 지도 라벨 입력."""

    cluster_key: str = Field(..., min_length=1, max_length=200)
    label: str = Field(..., min_length=1, max_length=200)
    addr1: str = Field(..., min_length=1)
    addr2: str = Field(..., min_length=1)
    road_name: str = Field(..., min_length=1)
    addr3: Optional[str] = None
    addr4: Optional[str] = None


class CommercialRoadMapPointsRequest(BaseModel):
    roads: list[CommercialRoadMapPointRequest] = Field(..., min_length=1, max_length=100)


class CommercialRoadMapPoint(BaseModel):
    cluster_key: str
    label: str
    longitude: float
    latitude: float


class CommercialRoadMapPointsResponse(BaseModel):
    points: list[CommercialRoadMapPoint] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)


class CommercialRoadLineRequest(BaseModel):
    """선택 cluster 도로명 → VWorld 도로중심선 (Road-A)."""

    addr1: str = Field(..., min_length=1)
    addr2: str = Field(..., min_length=1)
    road_name: str = Field(..., min_length=1)
    addr3: Optional[str] = None
    addr4: Optional[str] = None
    cluster_key: Optional[str] = None
    label: Optional[str] = None
    longitude: Optional[float] = None
    latitude: Optional[float] = None
    west: Optional[float] = None
    south: Optional[float] = None
    east: Optional[float] = None
    north: Optional[float] = None
    admin_level: Optional[Literal["sigungu", "eupmyeondong"]] = None
    admin_code: Optional[str] = Field(default=None, pattern=r"^(?:[0-9]{5}|[0-9]{8})$")


class CommercialRoadLineResponse(BaseModel):
    ok: bool
    road_name: str
    layer: str
    feature_collection: dict
    matched_count: int
    error: Optional[str] = None
    label_point: Optional[tuple[float, float]] = None


class CommercialViewportRoadRequest(BaseModel):
    cluster_keys: list[str] = Field(min_length=1, max_length=2000)
    bounds: tuple[float, float, float, float]
