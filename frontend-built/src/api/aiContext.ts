import type { AiContextPayload, AiPurpose } from "@ch2/ai-assistant/aiClient";

function screenManwon(value: number | null | undefined): number | undefined {
  if (value == null || !Number.isFinite(value)) return undefined;
  return Math.round(value);
}
import type {
  RegressionCompareResponse,
  RegressionLevelResult,
  RegressionPredictResponse,
  RegressionRecommendResponse,
  RegressionRunResponse,
  RegressionSuggestResponse,
  ResponseScale,
} from "../types";

export function buildBuiltModelSelectionContext(
  data: RegressionSuggestResponse | RegressionCompareResponse,
  opts: {
    regionLabel: string;
    assetType: string;
    mode: "suggest" | "compare";
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "built",
    panel: "ModelSelectionCard",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...(data as unknown as Record<string, unknown>),
      selection_mode: opts.mode,
    },
  };
}

export function buildBuiltScatterContext(
  regData: RegressionRunResponse,
  opts: {
    regionLabel: string;
    assetType: string;
    responseScale?: ResponseScale;
    activeTab?: "raw" | "partial";
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "built",
    panel: "RegressionScatterCard",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...(regData as unknown as Record<string, unknown>),
      response_scale: opts.responseScale ?? "linear",
      scatter_tab: opts.activeTab ?? "raw",
    },
  };
}

export function buildBuiltRecommendContext(
  data: RegressionRecommendResponse,
  opts: {
    regionLabel: string;
    assetType: string;
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "built",
    panel: "RecommendationCard",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: data as unknown as Record<string, unknown>,
  };
}

function regressionValidation(raw: unknown) {
  const source = record(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  put(copy, "status", text(source.status));
  put(copy, "requested_folds", finite(source.requested_folds));
  put(copy, "completed_folds", finite(source.completed_folds));
  const failures = copyRows(source.failures, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "reason", text(row.reason));
    return filled(item);
  });
  if (failures.length > 0) copy.failures = failures;
  return filled(copy);
}

function regressionAnalysis(raw: unknown) {
  const source = record(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  const conditions = record(source.conditions);
  if (conditions) {
    const kept: Record<string, unknown> = {};
    put(kept, "exclude_outliers_iqr", flag(conditions.exclude_outliers_iqr));
    put(kept, "outlier_iqr_multiplier", finite(conditions.outlier_iqr_multiplier));
    if (Object.keys(kept).length > 0) copy.conditions = kept;
  }
  const metrics = copyRows(source.metrics, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "role", text(row.role));
    const validation = regressionValidation(row.validation);
    if (validation) item.validation = validation;
    return filled(item);
  });
  if (metrics.length > 0) copy.metrics = metrics;
  const steps = copyRows(source.sample_steps, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "label", text(row.label));
    put(item, "n", finite(row.n));
    return filled(item);
  });
  if (steps.length > 0) copy.sample_steps = steps;
  return filled(copy);
}

function regressionCoefficients(raw: unknown) {
  return copyRows(raw, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "name", text(row.name));
    put(item, "label", text(row.label));
    put(item, "coef", finite(row.coef));
    put(item, "estimate", finite(row.estimate));
    put(item, "p", finite(row.p));
    put(item, "p_value", finite(row.p_value));
    return filled(item);
  });
}

function builtPredictOptions(raw: unknown) {
  const source = record(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  for (const key of ["zone_reference", "building_use_reference", "structure_reference", "road_width_reference", "asset_type_reference", "region_reference"]) {
    put(copy, key, text(source[key]));
  }
  const continuous = copyRows(source.continuous, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "label", text(row.label));
    put(item, "name", text(row.name));
    put(item, "min", finite(row.min));
    put(item, "max", finite(row.max));
    return filled(item);
  });
  if (continuous.length > 0) copy.continuous = continuous;
  return filled(copy);
}

function builtSample(raw: unknown) {
  const source = record(raw);
  if (!source) return undefined;
  const funnel = copyRows(source.funnel, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "label", text(row.label));
    put(item, "n", finite(row.n));
    const reasons = copyRows(row.reasons, (reason) => {
      const kept: Record<string, unknown> = {};
      put(kept, "label", text(reason.label));
      put(kept, "n", finite(reason.n));
      return filled(kept);
    });
    if (reasons.length > 0) item.reasons = reasons;
    return filled(item);
  });
  return funnel.length > 0 ? { funnel } : undefined;
}

function builtLevel(raw: unknown) {
  const source = record(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  for (const key of ["n", "r_squared", "adj_r_squared", "mape", "cv_mape", "f_p_value", "confirm_cv_mape", "n_excluded_missing"]) {
    put(copy, key, finite(source[key]));
  }
  put(copy, "scope_label", text(source.scope_label));
  put(copy, "warning", text(source.warning));
  put(copy, "missing_treatment_label", text(source.missing_treatment_label));
  const coefficients = regressionCoefficients(source.coefficients);
  if (coefficients.length > 0) copy.coefficients = coefficients;
  const options = builtPredictOptions(source.predict_options);
  if (options) copy.predict_options = options;
  const analysis = regressionAnalysis(source.analysis);
  if (analysis) copy.analysis = analysis;
  const sample = builtSample(source.sample);
  if (sample) copy.sample = sample;
  const dropped = copyRows(source.dropped_design_columns, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "name", text(row.name));
    put(item, "reason", text(row.reason));
    put(item, "detail", text(row.detail));
    return filled(item);
  });
  if (dropped.length > 0) copy.dropped_design_columns = dropped;
  return filled(copy);
}

function builtScope(raw: unknown) {
  const source = record(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  const filters = record(source.sample_filters);
  if (filters) {
    const kept: Record<string, unknown> = {};
    put(kept, "exclude_outliers_iqr", flag(filters.exclude_outliers_iqr));
    put(kept, "outlier_iqr_multiplier", finite(filters.outlier_iqr_multiplier));
    if (Object.keys(kept).length > 0) copy.sample_filters = kept;
  }
  put(copy, "include_partial", flag(source.include_partial));
  put(copy, "partial_tx_count", finite(source.partial_tx_count));
  put(copy, "scope_n_tx", finite(source.scope_n_tx));
  put(copy, "exclude_direct_trades", flag(source.exclude_direct_trades));
  put(copy, "direct_tx_excluded", finite(source.direct_tx_excluded));
  return filled(copy);
}

/** 복합 회귀 문맥은 서버가 읽는 키만 담는다. 잔차 점과 거래 ID는 넣지 않는다. */
function builtRegressionFacts(raw: unknown): Record<string, unknown> {
  const source = record(raw) ?? {};
  const facts: Record<string, unknown> = {};
  put(facts, "response_scale", text(source.response_scale));
  put(facts, "scatter_tab", text(source.scatter_tab));
  put(facts, "include_partial", flag(source.include_partial));
  put(facts, "partial_tx_count", finite(source.partial_tx_count));
  const primary = builtLevel(source.primary);
  if (primary) facts.primary = primary;
  const scope = builtScope(source.analysis_scope);
  if (scope) facts.analysis_scope = scope;
  const partials = copyRows(source.partial_regressions, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "label", text(row.label));
    put(item, "variable", text(row.variable));
    put(item, "beta", finite(row.beta));
    put(item, "p_value", finite(row.p_value));
    put(item, "partial_r_squared", finite(row.partial_r_squared));
    return filled(item);
  });
  if (partials.length > 0) facts.partial_regressions = partials;
  const correlations = copyRows(source.correlations, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "label", text(row.label));
    put(item, "variable", text(row.variable));
    put(item, "pearson_r", finite(row.pearson_r));
    return filled(item);
  });
  if (correlations.length > 0) facts.correlations = correlations;
  const comparisons = copyRows(source.comparisons, (row) => {
    const item: Record<string, unknown> = {};
    put(item, "scope_label", text(row.scope_label));
    return filled(item);
  });
  if (comparisons.length > 0) facts.comparisons = comparisons;
  return facts;
}

export function buildBuiltRegressionContext(
  regData: RegressionRunResponse,
  opts: {
    regionLabel: string;
    assetType: string;
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "built",
    panel: "RegressionCard",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: builtRegressionFacts(regData),
  };
}

function record(value: unknown): Record<string, unknown> | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  return value as Record<string, unknown>;
}

function finite(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function text(value: unknown): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

function flag(value: unknown): boolean | undefined {
  return typeof value === "boolean" ? value : undefined;
}

function put(target: Record<string, unknown>, key: string, value: unknown) {
  if (value !== undefined) target[key] = value;
}

function filled(value: Record<string, unknown>): Record<string, unknown> | undefined {
  return Object.keys(value).length > 0 ? value : undefined;
}

function dependentLabel(analysis: Record<string, unknown> | undefined): string | undefined {
  const target = analysis?.target;
  const name = target === "complex_median_unit_price" ? "단지 중앙단가"
    : target === "unit_price" ? "토지 단가"
    : target === "price" ? "거래금액"
    : undefined;
  if (!name) return undefined;
  const unit = text(analysis?.target_unit);
  return unit ? `${name} (${unit})` : name;
}

function knownScale(value: unknown): ResponseScale | undefined {
  return value === "linear" || value === "log" || value === "loglog" ? value : undefined;
}

const COEFFICIENT_LABELS: Record<string, string> = {
  const: "절편",
  gross_area: "연면적",
  land_area: "대지면적",
  building_age: "연식",
  road_code: "도로",
  assessed_land_price: "개별공시지가",
};

function coefficientLabel(name: string, assetType: string | undefined, scale: ResponseScale | undefined): string {
  const base = COEFFICIENT_LABELS[name];
  if (base) {
    if (name === "assessed_land_price" || (scale === "loglog" && (name === "gross_area" || name === "land_area"))) {
      return `log(${base})`;
    }
    return base;
  }
  if (name.startsWith("zone_")) return `용도지역·${name.slice(5)}`;
  if (name.startsWith("use_")) {
    const prefix = assetType === "detached" ? "주택유형" : "건축물용도";
    return `${prefix}·${name.slice(4)}`;
  }
  if (name.startsWith("struct_")) return `구조·${name.slice(7)}`;
  if (name.startsWith("road_")) return `도로조건·${name.slice(5)}`;
  if (name.startsWith("atype_")) {
    const labels: Record<string, string> = { commercial: "상업", factory: "공장", detached: "단독" };
    const key = name.slice(6);
    return `유형·${labels[key] ?? key}`;
  }
  if (name.startsWith("loc_")) return `지역·${name.slice(4)}`;
  return name;
}

function metricByRole(analysis: Record<string, unknown> | undefined, role: string) {
  if (!Array.isArray(analysis?.metrics)) return undefined;
  return analysis.metrics.map(record).find((item) => item?.role === role);
}

function validationPhase(metric: Record<string, unknown> | undefined) {
  const source = record(metric?.validation);
  if (!source) return undefined;
  const phase: Record<string, unknown> = {};
  put(phase, "requested_folds", finite(source.requested_folds));
  put(phase, "completed_folds", finite(source.completed_folds));
  put(phase, "evaluated_n", finite(source.evaluated_n));
  put(phase, "reason", text(source.reason));
  for (const key of ["requested_years", "completed_years"] as const) {
    if (!Array.isArray(source[key])) continue;
    const years = source[key].filter((item): item is number => finite(item) !== undefined);
    if (years.length > 0) phase[key] = years;
  }
  return filled(phase);
}

function copyRows(raw: unknown, fields: (row: Record<string, unknown>) => Record<string, unknown> | undefined) {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => {
    const row = record(item);
    const copy = row ? fields(row) : undefined;
    return copy && Object.keys(copy).length > 0 ? [copy] : [];
  });
}

/** 회귀 한 건과 그 예측에서 계약 키만 고른다. 두 서명 문자열을 비교하거나 맞추지 않는다. */
export function buildStructuredPrediction(
  regression: RegressionLevelResult,
  prediction: RegressionPredictResponse,
  assetType?: string,
): Record<string, unknown> | undefined {
  const fit = record(regression) ?? {};
  const predicted = record(prediction) ?? {};
  const analysis = record(fit.analysis);
  const modelSignature = text(analysis?.model_signature);
  const verified = text(predicted.verified_model_signature);
  if (!modelSignature || !verified) return undefined;

  const scale = knownScale(analysis?.response_scale);
  const model: Record<string, unknown> = { signature: modelSignature };
  put(model, "response_scale", scale);
  put(model, "dependent", dependentLabel(analysis));
  if (Array.isArray(analysis?.transforms)) {
    const transforms = analysis.transforms.filter((item): item is string => text(item) !== undefined);
    if (transforms.length > 0) model.transforms = transforms;
  }

  const estimate: Record<string, unknown> = { verified_model_signature: verified };
  for (const key of ["y_hat", "pi_lower", "pi_upper", "ci_lower", "ci_upper", "interval_level", "extrapolation_level"]) {
    put(estimate, key, finite(predicted[key]));
  }
  put(estimate, "response_scale", text(predicted.response_scale));
  put(estimate, "y_hat_suppressed", flag(predicted.y_hat_suppressed));
  put(estimate, "nonpositive_estimate", flag(predicted.nonpositive_estimate));
  put(estimate, "negative_lower_bound", flag(predicted.negative_lower_bound));

  const coefficients = copyRows(fit.coefficients, (row) => {
    const name = text(row.name);
    const value = finite(row.estimate);
    if (!name || value === undefined) return undefined;
    const copy: Record<string, unknown> = { name, estimate: value, label: coefficientLabel(name, assetType, scale) };
    put(copy, "std_err", finite(row.std_err));
    put(copy, "t_value", finite(row.t_value));
    put(copy, "p_value", finite(row.p_value));
    put(copy, "identifiable", flag(row.identifiable));
    return copy;
  });

  const fitGroup: Record<string, unknown> = {};
  put(fitGroup, "r_squared", finite(fit.r_squared));
  put(fitGroup, "adj_r_squared", finite(fit.adj_r_squared));
  put(fitGroup, "f_p_value", finite(fit.f_p_value));

  const training = metricByRole(analysis, "training");
  const search = metricByRole(analysis, "selection_validation");
  const confirm = metricByRole(analysis, "independent_confirmation");
  const validation: Record<string, unknown> = {};
  put(validation, "train_mape", finite(training?.value) ?? (training ? undefined : finite(fit.mape)));
  put(validation, "search_cv_mape", finite(search?.value) ?? (search ? undefined : finite(fit.cv_mape)));
  put(validation, "confirm_cv_mape", finite(confirm?.value) ?? (confirm ? undefined : finite(fit.confirm_cv_mape)));
  const searchPhase = validationPhase(search);
  const confirmPhase = validationPhase(confirm);
  if (searchPhase) validation.search = searchPhase;
  if (confirmPhase) validation.confirm = confirmPhase;

  const sample: Record<string, unknown> = {};
  put(sample, "n", finite(fit.n) ?? finite(predicted.n));
  if (Array.isArray(analysis?.variables)) {
    sample.n_vars = analysis.variables.filter((item) => record(item)?.state === "included").length;
  }
  put(sample, "region", text(fit.scope_label) ?? text(predicted.scope_label));
  if (Array.isArray(analysis?.fit_years)) {
    const years = analysis.fit_years.filter((item): item is number => finite(item) !== undefined).sort((a, b) => a - b);
    if (years.length === 1) sample.period = String(years[0]);
    if (years.length > 1) sample.period = `${years[0]}-${years[years.length - 1]}`;
  }
  put(sample, "price_base_year", finite(predicted.price_base_year));

  const applicability = copyRows(predicted.input_ranges, (row) => {
    const copy: Record<string, unknown> = {};
    put(copy, "name", text(row.name));
    put(copy, "label", text(row.label));
    put(copy, "value", finite(row.value));
    put(copy, "min", finite(row.min));
    put(copy, "max", finite(row.max));
    put(copy, "level", finite(row.level));
    put(copy, "inside", flag(row.inside));
    return copy;
  });

  const designSource = record(predicted.input_design_map);
  const design: Record<string, unknown> = {};
  if (designSource) {
    put(design, "intercept", text(designSource.intercept));
    const columns = copyRows(designSource.continuous_columns, (row) => {
      const copy: Record<string, unknown> = {};
      put(copy, "input_name", text(row.input_name));
      put(copy, "column", text(row.column));
      put(copy, "log_transformed", flag(row.log_transformed));
      return copy;
    });
    const categories = copyRows(designSource.categories, (row) => {
      const copy: Record<string, unknown> = {};
      put(copy, "kind", text(row.kind));
      put(copy, "entered", flag(row.entered));
      put(copy, "selected_value", text(row.selected_value));
      put(copy, "reference", text(row.reference));
      put(copy, "column", text(row.column));
      put(copy, "coefficient_row", flag(row.coefficient_row));
      return copy;
    });
    if (columns.length > 0) design.continuous_columns = columns;
    if (categories.length > 0) design.categories = categories;
  }

  const residuals = record(fit.residuals);
  const diagnostics: Record<string, unknown> = {};
  put(diagnostics, "bias_pct", finite(residuals?.bias_pct));
  if (Array.isArray(fit.vif)) {
    diagnostics.vif_ge_10 = fit.vif.filter((item) => {
      const vif = finite(record(item)?.vif);
      return vif !== undefined && vif >= 10;
    }).length;
  }
  put(diagnostics, "identification_warning", text(fit.identification_warning));

  const units = record(predicted.unit_estimates);
  const unitEstimates: Record<string, unknown> = {};
  if (units) {
    const areas = copyRows(units.areas, (row) => {
      const copy: Record<string, unknown> = {};
      put(copy, "basis", text(row.basis));
      put(copy, "status", text(row.status));
      put(copy, "area_m2", finite(row.area_m2));
      return copy;
    });
    const values = copyRows(units.values, (row) => {
      const copy: Record<string, unknown> = {};
      put(copy, "basis", text(row.basis));
      put(copy, "per", text(row.per));
      put(copy, "stat", text(row.stat));
      put(copy, "value", finite(row.value));
      put(copy, "unit", text(row.unit));
      put(copy, "area_m2", finite(row.area_m2));
      return copy;
    });
    if (areas.length > 0) unitEstimates.areas = areas;
    if (values.length > 0) unitEstimates.values = values;
  }

  const structured: Record<string, unknown> = { model, estimate };
  if (coefficients.length > 0) structured.coefficients = coefficients;
  const fitReady = filled(fitGroup);
  const validationReady = filled(validation);
  const sampleReady = filled(sample);
  const designReady = filled(design);
  const diagnosticsReady = filled(diagnostics);
  const unitsReady = filled(unitEstimates);
  if (fitReady) structured.fit = fitReady;
  if (validationReady) structured.validation = validationReady;
  if (sampleReady) structured.sample = sampleReady;
  if (applicability.length > 0) structured.applicability = applicability;
  if (designReady) structured.design = designReady;
  if (diagnosticsReady) structured.diagnostics = diagnosticsReady;
  if (unitsReady) structured.unit_estimates = unitsReady;
  return structured;
}

export function publishedBuiltPredictionContext(
  regression: RegressionLevelResult | null | undefined,
  prediction: (RegressionPredictResponse & { inputSignature?: string }) | null | undefined,
  requestSignature: string,
  opts: {
    regionLabel: string;
    assetType: string;
    regressionN?: number;
    adjR2?: number | null;
    purpose?: AiPurpose;
  },
): AiContextPayload | null {
  if (!regression || !prediction || prediction.inputSignature !== requestSignature) return null;
  return buildBuiltPredictionContext(prediction, { ...opts, regression });
}

function assessmentRows(raw: unknown) {
  return copyRows(raw, (row) => {
    const copy: Record<string, unknown> = {};
    put(copy, "label", text(row.label));
    put(copy, "name", text(row.name));
    put(copy, "value", finite(row.value));
    put(copy, "min", finite(row.min));
    put(copy, "max", finite(row.max));
    put(copy, "level", finite(row.level));
    return copy;
  });
}

function warningLines(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is string => text(item) !== undefined);
}

function nestedPrediction(raw: unknown): Record<string, unknown> | undefined {
  const source = record(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  for (const key of ["y_hat", "pi_lower", "pi_upper", "ci_lower", "ci_upper", "interval_level", "extrapolation_level", "duan_factor", "n", "regression_n", "adj_r_squared"]) {
    put(copy, key, finite(source[key]));
  }
  put(copy, "response_scale", text(source.response_scale));
  put(copy, "admin_level", text(source.admin_level));
  for (const key of ["y_hat_suppressed", "nonpositive_estimate", "negative_lower_bound"]) {
    put(copy, key, flag(source[key]));
  }
  const warnings = warningLines(source.warnings);
  if (warnings.length > 0) copy.warnings = warnings;
  return filled(copy);
}

/** 평면 경로는 서버가 읽는 키만 담는다. 예측 응답을 통째로 펼치지 않는다. */
function flatPredictionFacts(
  predict: RegressionPredictResponse,
  opts: { regressionN?: number; adjR2?: number | null },
): Record<string, unknown> {
  const source = record(predict) ?? {};
  const facts: Record<string, unknown> = {
    y_hat: screenManwon(predict.y_hat),
    pi_lower: screenManwon(predict.pi_lower),
    pi_upper: screenManwon(predict.pi_upper),
    ci_lower: screenManwon(predict.ci_lower),
    ci_upper: screenManwon(predict.ci_upper),
    interval_level: predict.interval_level,
    regression_n: opts.regressionN,
    adj_r_squared: opts.adjR2 ?? undefined,
  };
  for (const key of ["extrapolation_level", "duan_factor", "price_base_year", "n"]) {
    put(facts, key, finite(source[key]));
  }
  put(facts, "response_scale", text(source.response_scale));
  put(facts, "admin_level", text(source.admin_level));
  for (const key of ["y_hat_suppressed", "nonpositive_estimate", "negative_lower_bound"]) {
    put(facts, key, flag(source[key]));
  }
  const warnings = warningLines(source.warnings);
  if (warnings.length > 0) facts.warnings = warnings;
  const assessments = assessmentRows(source.continuous_assessments);
  if (assessments.length > 0) facts.continuous_assessments = assessments;
  const nested = nestedPrediction(source.prediction);
  if (nested) facts.prediction = nested;
  return facts;
}

export function buildBuiltPredictionContext(
  predict: RegressionPredictResponse,
  opts: {
    regionLabel: string;
    assetType: string;
    regressionN?: number;
    adjR2?: number | null;
    purpose?: AiPurpose;
    regression?: RegressionLevelResult;
  },
): AiContextPayload {
  const structured = opts.regression ? buildStructuredPrediction(opts.regression, predict, opts.assetType) : undefined;
  return {
    app: "built",
    panel: "PredictionCard",
    purpose: opts.purpose ?? "prediction",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...flatPredictionFacts(predict, opts),
      ...(structured ? { structured } : {}),
    },
  };
}
