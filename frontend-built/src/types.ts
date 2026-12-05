export type BuiltAssetKind = "commercial" | "factory" | "detached";
/** API asset_type: 단일 / "commercial,factory" / "all" */
export type AssetType = BuiltAssetKind | "all" | (string & {});
export type ResponseScale = "linear" | "log" | "loglog";

export interface BuiltTransactionRow {
  id: number;
  asset_type: string;
  addr1?: string | null;
  addr2?: string | null;
  addr3?: string | null;
  addr4?: string | null;
  addr5?: string | null;
  lot_number?: string | null;
  recovered_lot?: string | null;
  display_address?: string | null;
  road_name?: string | null;
  road_width_label?: string | null;
  deal_type?: string | null;
  trade_year_label?: string | null;
  contract_year?: number | null;
  contract_month?: number | null;
  contract_date?: string | null;
  zone_type?: string | null;
  building_use?: string | null;
  building_scale?: number | null;
  land_scale?: number | null;
  age_bucket?: number | null;
  price: number;
  gross_area?: number | null;
  land_area?: number | null;
  building_age?: number | null;
  building_year?: number | null;
  buyer_type?: string | null;
  seller_type?: string | null;
  road_code?: number | null;
  is_partial_ownership?: boolean;
  partial_ownership_label?: string | null;
  structure_group?: string | null;
  approve_year?: number | null;
  assessed_land_price?: number | null;
  assessed_land_price_year?: number | null;
  match_tier?: string | null;
  match_rule?: string | null;
  zone_type_ledger?: string | null;
  zone_source?: string | null;
}

export interface BuiltTransactionListResponse {
  total: number;
  page: number;
  page_size: number;
  items: BuiltTransactionRow[];
}

export type SimilarityGroup = "normal" | "low_coverage" | "excluded";
export type SimilarityWeight = 0.5 | 1 | 2;
export type SimilarityWeightKey =
  | "land_area"
  | "gross_area"
  | "land_price"
  | "age"
  | "zone"
  | "road_grade"
  | "use"
  | "structure"
  | "road_name";

export interface SimilaritySubject {
  land_area: number | null;
  gross_area: number | null;
  assessed_land_price: number | null;
  age: number | null;
  zone_type: string | null;
  road_width_label: string | null;
  road_name: string | null;
  building_use: string | null;
  structure_group: string | null;
}

export interface SimilarityRow {
  id: number;
  assessed_land_price?: number | null;
  land_area?: number | null;
  gross_area?: number | null;
  building_age?: number | null;
  approve_year?: number | null;
  contract_year?: number | null;
  road_width_label?: string | null;
  building_use?: string | null;
  structure_group?: string | null;
  road_name?: string | null;
  zone_type?: string | null;
  is_partial_ownership?: boolean | null;
  match_tier?: string | null;
}

export interface SimilarityFilters {
  same_zone: boolean;
  land_ratio: boolean;
  gross_ratio: boolean;
  exclude_partial: boolean;
}

export type SimilarityWeights = Partial<Record<SimilarityWeightKey, SimilarityWeight>>;

export interface SimilarityRequest {
  subject: SimilaritySubject;
  rows: SimilarityRow[];
  filters: SimilarityFilters;
  weights?: SimilarityWeights;
}

export interface SimilarityItem {
  id: number;
  group: SimilarityGroup;
  similarity: number | null;
  coverage: number;
  reasons: string[];
  age: number | null;
  age_from_ledger: boolean;
  distances: Record<string, number>;
}

export interface SimilarityFilterResult {
  requested: boolean;
  applied: boolean;
  reason: "user_off" | "not_input" | null;
}

export interface SimilarityResponse {
  engine_version: "sim-v1";
  params: {
    caps: Record<string, number>;
    area_ratio: [number, number];
    coverage_min: number;
    default_weights: Record<string, SimilarityWeight>;
    weight_levels: SimilarityWeight[];
    road_grades: Record<string, number>;
    use_groups: string[][];
    structure_codes: string[];
    structure_groups: string[][];
    zone_categories: Record<string, string>;
  };
  variables_used: SimilarityWeightKey[];
  weights_requested: Record<string, SimilarityWeight>;
  weights_applied: Record<string, number>;
  weights_customized: boolean;
  weights_ignored: string[];
  filters_applied: Record<keyof SimilarityFilters, SimilarityFilterResult>;
  counts: {
    normal: number;
    low_coverage: number;
    excluded: number;
    unlinked_candidates: number;
  };
  items: SimilarityItem[];
  calculation_snapshot?: SimilarityCalculationSnapshot;
}

export interface SimilarityCalculationSnapshot {
  subject: SimilaritySubject;
  filters: SimilarityFilters;
  weights: SimilarityWeights;
  rows_hash: string;
}

export interface BuiltFilterMeta {
  asset_types: string[];
  contract_years: number[];
  zone_types: string[];
  building_uses: string[];
  road_width_labels: string[];
  addr1_list: string[];
  as_of_month?: string | null;
  default_window_years: number;
}

export interface RegressionVariableSpec {
  gross_area: boolean;
  land_area: boolean;
  building_age: boolean;
  road_width_dummy: boolean;
  zone_type_dummy: boolean;
  building_use_dummy: boolean;
  structure_dummy: boolean;
  assessed_land_price: boolean;
  asset_type_dummy: boolean;
  region_leaf_dummy: boolean;
}

export interface Addr3Option {
  name: string;
  count: number;
  disabled?: boolean;
  min_reliable_count?: number;
}

export interface RegionStructure {
  has_intermediate: boolean;
  intermediate_label?: string | null;
  leaf_level: string;
  has_ri?: boolean;
  tx_count?: number;
}

export interface RegionOption {
  name: string;
  count: number;
  parent?: string | null;
  disabled?: boolean;
  min_reliable_count?: number;
}

export interface RiPick {
  eup: string;
  ri: string;
}

export type IqrMultiplier = 1.5 | 2 | 3;

export interface AnalysisRegionUnitHint {
  code: string;
  level: "eupmyeondong" | "beopjungri";
  name: string;
  addr1: string;
  addr2: string;
  eup?: string;
  cross_parent: boolean;
}

export interface AnalysisTimeScope {
  as_of_month?: string | null;
  window_years?: number | null;
  contract_year_from?: number | null;
  contract_year_to?: number | null;
}

export interface AnalysisSampleFilters {
  zone_types: string[];
  building_uses: string[];
  road_width_labels: string[];
  gross_area_min?: number | null;
  gross_area_max?: number | null;
  land_area_min?: number | null;
  land_area_max?: number | null;
  building_age_min?: number | null;
  building_age_max?: number | null;
  road_code_min?: number | null;
  road_code_max?: number | null;
  exclude_outliers_iqr: boolean;
  outlier_iqr_multiplier: number;
  include_partial?: boolean;
}

export interface RegionUnitRef {
  code: string;
  level: "eupmyeondong" | "beopjungri";
  name: string;
  addr1: string;
  addr2: string;
  eup?: string | null;
  cross_parent: boolean;
}

export interface AnalysisScope {
  domain: "built";
  asset_slice: string;
  region_units: RegionUnitRef[];
  anchor_unit?: RegionUnitRef | null;
  time: AnalysisTimeScope;
  sample_filters: AnalysisSampleFilters;
  scope_label: string;
  admin_level: "sigungu" | "gu" | "eupmyeondong" | "beopjungri";
  region_codes: string[];
  region_code_level?: "eupmyeondong" | "beopjungri" | null;
  region_addrs: string[];
  scope_n_tx: number;
  include_partial?: boolean;
  partial_tx_count?: number;
  partial_n_note?: string | null;
  /** B-05: 직거래 제외 옵션과 그로 빠진 거래 수 */
  exclude_direct_trades?: boolean;
  direct_tx_excluded?: number;
}

export interface RegressionScopeResponse {
  analysis_scope: AnalysisScope;
}

export interface TerminationInfo {
  stage_reached: number;
  action: "stop" | "proceed_twin";
  grade: string;
  reasons: string[];
  next_stage_hint?: string | null;
  recommended_pool?: string | null;
}

export interface RecommendationSatisfaction {
  grade: string;
  stars: number;
  /** 등급 판정에 쓴 CV — 탐색·확인 중 나쁜 쪽 (D-074) */
  cv_mape?: number | null;
  label_ko?: string | null;
  /** 어느 쪽이 나빴는지 */
  grade_basis?: "search" | "confirm" | null;
}

export interface PredictiveJudgment {
  rank: number;
  cv_gap_pp?: number | null;
  label: string;
}

export interface RecommendationStage1 {
  candidates_explanatory: ModelCandidate[];
  candidates_predictive: ModelCandidate[];
  predictive_judgments?: PredictiveJudgment[];
  parity_notes?: string[];
  primary: ModelCandidate;
  alternate?: ModelCandidate | null;
  selection_n: number;
  fit_n: number;
  candidate_pool: string[];
  satisfaction: RecommendationSatisfaction;
  total_subsets: number;
  truncated: boolean;
  /** 선택에 쓰지 않은 마지막 연도로 잰 CV — 탐색 CV의 낙관 편향 확인용 */
  primary_confirm_cv_mape?: number | null;
  primary_confirm_cv_folds?: number;
  primary_confirm_note?: string | null;
  /** 학습 가격 범위를 크게 벗어난 예측 비율 — 성능이 아니라 안정성 진단 (D-074) */
  primary_cv_extreme_rate?: number | null;
  /** 중위 오차. 평균과 크게 벌어지면 소수 거래가 지표를 끌고 있다는 뜻 */
  primary_cv_median_ape?: number | null;
  sample_drop_notes?: string[];
  provision_notes?: string[];
  assessed_side?: { n: number; cv_mape?: number | null; note: string } | null;
  /** 탐색 1위를 대표모형으로 확정했는지. 순위는 그대로다. */
  representative_confirmed?: boolean;
  representative_note?: string | null;
  /** R-1: 예측형 순위 근거 — 전체 탐색 CV · 같은 평가 서명 부분 CV · 대표 추천 보류 */
  ranking_basis?: "full_cv" | "partial_cv" | "withheld";
  ranking_basis_label?: string;
  ranking_cv_years?: number[];
}

export interface PoolRefit {
  admin_level: "eupmyeondong" | "beopjungri";
  region_column?: "addr3" | "addr4" | "addr5" | null;
  model_signature: string;
  profile_version?: string | null;
  profile_window_years?: number | null;
  include_region_features?: boolean;
  region_feature_tier?: "price" | "full";
}

export interface RecommendationPoolCandidate {
  candidate_id: string;
  label: string;
  n: number;
  region_codes: string[];
  adj_r_squared?: number | null;
  mape?: number | null;
  cv_mape?: number | null;
  cv_mape_delta?: number | null;
  confirm_cv_mape?: number | null;
  blocks?: string[];
  response_scale?: ResponseScale | null;
  variables?: RegressionVariableSpec | null;
  prefix_k?: number;
  key_coefficients?: Record<string, number>;
  structure_score?: number | null;
  sample_lock_blocks?: string[];
  pool_refit?: PoolRefit | null;
  /** T-2: 같은 내 지역 검증거래로 채점 */
  search_eval_n?: number | null;
  confirm_eval_n?: number | null;
  paired_local_cv_mape?: number | null;
  paired_local_confirm_cv_mape?: number | null;
  paired_local_search_eval_n?: number | null;
  paired_local_confirm_eval_n?: number | null;
  scored_on?: string | null;
  /** T-3: Twin2 지역 더미 적용 결과 */
  region_dummy_note?: string | null;
}

/** unavailable: 실행했지만 같은 기준의 CV가 없어 판정 보류 (동등 아님, T-1). */
export type TwinValidationVerdictKind = "improved" | "tie" | "worse" | "unavailable" | "skipped";

export interface TwinValidationVerdict {
  verdict: TwinValidationVerdictKind;
  label_ko: string;
  summary_ko: string;
  epsilon_pp: number;
  practical_band_pp?: number | null;
  local_cv_mape?: number | null;
  compared_cv_mape?: number | null;
  cv_mape_delta?: number | null;
  local_confirm_cv_mape?: number | null;
  compared_confirm_cv_mape?: number | null;
  compared_candidate_id?: string | null;
  twin_adopt_recommended: boolean;
  confirm_skipped_reason?: string | null;
  /** T-2: 확인 CV를 채점한 내 지역 거래 수 */
  local_confirm_eval_n?: number | null;
  compared_confirm_eval_n?: number | null;
  /** T-5: 판단 기준 — 탐색 CV(1차) · 확인 CV(탐색 CV 계산 불가 시 보조, 평가 거래 10건 이상) · 보류 */
  judgment_basis?: "search_cv" | "confirm_cv" | "none";
  judgment_basis_ko?: string;
}

export interface TwinExperimentStep {
  step_id: string;
  label: string;
  prefix_k: number;
  region_codes: string[];
  n: number;
  search_cv_mape?: number | null;
  confirm_cv_mape?: number | null;
  search_cv_delta?: number | null;
  key_coefficients?: Record<string, number>;
  coeff_notes?: string[];
  stability: "ok" | "warn" | "fail";
  selected: boolean;
  search_picked?: boolean;
  verdict_ko: string;
  /** T-2: 채점한 내 지역 거래 수와 같은 거래로 잰 Local 값 */
  search_eval_n?: number | null;
  confirm_eval_n?: number | null;
  local_search_cv_mape?: number | null;
  local_confirm_cv_mape?: number | null;
  local_search_eval_n?: number | null;
  local_confirm_eval_n?: number | null;
}

export interface TwinSampleDetail {
  region_code: string;
  rank?: number | null;
  role: "twin" | "anchor";
  status: "eligible" | "ineligible" | "below_criteria" | "ok" | "thin" | "empty_by_filter" | "error";
  raw_count?: number | null;
  effective_count?: number | null;
  min_required: number;
  count_basis: "twin1_candidate" | "twin1_final" | "twin2_final";
  reason_code?: string | null;
  reason_text?: string | null;
  final_effective_count?: number | null;
  refit_excluded?: boolean | null;
  local_count?: number | null;
}

interface TwinModelEligibility {
  status: "eligible" | "ineligible" | "below_criteria";
  reason?: string | null;
}

export interface RecommendationStage2 {
  ran: boolean;
  skipped_reason?: string | null;
  pools: RecommendationPoolCandidate[];
  primary?: RecommendationPoolCandidate | null;
  local_cv_mape?: number | null;
  twin_gates: TwinGateResult[];
  decision: string;
  decision_reason?: string | null;
  twin_validation?: TwinValidationVerdict | null;
  fixed_blocks: string[];
  fixed_response_scale: ResponseScale;
  recommended_blocks?: string[];
  local_search_cv_mape?: number | null;
  local_confirm_cv_mape?: number | null;
  region_effect?: string | null;
  twin_experiments?: TwinExperimentStep[];
  inspect_pool?: RecommendationPoolCandidate | null;
  research?: RecommendationPoolCandidate | null;
  research_ran?: boolean;
  research_skipped_reason?: string | null;
  twin_search_region_code?: string | null;
  twin_gate_region_codes?: string[] | null;
  pool_region_codes?: string[] | null;
  twin_validation_details?: TwinSampleDetail[] | null;
  anchor_status?: TwinSampleDetail[] | null;
  model_eligibility?: Partial<Record<"twin1" | "twin2", TwinModelEligibility>> | null;
}

export type RecommendationVerdict =
  | "adopt_predictive"
  | "caution"
  | "no_predictive_model"
  | "explanatory_only";

export type RecommendationAdoptMode = "predictive" | "review_only" | "explanatory";

export interface ConclusionBullet {
  kind: "positive" | "negative" | "neutral";
  text: string;
}

export interface RecommendedAction {
  action_id: string;
  kind: "do" | "dont" | "optional";
  label_ko: string;
}

export type CvFitnessTone = "accent" | "elevated" | "high" | "fail" | "neutral";

export interface AxisReading {
  tier: string;
  label_ko: string;
  tone: CvFitnessTone;
  detail_ko?: string;
}

export interface MacroDiagnosis {
  error: AxisReading;
  explanation: AxisReading;
  stability: AxisReading;
  sample: AxisReading;
  composite: AxisReading;
  error_one_liner_ko?: string;
  summary_ko?: string;
}

export interface PredictiveFitInfo {
  tier: string;
  label_ko: string;
  grade: string;
  tone: string;
}

export interface RecommendationConclusion {
  verdict: RecommendationVerdict;
  headline_ko: string;
  final_verdict_ko: string;
  final_verdict_tone: "positive" | "warning" | "negative" | "neutral";
  final_verdict_emoji: string;
  final_verdict_sublines: string[];
  bullets: ConclusionBullet[];
  summary_ko: string;
  recommended_actions: RecommendedAction[];
  cv_fitness?: CvFitnessTier | null;
  predictive_fit?: PredictiveFitInfo | null;
  macro_diagnosis?: MacroDiagnosis | null;
  adj_r_squared?: number | null;
  mape?: number | null;
  cv_mape?: number | null;
  sample_excluded_n?: number;
  excluded_block_notes?: string[];
  twin_available: boolean;
  twin_recommended: boolean;
  twin_ran: boolean;
  adopt_mode: RecommendationAdoptMode;
}

export interface CvFitnessTier {
  tier: string;
  label_ko: string;
  tone: CvFitnessTone;
  max_cv_mape?: number | null;
}

export interface RegressionRecommendResponse {
  analysis_scope: AnalysisScope;
  stage1: RecommendationStage1;
  stage2?: RecommendationStage2 | null;
  termination: TerminationInfo;
  conclusion: RecommendationConclusion;
  diagnostics_checklist: DiagnosticCheckItem[];
  coefficient_narratives: CoefficientNarrative[];
  narrative_hints: string[];
  warnings: string[];
  explain?: AnalysisExplain | null;
}

export interface DiagnosticCheckItem {
  check_id: string;
  label_ko: string;
  status: "ok" | "warn" | "fail";
  summary_ko: string;
}

export interface CoefficientNarrative {
  name: string;
  label_ko: string;
  text_ko: string;
  significant: boolean;
  is_top_contributor: boolean;
}

export interface RegressionRunRequest {
  asset_type: AssetType;
  addr1?: string;
  addr2?: string;
  addr3?: string;
  addr3_list?: string[];
  addr4_list?: string[];
  ri_list?: RiPick[];
  /** 교차 시군구 인접 복수 — 있으면 leaf addr 필터보다 우선 */
  region_codes?: string[];
  region_code_level?: "eupmyeondong" | "beopjungri";
  /** '시도|시군구|읍면동' — 행정코드 NULL 원장 행 포함 */
  region_addrs?: string[];
  contract_year_from?: number;
  contract_year_to?: number;
  as_of_month?: string;
  window_years?: number;
  zone_types?: string[];
  building_uses?: string[];
  road_width_labels?: string[];
  gross_area_min?: number;
  gross_area_max?: number;
  land_area_min?: number;
  land_area_max?: number;
  building_age_min?: number;
  building_age_max?: number;
  road_code_min?: number;
  road_code_max?: number;
  variables: RegressionVariableSpec;
  response_scale?: ResponseScale;
  leaf_level?: "addr3" | "addr4";
  exclude_outliers_iqr: boolean;
  categorical_missing?: "keep_unknown" | "drop";
  /** 추천 추정. 탐색이 숫자 결측을 뺀 블록. 있으면 범주 빈칸은 미상으로 둔다. */
  sample_lock_blocks?: string[];
  pool_refit?: PoolRefit | null;
  outlier_iqr_multiplier?: number;
  include_partial?: boolean;
  /** B-05: 분석 표본에서 직거래 제외 (기본 OFF). 거래목록은 전체 유지. */
  exclude_direct_trades?: boolean;
  /** R0 — analysis_scope anchor (analysisUnits[0] non-crossParent) */
  anchor_region_code?: string;
  region_unit_hints?: AnalysisRegionUnitHint[];
}

export interface ScopeSampleFilterResponse {
  total: number;
  zone_types: { name: string; count: number }[];
  building_uses: { name: string; count: number }[];
  road_width_labels: { name: string; count: number }[];
  continuous: { name: string; min?: number | null; max?: number | null }[];
}

export interface SampleFilterState {
  zoneTypes: string[];
  buildingUses: string[];
  roadWidthLabels: string[];
  gross_area_min: string;
  gross_area_max: string;
  land_area_min: string;
  land_area_max: string;
  building_age_min: string;
  building_age_max: string;
}

export const EMPTY_SAMPLE_FILTER: SampleFilterState = {
  zoneTypes: [],
  buildingUses: [],
  roadWidthLabels: [],
  gross_area_min: "",
  gross_area_max: "",
  land_area_min: "",
  land_area_max: "",
  building_age_min: "",
  building_age_max: "",
};

export interface RegressionCoeff {
  name: string;
  estimate: number;
  std_err?: number | null;
  t_value?: number | null;
  p_value?: number | null;
  /** B-12: false면 rank 부족으로 한 값으로 정해지지 않는 계수 — SE·t·p 없음, 유의 집계 제외. */
  identifiable?: boolean;
}

/** B-12: 적합 전에 설계행렬에서 뺀 더미 열과 사유. */
export interface DesignColumnNote {
  name: string;
  reason: "all_zero" | "nested_duplicate";
  detail: string;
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

export interface VifEntry {
  name: string;
  vif?: number | null;
}

export interface PredictOptions {
  zone_types: string[];
  building_uses: string[];
  structure_groups?: string[];
  road_width_labels: string[];
  asset_types: string[];
  zone_reference?: string | null;
  building_use_reference?: string | null;
  structure_reference?: string | null;
  road_width_reference?: string | null;
  asset_type_reference?: string | null;
  region_leaves?: string[];
  region_reference?: string | null;
  continuous: { name: string; min?: number | null; max?: number | null }[];
}

export interface FunnelReason {
  code: string;
  label: string;
  n: number;
}

export interface FunnelStep {
  code: string;
  label: string;
  n: number;
  /** info: 행 수를 바꾸지 않는 표본 구성 정보 (F-1 대장 보강 연식) */
  kind: "remain" | "drop" | "info";
  note?: string | null;
  reasons?: FunnelReason[];
}

export interface SampleBreakdown {
  n_pool: number;
  n_fit: number;
  funnel: FunnelStep[];
}

export interface SampleCompositionGroup {
  n: number;
  median_price?: number | null;
  contract_year_counts: Record<string, number>;
  asset_type_counts: Record<string, number>;
}

export interface SampleComposition {
  excluded?: SampleCompositionGroup | null;
  retained: SampleCompositionGroup;
}

export interface SampleFlowVariable {
  key: keyof RegressionVariableSpec;
  label: string;
  kind: "continuous" | "categorical";
  handling: "excluded" | "unknown_kept";
  missing: number;
  recover_if_dropped: number;
  sequential_excluded: number;
  unknown_kept: number;
}

export interface SampleFlow {
  scope_n: number;
  partial_excluded: number;
  base_n: number;
  age_backfilled: number;
  variables: SampleFlowVariable[];
  missing_excluded_total: number;
  iqr_removed: number;
  final_n: number;
  dropped_from_formula: { key: string; label: string; reason: string }[];
  notices: {
    kind: "variable_loss" | "total_loss";
    key?: keyof RegressionVariableSpec | null;
    pct: number;
    count: number;
    recover_if_dropped?: number | null;
  }[];
}

export interface CoverageVariable {
  key: string;
  valid: number;
  missing: number;
  fill_rate: number;
  backfilled?: number;
}

export interface CoverageDropGain {
  key: string;
  gain: number;
}

export interface RegressionCoverageResponse {
  base_n: number;
  partial_excluded: number;
  variables: CoverageVariable[];
  analyzable_n: number;
  drop_gain: CoverageDropGain[];
  iqr_note?: string | null;
  sample_composition?: SampleComposition | null;
}

export interface CorrelationPoint {
  x: number;
  y: number;
}

/** 잔차 진단 (P5) — 집단별 요약 한 줄. */
export interface ResidualGroup {
  label: string;
  n: number;
  /** 중위 오차%. 양수 = 모형이 과소평가. */
  bias_pct: number;
  /** 나머지 표본 대비 초과 편향(%p). **화면에서 읽어야 할 숫자.** */
  excess_bias_pct: number;
  /** 평균 절대 오차 = 그 집단의 MAPE. */
  mape_pct: number;
  /** 그 집단 vs 나머지 Mann–Whitney (양측). */
  p_value?: number | null;
  significant: boolean;
}

export interface ResidualGroupSet {
  key: string;
  label: string;
  groups: ResidualGroup[];
  omitted_n: number;
  trimmed: boolean;
}

export interface ResidualScaleBin {
  label: string;
  n: number;
  fitted_median: number;
  abs_pct_median: number;
  spread_pct: number;
  /** B-01: 이 분위의 예측금액 ≤ 0 건수 */
  nonpositive_pred_n?: number;
}

export interface InfluentialTransaction {
  rank: number;
  transaction_id?: number | null;
  label: string;
  contract_year?: number | null;
  zone_type?: string | null;
  price: number;
  predicted: number;
  error_pct?: number | null;
  gross_area?: number | null;
  land_area?: number | null;
  building_age?: number | null;
  cooks_d: number;
  leverage?: number | null;
}

export interface CoefficientShift {
  name: string;
  before: number;
  after: number;
  /** 표준오차 배수. 1을 넘으면 소수 거래가 계수를 끌고 있다는 뜻. */
  shift_se?: number | null;
  shift_pct?: number | null;
}

export interface ResidualDiagnostics {
  n: number;
  residual_definition: string;
  /** 중위 오차% — 치우침은 이걸로 읽는다. */
  bias_pct: number;
  /** 평균 오차%. 작은 거래 쪽으로 끌리므로 참고값. */
  mean_bias_pct?: number | null;
  bias_note?: string | null;
  /** x=예측금액, y=오차%. */
  points: CorrelationPoint[];
  scale_bins: ResidualScaleBin[];
  het_p_value?: number | null;
  het_note?: string | null;
  groups: ResidualGroupSet[];
  influential: InfluentialTransaction[];
  refit_shifts: CoefficientShift[];
  refit_note?: string | null;
  warning?: string | null;
  /** B-01: in-sample 예측금액 ≤ 0 거래 수 */
  nonpositive_pred_n?: number;
  nonpositive_pred_note?: string | null;
}

export interface RegressionLevelResult {
  analysis?: import("../../shared/regression-ui/types").RegressionAnalysisContext | null;
  admin_level: "sigungu" | "gu" | "eupmyeondong" | "beopjungri";
  scope_label?: string | null;
  n: number;
  r_squared?: number | null;
  adj_r_squared?: number | null;
  f_statistic?: number | null;
  f_p_value?: number | null;
  significant_count: number;
  equation: string;
  coefficients: RegressionCoeff[];
  vif?: VifEntry[];
  vif_warning?: string | null;
  predict_options?: PredictOptions | null;
  warning?: string | null;
  mape?: number | null;
  /** 초점 식만. 모형 추천과 같은 연도 롤링 CV. */
  cv_mape?: number | null;
  cv_folds?: number;
  confirm_cv_mape?: number | null;
  confirm_cv_note?: string | null;
  categorical_missing?: "keep_unknown" | "drop";
  n_excluded_missing?: number;
  missing_treatment_label?: string;
  sample?: SampleBreakdown | null;
  /** 초점 모형만 (P5). 상위 비교에는 없다. */
  residuals?: ResidualDiagnostics | null;
  /** B-12: 값이 모두 0인 더미·내포 중복 유형 더미 제외 기록 */
  dropped_design_columns?: DesignColumnNote[];
  /** B-12: 열 정리 뒤에도 남은 식별 경고 (화면 노출) */
  identification_warning?: string | null;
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

export interface RegressionRunResponse {
  primary: RegressionLevelResult;
  comparisons: RegressionLevelResult[];
  focus_admin_level?: "sigungu" | "gu" | "eupmyeondong" | "beopjungri" | null;
  focus_scope_label?: string | null;
  correlations: CorrelationSeries[];
  partial_regressions?: PartialRegressionSeries[];
  correlation_admin_level?: "sigungu" | "gu" | "eupmyeondong" | "beopjungri" | null;
  correlation_scope_label?: string | null;
  correlation_n?: number | null;
  analysis_scope?: AnalysisScope | null;
  explain?: AnalysisExplain | null;
  include_partial?: boolean;
  partial_tx_count?: number;
  partial_n_note?: string | null;
  age_backfilled?: number | null;
  sample_composition?: SampleComposition | null;
  sample_flow?: SampleFlow | null;
}

export interface RegressionPredictRequest extends RegressionRunRequest {
  expected_model_signature?: string;
  /** 화면은 70/80/95를 항상 보낸다. 없으면 서버는 95로 계산한다. */
  interval_level?: 0.7 | 0.8 | 0.95;
  admin_level: "sigungu" | "gu" | "eupmyeondong" | "beopjungri";
  gross_area?: number;
  land_area?: number;
  building_age?: number;
  road_code?: number;
  road_width_label?: string;
  zone_type?: string;
  building_use?: string;
  structure_group?: string;
  predict_asset_type?: string;
  region_leaf?: string;
}

export interface ContinuousExtrapolation {
  name: string;
  label: string;
  min: number;
  max: number;
  value: number;
  level: number;
  bound_ratio: number;
}

export interface PredictInputRange {
  name: string;
  label: string;
  value: number;
  min: number;
  max: number;
  level: number;
  inside: boolean;
}

export interface DesignContinuousColumn {
  input_name: string;
  column: string;
  log_transformed?: boolean;
}

export interface DesignCategoryLink {
  kind: string;
  entered: boolean;
  selected_value: string;
  reference?: string | null;
  column?: string | null;
  coefficient_row?: boolean;
}

export interface InputDesignMap {
  intercept?: string;
  continuous_columns?: DesignContinuousColumn[];
  categories?: DesignCategoryLink[];
}

export interface UnitAreaStatus {
  basis: "land_area" | "gross_area";
  status: "ok" | "missing" | "non_positive" | "non_finite" | "non_representable";
  area_m2?: number | null;
}

export interface UnitEstimateValue {
  basis: "land_area" | "gross_area";
  per: "m2" | "pyeong";
  stat: "estimate" | "pi_lower" | "pi_upper" | "ci_lower" | "ci_upper";
  value: number;
  unit?: "만원/㎡" | "만원/평";
  area_m2?: number;
}

export interface UnitEstimates {
  areas?: UnitAreaStatus[];
  values?: UnitEstimateValue[];
}

export interface RegressionPredictResponse {
  admin_level: "sigungu" | "gu" | "eupmyeondong" | "beopjungri";
  scope_label?: string | null;
  n: number;
  y_hat: number;
  pi_lower: number;
  pi_upper: number;
  ci_lower: number;
  ci_upper: number;
  interval_level?: number;
  duan_factor?: number | null;
  price_base_year?: number | null;
  response_scale?: ResponseScale;
  extrapolation_level?: number;
  y_hat_suppressed?: boolean;
  input_ranges?: PredictInputRange[];
  unit_estimates?: UnitEstimates | null;
  verified_model_signature?: string | null;
  input_design_map?: InputDesignMap | null;
  /** B-01: 점추정 ≤ 0 — 선형식 계산 결과(값은 그대로 표시) */
  nonpositive_estimate?: boolean;
  /** B-01: 점추정 > 0, 구간 하한 < 0 */
  negative_lower_bound?: boolean;
  continuous_assessments?: ContinuousExtrapolation[];
  warnings: string[];
  explain?: AnalysisExplain | null;
}

export interface ModelMetrics {
  model_type: ResponseScale;
  adj_r_squared?: number | null;
  mape?: number | null;
  rmse?: number | null;
  cv_mape?: number | null;
  cv_folds?: number;
  cv_method?: string | null;
}

export interface ModelComparison {
  log?: ModelMetrics | null;
  linear?: ModelMetrics | null;
  loglog?: ModelMetrics | null;
  recommended: ResponseScale;
  metric_basis: "cv" | "insample";
  confidence_stars: number;
  confidence_label?: string | null;
}

export interface ExcludedBlockReason {
  code: string;
  message: string;
  metric_value?: number | null;
}

export interface ExcludedBlock {
  block_id: string;
  label: string;
  reasons: ExcludedBlockReason[];
}

export interface ForwardStepInfo {
  added_block: string;
  block_label: string;
  aic_before: number;
  aic_after: number;
}

export interface RegressionSelectionRequest extends RegressionRunRequest {
  candidate_blocks?: string[];
  max_candidates?: number;
  ranking_metric?: "aic" | "bic" | "mape" | "adj_r2";
  profile_version?: string | null;
  profile_as_of_month?: string | null;
  profile_window_years?: number | null;
  profile_twin_neighbors?: ProfileTwinCandidateNeighbor[];
  /** 사용자가 고른 쌍둥이. 있으면 그 지역만 한 표본으로 합친다. */
  selected_twin_codes?: string[];
  twin_search_region_code?: string;
  /** R3.5 — true일 때만 Twin 2단계 실행 (기본 false, 사용자 opt-in) */
  run_stage2?: boolean;
  /** Twin 실험2 — Local + Twin 1위 표본에서 예측형 식 재탐색 (확인용) */
  run_stage2_research?: boolean;
}

export interface CandidateValidationSummary {
  candidate_id: string;
  accepted: boolean;
  checks: Record<string, boolean>;
  reasons: string[];
  warnings: string[];
}

/** Local 또는 Twin Pooling 후보 하나의 실측 지표 — evaluate_pooling_candidates 결과.
 *  candidate_id: "local" 또는 "twin_pool_n{k}"(V2 — pool 조합별). */
export interface PoolingCandidateMetrics {
  candidate_id: string;
  label: string;
  n: number;
  region_codes: string[];
  adj_r_squared?: number | null;
  mape?: number | null;
  cv_mape?: number | null;
  cv_folds?: number | null;
  aic?: number | null;
  bic?: number | null;
  joint_f_tests?: Record<string, JointFTest>;
}

/** 1위·2위 후보 간 성능 격차 기반 신뢰도 — V1 휴리스틱. */
export interface DecisionConfidence {
  stars: number;
  grade: string;
  metric_gap_pct?: number | null;
  note?: string | null;
}

/** Twin 개별 후보 지역의 Pooling hard gate 결과(V2). price_gate=null은 표본 부족으로 생략. */
export interface TwinGateResult {
  region_code: string;
  rank?: number | null;
  similarity_score?: number | null;
  price_ratio?: number | null;
  price_gate?: boolean | null;
  adjacency_gate: boolean;
  accepted: boolean;
  reasons: string[];
}

/** Local vs Twin Pooling(복수 조합) 실측 비교 — "후보는 제안, Validation이 선택"을 API로 구현. */
export interface PoolingEvaluation {
  candidates: PoolingCandidateMetrics[];
  decision: string;
  decision_reason: string;
  decision_confidence?: DecisionConfidence | null;
  twin_gates: TwinGateResult[];
}

/**
 * Regional Profile-native Twin (v21) — GET /api/regional-profile/twins/{eup} · twins-beop/{beop}.
 * Regional Profile Twin algo 21 전용 (`/api/regional-profile/twins*`).
 */
export interface ProfileTwinNeighborItem {
  rank: number;
  twin_eupmyeondong_code?: string | null;
  twin_eupmyeondong_name?: string | null;
  twin_beopjungri_code?: string | null;
  twin_beopjungri_name?: string | null;
  twin_sigungu_code?: string | null;
  twin_sigungu_name: string;
  twin_sido_name: string;
  similarity_score: number;
  detail_scores?: Record<string, unknown> | null;
}

export interface ProfileTwinNeighborsResponse {
  profile_version: string;
  window_years: number;
  algorithm_version: number;
  scope?: string | null;
  as_of_month?: string | null;
  batch_key?: string | null;
  anchor_eupmyeondong_code?: string | null;
  anchor_beopjungri_code?: string | null;
  neighbors: ProfileTwinNeighborItem[];
}

/** RegressionSelectionRequest.profile_twin_neighbors 원소 — Candidate Provider 정규화 계약. */
export interface ProfileTwinCandidateNeighbor {
  region_code: string;
  similarity_score?: number | null;
  detail_scores?: Record<string, unknown> | null;
  structure_score?: number | null;
}

export interface RegressionSuggestResponse {
  recommended_blocks: string[];
  recommended_variables: RegressionVariableSpec;
  response_scale: ResponseScale;
  model_comparison?: ModelComparison | null;
  metrics: ModelMetrics;
  excluded: ExcludedBlock[];
  forward_steps: ForwardStepInfo[];
  n: number;
  selection_n?: number;
  candidate_union_variables?: string[];
  validation_contract_version?: string | null;
  joint_f_tests?: Record<string, JointFTest>;
  candidate_validations?: CandidateValidationSummary[];
  pooling_evaluation?: PoolingEvaluation | null;
  scope_label?: string | null;
  warnings: string[];
  explain?: AnalysisExplain | null;
}

export interface JointFTest {
  f_statistic?: number | null;
  p_value?: number | null;
  df_restriction?: number | null;
  df_resid?: number | null;
  tested: boolean;
}

export interface CvCoverage {
  requested_years?: number[];
  failure_reasons?: Record<string, string>;
  status?: "available" | "partial" | "unavailable";
  evaluation_signature?: string | null;
  mape?: number | null;
  folds?: number;
  n_trades?: number;
  years?: number[];
}

export interface CandidateCvReport {
  search?: CvCoverage;
  confirm?: CvCoverage;
}

export interface ModelCandidate {
  rank: number;
  blocks: string[];
  variables: RegressionVariableSpec;
  response_scale: ResponseScale;
  metrics: ModelMetrics;
  model_comparison?: ModelComparison | null;
  aic?: number | null;
  bic?: number | null;
  joint_f_tests?: Record<string, JointFTest>;
  coefficients?: RegressionCoeff[];
  cv_report?: CandidateCvReport | null;
}

export interface RegressionCompareResponse {
  candidates_by_aic: ModelCandidate[];
  candidates_by_bic: ModelCandidate[];
  candidates_by_mape: ModelCandidate[];
  candidates_by_cv_mape?: ModelCandidate[];
  n: number;
  selection_n?: number;
  candidate_union_variables?: string[];
  validation_contract_version?: string | null;
  candidate_validations?: CandidateValidationSummary[];
  pooling_evaluation?: PoolingEvaluation | null;
  scope_label?: string | null;
  total_subsets: number;
  truncated: boolean;
  warnings: string[];
  explain?: AnalysisExplain | null;
}
