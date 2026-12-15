export interface StatsResult {
  count: number;
  mean: number | null;
  std?: number | null;
  ci_lower: number | null;
  ci_upper: number | null;
  min: number | null;
  p25: number | null;
  median: number | null;
  p75: number | null;
  max: number | null;
  is_reliable: boolean;
}

export interface MatrixCell {
  zone_type: string;
  land_category: string;
  stats: StatsResult;
  /** 용도군 행 축에서만: 칸을 이룬 용도지역(약칭)별 건수. 합 = stats.count */
  zone_composition?: Record<string, number>;
}

/** 매트릭스 행 축: zone=용도지역(기본), zone_group=용도군(원장 재집계) */
export type MatrixRowAxis = "zone" | "zone_group";

/** 용도군 하나(순서 = 목록 순서). 정의는 서버 `zone_group.py` 한 곳. */
export interface ZoneGroupInfo {
  key: string;
  label: string;
  zones: string[];
}

/** 용도군 행 축 응답에만 붙는 필드 */
export interface ZoneGroupResponseFields {
  row_axis?: MatrixRowAxis;
  zone_groups?: ZoneGroupInfo[];
  /** 행(군 라벨)별 용도지역(약칭) 건수 */
  zone_group_composition?: Record<string, Record<string, number>>;
}

export interface YearlyTradeStat {
  year: number;
  count: number;
  total_price_10k_sum: number;
  area_sqm_sum: number;
  unit_price_per_sqm: number | null;
  /** 해당 연도 연말 법정동 인구 합 (population_stats 없으면 null/미포함) */
  population_year_end?: number | null;
}

/**
 * 상위 행정구역 사전집계 (`/api/paid/upper-stats/{level}/{code}`).
 * 설계: docs/UPPER_STATS_DESIGN.md / DECISIONS D-009.
 */
export type RegionLevel = "sido" | "sigungu" | "eupmyeondong" | "city";

export interface UpperStatsV2Response extends ZoneGroupResponseFields {
  region_level: RegionLevel;
  region_code: string;
  region_name: string;
  as_of_month: string;
  stats_reference_date: string;
  period_start: string;
  period_end: string;
  window_years: number;
  total: StatsResult;
  by_year: YearlyTradeStat[];
  by_zone: Record<string, StatsResult>;
  by_land_category: Record<string, StatsResult>;
  matrix: MatrixCell[];
  /** category=지목(기본), group=지목군 */
  matrix_mode?: "category" | "group";
  by_year_calendar_reference?: YearlyTradeStat[];
}

/** 무료 통계 V2 API (`/api/free/v2/…`) — 계약일(contract_date) 롤링 창 */
export type FreeStatsWindowYears = 3 | 5 | 7;

/** 쿼리/스토어 값이 비어 있거나 잘못돼도 API에는 3·5·7만 보냄 (빈 window_years → 422 방지) */
export function normalizeFreeStatsWindowYears(v: unknown): FreeStatsWindowYears {
  if (v === 3 || v === "3") return 3;
  if (v === 7 || v === "7") return 7;
  if (v === 5 || v === "5") return 5;
  return 5;
}

export interface FreeStatsV2Response extends ZoneGroupResponseFields {
  beopjungri_code: string;
  beopjungri_name: string;
  /** 기준 스냅샷 월(YYYY-MM-01) */
  as_of_month: string;
  /** UI 기준일: as_of_month 다음 달 1일. 구버전 API면 없을 수 있음 */
  stats_reference_date?: string;
  period_start: string;
  period_end: string;
  window_years: FreeStatsWindowYears;
  analysis_base_key?: string | null;
  total: StatsResult;
  by_year: YearlyTradeStat[];
  by_zone: Record<string, StatsResult>;
  by_land_category: Record<string, StatsResult>;
  matrix: MatrixCell[];
  /** category=지목(기본), group=지목군 */
  matrix_mode?: "category" | "group";
  stats_excluded_codes?: string[];
  /** 참고 만년력 연도별(1·1~12·31) 집계 — 연도 필터 칩과 독립 */
  by_year_calendar_reference?: YearlyTradeStat[];
}

/** @deprecated 서버 V1 제거됨 — `FreeStatsV2Response` 사용 */
export type FreeStatsResponse = FreeStatsV2Response;

export type RegionScopeType = "beopjungri" | "eupmyeondong" | "sigungu";

export interface RegionSelectionUnit {
  scope_type: RegionScopeType;
  code: string;
}

export interface RegionItem {
  beopjungri_code: string;
  beopjungri_name: string;
  eupmyeondong_code: string;
  eupmyeondong_name: string;
  sigungu_code: string;
  sigungu_name: string;
  sido_code: string;
  sido_name: string;
}

export interface PaidAnalysisRequest {
  /** 복수 선택: 법정단위·읍면동·시군구 (하나 이상). legacy `region_codes` 대체 */
  region_selections?: RegionSelectionUnit[] | null;
  /** 레거시 법정동·리 코드 목록 (각각 beopjungri 로 처리) */
  region_codes?: string[] | null;

  year_from?: number | null;
  year_to?: number | null;
  /** 비연속 연도 선택 시 사용. 설정 시 서버에서 year_from/to 대신 적용 */
  years?: number[] | null;
  /** 기본 통계 보기에서 서버가 만든 후보 거래행 캐시 키 */
  base_cache_key?: string | null;
  road_conditions?: string[] | null;
  area_categories?: string[] | null;
  /** 계약면적(㎡) 하한·상한(포함). 둘 중 하나만 있어도 됨. 지정 시 광소/정상/광대(area_categories)는 서버에서 적용하지 않음(B 모드). */
  area_sqm_min?: number | null;
  area_sqm_max?: number | null;
  land_categories?: string[] | null;
  zone_types?: string[] | null;
  exclude_partial: boolean;
  /** 비어 있지 않으면 해당 거래유형만 포함 (NULL·공백 deal_type → 중개거래로 간주) */
  deal_types?: string[] | null;
  exclude_outlier: boolean;
  /** 이상치 제외 시 단가 Tukey 펜스 IQR 배수 (1.5 / 2 / 3) */
  outlier_iqr_multiplier: number;
  /** 매트릭스 셀 모달 롤링 트렌드 — 매트릭스 V2와 동일 contract_date 창이어야 함(ISO yyyy-mm-dd 권장) */
  rolling_matrix_period_start?: string | null;
  rolling_matrix_period_end?: string | null;
  rolling_bucket_count?: number | null;
  rolling_stats_reference_date?: string | null;
  /** category=지목, group=지목군(원장 재집계) */
  matrix_mode?: "category" | "group";
  /** 행 축. 생략=용도지역. zone_group=용도군(원장 재집계) */
  row_axis?: MatrixRowAxis;
}

export interface PaidAnalysisResponse extends ZoneGroupResponseFields {
  request: PaidAnalysisRequest;
  total: StatsResult;
  /** 필터 적용 후 연도별 요약(상단 표); 없으면 기본통계 by_year 에서 선택 연도만 필터 */
  by_year?: YearlyTradeStat[];
  by_region: Record<string, StatsResult>;
  by_zone: Record<string, StatsResult>;
  by_land_category: Record<string, StatsResult>;
  by_road_condition: Record<string, StatsResult>;
  matrix: MatrixCell[];
  response_ms: number;
  /**
   * DECISIONS D-006 — V2 사전집계의 최신 스냅샷 월 1일. 무료/유료 화면이 같은 「YYYY년 M월 말 기준」 표기를 쓰도록 노출.
   * 비어 있으면 V2 사전집계가 적재되지 않은 상태.
   */
  as_of_month?: string | null;
  /** UI 표시용 기준일 — `as_of_month` 의 다음 달 1일. 화면 상단 라벨과 1:1. */
  stats_reference_date?: string | null;
}

export interface MatrixYearlyStat {
  /** 계약연도 모드 레거시 */
  year?: number | null;
  bucket_index?: number | null;
  period_start?: string | null;
  period_end?: string | null;
  chart_label?: string | null;
  count: number;
  mean_unit_price_per_sqm: number | null;
  /** 롤링 구간. 평균과 같은 필터·이상치 제외 표본. 달력연도 응답은 비움 */
  median_unit_price_per_sqm?: number | null;
  p25_unit_price_per_sqm?: number | null;
  p75_unit_price_per_sqm?: number | null;
  /** 차트용 25%·75%. 장기추세·롤링 중앙값 모드에서만 채운다 */
  band_low?: number | null;
  band_high?: number | null;
}

export interface MatrixYearlyRequest extends PaidAnalysisRequest {
  basic_stats_cell?: boolean;
  zone_type: string;
  land_category: string;
  /** category=지목 셀, group=지목군 셀 */
  matrix_mode?: "category" | "group";
}

export interface MatrixYearlyResponse {
  zone_type: string;
  land_category: string;
  rows: MatrixYearlyStat[];
}

export interface LongTermRegionTarget {
  region_level: RegionLevel | "beopjungri";
  region_code: string;
}

export interface LongTermTrendRequest {
  region_codes?: string[];
  region_targets?: LongTermRegionTarget[];
  zone_type: string;
  land_category: string;
  /** category=지목 annual, group=지목군 annual */
  matrix_mode?: "category" | "group";
  year_from?: number | null;
  year_to?: number | null;
}

export interface LongTermTrendPoint {
  year: number;
  count: number;
  mean?: number | null;
  median?: number | null;
  p25?: number | null;
  p75?: number | null;
  reference_only?: boolean;
}

export interface LongTermTrendSeries {
  region_level: string;
  region_code: string;
  region_name: string;
  points: LongTermTrendPoint[];
}

export interface LongTermTrendResponse {
  zone_type: string;
  land_category: string;
  matrix_mode?: "category" | "group";
  year_from: number;
  year_to: number;
  disclaimer: string;
  series: LongTermTrendSeries[];
}

export interface AnalysisExplainPreset {
  id: string;
  question: string;
  answer: string;
}

export interface AnalysisExplain {
  spec_id: string;
  spec_version: string;
  title: string;
  summary: string;
  formula?: string | null;
  index_rule?: string | null;
  reference?: string | null;
  floor_groups?: string[];
  controls?: string[];
  interpretation: string[];
  limitations: string[];
  interpretation_hints: string[];
  presets: AnalysisExplainPreset[];
}

export interface HistogramBin {
  bin_from: number;
  bin_to: number;
  count: number;
}

/** POST /paid/matrix-cell-histogram 요청 (MatrixYearlyRequest + 분포 옵션) */
export interface MatrixCellHistogramRequest extends MatrixYearlyRequest {
  histogram_scope?: "all" | "single";
  histogram_year?: number | null;
  histogram_bucket_index?: number | null;
  bin_count?: number;
}

export interface MatrixCellHistogramResponse {
  zone_type: string;
  land_category: string;
  n: number;
  exclude_outlier: boolean;
  outlier_iqr_multiplier: number;
  histogram_scope: "all" | "single";
  histogram_year?: number | null;
  histogram_bucket_index?: number | null;
  histogram_period_start?: string | null;
  histogram_period_end?: string | null;
  /** 막대와 같은 표본. 소수 첫째 자리 */
  min_unit_price_per_sqm: number;
  p25_unit_price_per_sqm: number;
  median_unit_price_per_sqm: number;
  p75_unit_price_per_sqm: number;
  max_unit_price_per_sqm: number;
  bins: HistogramBin[];
}

export interface MatrixCellTransactionItem {
  id: number;
  contract_year: number;
  contract_month: number;
  contract_date?: string | null;
  beopjungri_code: string;
  sigungu_name?: string | null;
  eupmyeondong_name?: string | null;
  beopjungri_name?: string | null;
  lot_display?: string | null;
  /** 원장 지목 — 지목군 모드 거래목록 열 */
  land_category?: string | null;
  /** 원장 용도지역 — 용도군 모드 거래목록 열(그 모드 응답에만) */
  zone_type?: string | null;
  partial_ownership_label?: string | null;
  deal_type?: string | null;
  area_sqm?: number | null;
  total_price_10k: number;
  unit_price_per_sqm?: number | null;
  road_condition?: string | null;
  /** 토지특성 대장 연결. 보강을 켠 응답에만 채워진다. */
  trait_link_status?: string | null;
  trait_link_label?: string | null;
  trait_price_status?: string | null;
  official_price_won?: number | null;
  official_price_year?: number | null;
  trait_asof?: string | null;
  trait_unverified?: boolean | null;
  /** 일치·표기 정규화의 대장 지번. 보강을 켠 호버에만 쓴다. */
  recovered_lot?: string | null;
}

/** POST /paid/matrix-cell-transactions 요청 */
export interface MatrixCellTransactionsRequest extends MatrixYearlyRequest {
  offset?: number;
  limit?: number;
  trait_enrich?: boolean;
}

export interface MatrixCellTransactionsResponse {
  zone_type: string;
  land_category: string;
  total: number;
  offset: number;
  limit: number;
  exclude_outlier: boolean;
  outlier_iqr_multiplier: number;
  trait_enrich_applied?: boolean;
  items: MatrixCellTransactionItem[];
}

export type ViewMode = "free" | "paid";

// ---------------------------------------------------------------------------
// 토지 단가 회귀 분석
// ---------------------------------------------------------------------------
export interface LandRegressionVariables {
  area_sqm: boolean;
  log_area: boolean;
  road_condition: boolean;
  deal_type: boolean;
  partial_ownership: boolean;
  year_trend: boolean;
  beopjungri_fe: boolean;
  assessed_land_price?: boolean;
  /** 칸 안 용도지역·지목 구분. 켤 때만 싣는다. */
  zone_type_fe?: boolean;
  land_category_fe?: boolean;
}

export interface LandRegressionRequest extends MatrixYearlyRequest {
  variables: LandRegressionVariables;
  model_type: "log" | "linear";
  categorical_missing?: "keep_unknown" | "drop";
  exclude_outliers_iqr: boolean;
  outlier_iqr_multiplier: number;
  min_n: number;
}

export interface LandRegressionCoeff {
  name: string;
  label: string;
  coef: number;
  se: number;
  t: number;
  p: number;
}

export interface CorrelationPoint {
  x: number;
  y: number;
}

export interface CorrelationSeries {
  variable: string;
  label: string;
  pearson_r?: number | null;
  points: CorrelationPoint[];
  y_axis_label?: string | null;
}

export interface PartialRegressionSeries {
  variable: string;
  label: string;
  points: CorrelationPoint[];
  beta?: number | null;
  p_value?: number | null;
  partial_r_squared?: number | null;
  x_axis_label?: string | null;
  y_axis_label?: string | null;
}

export interface LandRegressionResponse {
  analysis?: import("../../shared/regression-ui/types").RegressionAnalysisContext | null;
  n: number;
  model_type: "log" | "linear";
  r_squared: number;
  adj_r_squared: number;
  coefficients: LandRegressionCoeff[];
  reference_categories: Record<string, string>;
  warnings: string[];
  f_p_value?: number | null;
  significant_count?: number | null;
  predict_options?: LandPredictOptions | null;
  correlations?: CorrelationSeries[];
  partial_regressions?: PartialRegressionSeries[];
  correlation_n?: number | null;
  categorical_missing?: "keep_unknown" | "drop";
  n_excluded_missing?: number;
  missing_treatment_label?: string;
  /** 적합 표본의 범주별 건수(용도지역·지목 구분을 켰을 때만) */
  category_counts?: Record<string, Record<string, number>>;
}

export interface LandModelCandidate {
  rank: number;
  blocks: string[];
  variables: LandRegressionVariables;
  model_type: "log" | "linear";
  aic?: number | null;
  bic?: number | null;
  adj_r_squared?: number | null;
  mape?: number | null;
  cv_mape?: number | null;
  n: number;
}

export interface LandRegressionSuggestResponse {
  excluded_blocks?: string[];
  candidates_by_aic: LandModelCandidate[];
  candidates_by_mape: LandModelCandidate[];
  n: number;
  selection_n: number;
  warnings: string[];
}

export interface LandPredictContinuous {
  name: string;
  label: string;
  min?: number | null;
  max?: number | null;
}

export interface LandPredictOptions {
  continuous: LandPredictContinuous[];
  road_conditions: string[];
  road_reference?: string | null;
  deal_types: string[];
  deal_reference?: string | null;
  beopjungri_names: string[];
  beopjungri_reference?: string | null;
  partial_ownership_enabled: boolean;
  zone_types?: string[];
  zone_type_reference?: string;
  land_categories?: string[];
  land_category_reference?: string;
}

export interface LandRegressionPredictRequest extends LandRegressionRequest {
  expected_model_signature?: string;
  area_sqm?: number | null;
  contract_year?: number | null;
  road_condition?: string | null;
  deal_type?: string | null;
  partial_ownership?: boolean;
  beopjungri_name?: string | null;
  assessed_land_price?: number | null;
  /** 칸 조건 zone_type·land_category 와 별개인 예측 입력 */
  predict_zone_type?: string;
  predict_land_category?: string;
}

export interface LandRegressionPredictResponse {
  log_smearing_factor?: number;
  n: number;
  model_type: "log" | "linear";
  y_hat: number;
  pi_lower: number;
  pi_upper: number;
  ci_lower: number;
  ci_upper: number;
  warnings: string[];
}
