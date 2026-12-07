import type { AiContextPayload } from "../ai-assistant/aiClient";
import type {
  AnalysisScope, ModelCandidate, PredictOptions, RecommendationPoolCandidate, RegressionRecommendResponse,
  RegressionRunRequest, TwinSampleDetail,
} from "../../frontend-built/src/types";
import { builtAnalysisScopeKey } from "../../frontend-built/src/utils/builtAnalysisScopeKey";
import { regressionCategories, type Ai2PredictionEvidence } from "./builtEvidence";

type Mode = "predict" | "explain";
export type LocalEvidenceView = {
  candidate: ModelCandidate;
  mode: Mode;
  label: string;
  estimateOpen: boolean;
  stage: RegressionRecommendResponse["stage1"];
};
export type TwinEvidenceView = { poolIndex: number; twin1Open: boolean; twin2Open: boolean };
type Choice = { code: string; rank: number; label: string; similarityScore?: number | null };

export function ai2ExploreScopeKey(request: RegressionRunRequest) {
  return JSON.stringify([builtAnalysisScopeKey(request), request.categorical_missing ?? "keep_unknown",
    request.road_code_min ?? null, request.road_code_max ?? null]);
}

export function twinComparison(
  data: RegressionRecommendResponse, poolIndex: number, twin1State: string, twin2State: string,
) {
  const { stage1, stage2 } = data;
  const pools = stage2?.pools ?? [];
  const twin1 = stage2?.inspect_pool ?? pools[Math.min(poolIndex, Math.max(0, pools.length - 1))];
  const twin2 = stage2?.research;
  const local = stage1.primary;
  const paired = Boolean(stage2?.ran && twin1?.scored_on === "anchor_common");
  return {
    twin1, twin2, paired,
    modelValues: [
      { title: "Local", n: stage1.fit_n, adj: local.metrics.adj_r_squared,
        search: paired ? twin1?.paired_local_cv_mape : local.metrics.cv_mape,
        confirm: paired ? twin1?.paired_local_confirm_cv_mape : local.cv_report?.confirm?.mape,
        evalN: paired ? twin1?.paired_local_confirm_eval_n : null,
        status: stage1.representative_confirmed === false ? "대표모형 미확정" : "기준선", scale: local.response_scale },
      { title: "Twin1", n: stage2?.ran ? twin1?.n : null, adj: stage2?.ran ? twin1?.adj_r_squared : null,
        search: stage2?.ran ? twin1?.cv_mape : null, confirm: stage2?.ran ? twin1?.confirm_cv_mape : null,
        evalN: stage2?.ran ? twin1?.confirm_eval_n : null, status: twin1State,
        scale: stage2?.ran ? twin1?.response_scale ?? stage2.fixed_response_scale : null },
      { title: "Twin2", n: stage2?.research_ran ? twin2?.n : null, adj: stage2?.research_ran ? twin2?.adj_r_squared : null,
        search: stage2?.research_ran ? twin2?.cv_mape : null, confirm: stage2?.research_ran ? twin2?.confirm_cv_mape : null,
        evalN: stage2?.research_ran ? twin2?.confirm_eval_n : null, status: twin2State,
        scale: stage2?.research_ran ? twin2?.response_scale : null },
    ] as const,
  };
}

function candidateRow(candidate: ModelCandidate, data: RegressionRecommendResponse, mode: Mode) {
  const stage = data.stage1;
  const best = mode === "predict" ? stage.primary : stage.alternate;
  const judgment = mode === "predict" ? stage.predictive_judgments?.find(item => item.rank === candidate.rank) : undefined;
  return {
    rank: candidate.rank, variables: candidate.blocks, scale: candidate.response_scale, fit_n: stage.fit_n,
    adj_r_squared: candidate.metrics.adj_r_squared, train_mape: candidate.metrics.mape,
    search_cv_mape: candidate.metrics.cv_mape, confirm_cv_mape: candidate.cv_report?.confirm?.mape,
    aic: candidate.aic, cv_gap_pp: judgment?.cv_gap_pp,
    judgment: best?.response_scale === candidate.response_scale && best.blocks.join(",") === candidate.blocks.join(",")
      ? "추천 모형" : judgment?.label.replace("예측 최소", "탐색 오차 최저") ?? "비교 후보",
  };
}

function modelDetail(candidate: ModelCandidate, mode: Mode, refit?: PredictOptions | null) {
  return {
    mode: mode === "predict" ? "예측형" : "설명형",
    rank: candidate.rank,
    scale: candidate.response_scale,
    variables: candidate.blocks,
    coefficients: candidate.coefficients?.map(({ name, estimate, p_value }) => ({ name, estimate, p_value })),
    refit_reference_categories: refit ? regressionCategories(refit).reference_categories : undefined,
    reference_status: refit ? "화면 추정용 재적합의 엔진 기준값" : "탐색 후보 자료에 기준 범주 미제공",
  };
}

function factualNotes(items: string[]) {
  return [...new Set(items.flatMap(item => item.split(/(?<=[.!?])\s+/))
    .filter(item => item && !/(?:하세요|마세요|십시오|바랍니다|하시오)[.!?]?$/.test(item)))];
}

function period(time: AnalysisScope["time"]) {
  return { as_of_month: time.as_of_month, window_years: time.window_years,
    contract_year_from: time.contract_year_from, contract_year_to: time.contract_year_to };
}

type Input = {
  scopeKey: string;
  resultScopeKey: string | null;
  data: RegressionRecommendResponse | null | undefined;
  selected?: LocalEvidenceView | null;
  selectedRefit?: PredictOptions | null;
  twinView?: TwinEvidenceView | null;
  choices?: Choice[];
  regionNames?: Record<string, string>;
  checked?: string[];
  executed?: string[];
  profile?: { asOf?: string | null; years?: number | null };
  twinStatus?: string;
  researchStatus?: string;
  predictions?: Partial<Record<"candidate" | "twin1" | "twin2", Ai2PredictionEvidence>>;
};

export function buildAi2ExploreEvidence(input: Input) {
  const { data, scopeKey, resultScopeKey, profile, predictions, selectedRefit, twinView } = input;
  if (!data || resultScopeKey !== scopeKey) return null;
  const { stage1, stage2, analysis_scope: scope } = data;
  const selected = input.selected?.stage === stage1 ? input.selected : null;
  const selectedModel = selected ? modelDetail(selected.candidate, selected.mode, selectedRefit) : undefined;
  const sameSelected = (candidate: ModelCandidate | null | undefined, mode: Mode) =>
    selected?.mode === mode && candidate?.response_scale === selected.candidate.response_scale &&
    candidate?.blocks.join(",") === selected.candidate.blocks.join(",");
  const prediction = selected && selected.estimateOpen && predictions?.candidate
    ? { ...predictions.candidate, model_label: (selected.mode === "predict" ? "예측형 " : "설명형 ") + selected.candidate.rank + "위" }
    : undefined;
  const profileChoices = input.choices ?? [];
  const current = input.checked ?? [];
  const executed = input.executed ?? [];
  const selectionChanged = Boolean(stage2?.ran && (current.length !== executed.length || current.some(code => !executed.includes(code))));
  const twin1State = stage2?.model_eligibility?.twin1?.status === "ineligible" ? "Local 유지" : input.twinStatus ?? "계산 완료";
  const twin2State = stage2?.model_eligibility?.twin2?.status === "below_criteria" ? "기준 미달 모형" : input.researchStatus ?? "계산 완료";
  const { twin1, twin2, paired, modelValues } = twinComparison(data, twinView?.poolIndex ?? 0, twin1State, twin2State);
  const comparison = modelValues.filter(row => row.title !== "Twin2" || stage2?.research_ran);
  const [localComparison, twin1Comparison] = modelValues;
  const commonConfirmN = paired && localComparison.evalN != null && localComparison.evalN > 0 &&
    twin1Comparison.evalN === localComparison.evalN &&
    (!stage2?.research_ran || (twin2?.scored_on === "anchor_common" &&
      twin2.confirm_eval_n === localComparison.evalN &&
      twin2.paired_local_confirm_eval_n === localComparison.evalN &&
      twin2.paired_local_confirm_cv_mape === localComparison.confirm))
    ? localComparison.evalN : undefined;
  const comparisonLabels = {
    Local: "모형 탐색 예측형 " + stage1.primary.rank + "위 (탐색 공통 적합 표본)",
    Twin1: "Twin1 확장 모형",
    Twin2: "Twin2 확장 표본 재탐색 모형",
  };
  const place = (code: string) => {
    const name = input.regionNames?.[code] ?? profileChoices.find(item => item.code === code)?.label
      ?? scope.region_units.find(unit => unit.code === code)?.name
      ?? (scope.anchor_unit?.code === code ? scope.anchor_unit.name : undefined);
    return name?.trim() && !/\d{8,}/.test(name) ? name : undefined;
  };
  const names = (codes: string[]) => codes.map(place).filter((name): name is string => Boolean(name));
  const poolSummary = (pool: RecommendationPoolCandidate | null | undefined) => pool ? {
    n: pool.n, regions: names(pool.region_codes), region_count: pool.region_codes.length, period: period(scope.time),
    scale: pool.response_scale, variables: pool.blocks, adj_r_squared: pool.adj_r_squared, train_mape: pool.mape,
    search_cv_mape: pool.cv_mape, confirm_cv_mape: pool.confirm_cv_mape,
    search_eval_n: pool.search_eval_n, confirm_eval_n: pool.confirm_eval_n,
  } : undefined;
  const checks = (rows: TwinSampleDetail[]) => rows.map(row => ({
    region: place(row.region_code), rank: row.rank, role: row.role, status: row.status, basis: row.count_basis,
    raw_count: row.raw_count, effective_count: row.effective_count, min_required: row.min_required,
    final_effective_count: row.final_effective_count, local_count: row.local_count,
  }));
  const verdict = stage2?.twin_validation;
  const twins = profileChoices.length || stage2?.ran ? {
    profile_period: profile ? { as_of_month: profile.asOf, window_years: profile.years } : undefined,
    candidates: profileChoices.map(({ code, rank, similarityScore }) => ({ region: place(code), rank, similarity: similarityScore })),
    checked_regions: names(current),
    executed_regions: stage2?.ran ? names(executed) : undefined,
    selection_changed: selectionChanged,
    twin1_ran: Boolean(stage2?.ran), twin2_ran: Boolean(stage2?.research_ran),
    twin1: stage2?.ran ? poolSummary(twin1) : undefined,
    twin2: stage2?.research_ran ? poolSummary(twin2) : undefined,
    regional_checks: stage2?.ran ? checks([...(stage2.twin_validation_details ?? []), ...(stage2.anchor_status ?? [])]) : undefined,
    validation: verdict ? { verdict: verdict.verdict, label: verdict.label_ko, basis: verdict.judgment_basis_ko,
      epsilon_pp: verdict.epsilon_pp, cv_mape_delta: verdict.cv_mape_delta } : undefined,
    comparison: stage2?.ran ? comparison.map(row => ({ ...row, model_label: comparisonLabels[row.title] })) : undefined,
    comparison_scope: stage2?.ran ? {
      local_region: scope.scope_label, period: period(scope.time), common_anchor_evaluation: paired,
      local_cv_basis: paired ? "Twin1 검사 풀과 공통인 선택 지역 거래의 재채점값" : "Local 탐색 자체 검증값",
      common_confirm_eval_n: commonConfirmN,
    } : undefined,
  } : undefined;
  return { scopeKey, local: {
    sample: { region: scope.scope_label, query_n: scope.scope_n_tx, selection_n: stage1.selection_n,
      fit_n: stage1.fit_n, period: period(scope.time) },
    predictive: stage1.candidates_predictive.map(candidate => candidateRow(candidate, data, "predict")),
    explanatory: stage1.candidates_explanatory.map(candidate => candidateRow(candidate, data, "explain")),
    predictive_best: modelDetail(stage1.primary, "predict", sameSelected(stage1.primary, "predict") ? selectedRefit : undefined),
    explanatory_best: stage1.alternate ? modelDetail(stage1.alternate, "explain", sameSelected(stage1.alternate, "explain") ? selectedRefit : undefined) : undefined,
    selected: selectedModel,
    representative_confirmed: stage1.representative_confirmed,
    ranking_basis: stage1.ranking_basis_label,
    notes: factualNotes([...data.warnings, stage1.representative_note ?? "", ...(stage1.sample_drop_notes ?? []),
      ...(stage1.provision_notes ?? []), ...(stage1.parity_notes ?? []), stage1.assessed_side?.note ?? ""]),
  }, twins, predictions: {
    candidate: prediction,
    twin1: stage2?.ran && !selectionChanged && twinView?.twin1Open && predictions?.twin1
      ? { ...predictions.twin1, model_label: "Twin1", regions: twin1 ? names(twin1.region_codes) : [] } : undefined,
    twin2: stage2?.research_ran && !selectionChanged && twinView?.twin2Open && predictions?.twin2
      ? { ...predictions.twin2, model_label: "Twin2", regions: twin2 ? names(twin2.region_codes) : [] } : undefined,
  } };
}

export type Ai2ExploreEvidence = NonNullable<ReturnType<typeof buildAi2ExploreEvidence>>;

export function attachAi2ExploreEvidence(context: AiContextPayload, view: Ai2ExploreEvidence | null, scopeKey: string) {
  if (!view || view.scopeKey !== scopeKey) return context;
  const facts = context.facts ?? {};
  const fitN = (facts.primary as { n?: number } | undefined)?.n;
  const basicValidation = typeof fitN === "number" ? {
    fit_n: fitN,
    basis: "기본 회귀의 검증은 기본 회귀 자체 표본을 연도별로 나눠 계산합니다.",
    comparison_relation: view.twins?.comparison_scope?.common_anchor_evaluation
      ? "쌍둥이 비교표의 Local 검증은 Twin1 검사 풀과 공통인 선택 지역 거래로 다시 채점합니다. 기본 회귀에는 이 공통 거래 제한이 적용되지 않습니다."
      : "Local은 모형 탐색의 예측형 기준선이며, 기본 회귀와 검증 지표가 각각 계산됩니다.",
  } : undefined;
  return { ...context, facts: { ...facts,
    screen_local_explore: { ...view.local, basic_regression_validation: basicValidation },
    screen_twin_explore: view.twins && { ...view.twins, basic_regression_validation: basicValidation },
    screen_predictions: { ...(facts.screen_predictions as object | undefined), ...view.predictions },
  } };
}
