import type { AiContextPayload, AiPurpose } from "@ch2/ai-assistant/aiClient";
import { buildingDisplayName } from "../utils/buildingName";
import type {
  AssetType,
  BuildingStatsRow,
  CollectiveRegressionResponse,
  CommercialFloorIndexResponse,
  CommercialHistogramResponse,
  CommercialRegressionResponse,
  CohortRegressionResponse,
  FloorIndexResponse,
  HistogramResponse,
  AreaRollingResponse,
  CohortFloorIndexResponse,
  CohortHistogramResponse,
  RollingStatPoint,
  RollingStatsResponse,
  YearlyStatPoint,
  YearlyStatsResponse,
} from "../types";
import { assetTypeLabel, commercialAssetTypeLabel } from "../types";
import type {
  RegionalRegressionPredictResponse,
  RegionalRegressionRunResponse,
} from "./regionalRegressionClient";

function rollingPointsToRows(points: RollingStatPoint[]) {
  return points.map((p) => ({
    chart_label: p.label,
    bucket_index: p.bucket_index,
    count: p.count,
    mean: p.mean,
    median: p.median,
    p25: p.p25,
    p75: p.p75,
    mean_unit_price_per_sqm: p.mean,
  }));
}

function yearlyPointsToRows(points: YearlyStatPoint[]) {
  return points.map((p) => ({
    year: p.year,
    count: p.count,
    mean: p.mean,
    mean_unit_price_per_sqm: p.mean,
  }));
}

export function buildCollectiveListContext(opts: {
  regionLabel: string;
  assetType: string;
  windowYears: number;
  total: number;
  first?: BuildingStatsRow | null;
  items?: BuildingStatsRow[] | null;
  sort?: string;
}): AiContextPayload {
  const first = opts.first;
  return {
    app: "collective",
    panel: "BuildingList",
    purpose: "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
      filters: { window_years: opts.windowYears },
    },
    facts: {
      screen: "building_list",
      list_n: opts.total,
      window_years: opts.windowYears,
      region_label: opts.regionLabel,
      list_sort: opts.sort ?? "count",
      visible_rows: (opts.items ?? []).slice(0, 40).map((row) => ({
        name: buildingDisplayName(row),
        asset_label: assetTypeLabel(row.asset_type),
        count: row.count,
        median: row.median,
        mean: row.mean,
        building_year: row.building_year,
        households: row.households,
      })),
      first_row: first
        ? {
            name: buildingDisplayName(first),
            asset_label: assetTypeLabel(first.asset_type),
            count: first.count,
            median: first.median,
            mean: first.mean,
            ci_lower: first.ci_lower,
            ci_upper: first.ci_upper,
            is_reliable: first.is_reliable,
            building_year: first.building_year,
            households: first.households,
            extra: first.builder_label ? `시공사 ${first.builder_label}` : undefined,
          }
        : null,
    },
  };
}

export function buildCommercialListContext(opts: {
  regionLabel: string;
  assetType: string;
  windowYears: number;
  total: number;
  first?: {
    display_label?: string | null;
    road_name?: string | null;
    asset_type?: string | null;
    count?: number | null;
    median?: number | null;
    mean?: number | null;
    ci_lower?: number | null;
    ci_upper?: number | null;
    is_reliable?: boolean;
  } | null;
  items?: Array<{
    display_label?: string | null;
    road_name?: string | null;
    asset_type?: string | null;
    count?: number | null;
    median?: number | null;
    mean?: number | null;
  }> | null;
  sort?: string;
}): AiContextPayload {
  const first = opts.first;
  return {
    app: "collective",
    panel: "CommercialList",
    purpose: "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
      filters: { window_years: opts.windowYears },
    },
    facts: {
      screen: "commercial_list",
      list_n: opts.total,
      window_years: opts.windowYears,
      region_label: opts.regionLabel,
      list_sort: opts.sort ?? "count",
      visible_rows: (opts.items ?? []).slice(0, 40).map((row) => ({
        name: row.road_name || row.display_label,
        asset_label: row.asset_type ? commercialAssetTypeLabel(row.asset_type) : undefined,
        count: row.count,
        median: row.median,
        mean: row.mean,
      })),
      first_row: first
        ? {
            name: first.road_name || first.display_label,
            asset_label: first.asset_type
              ? commercialAssetTypeLabel(first.asset_type)
              : undefined,
            count: first.count,
            median: first.median,
            mean: first.mean,
            ci_lower: first.ci_lower,
            ci_upper: first.ci_upper,
            is_reliable: first.is_reliable !== false,
            extra: first.is_reliable === false ? "n<15 (표본 얇음)" : undefined,
          }
        : null,
    },
  };
}

function settingRecord(value: unknown): Record<string, unknown> | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  return value as Record<string, unknown>;
}

function settingFinite(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function settingText(value: unknown): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

function settingFlag(value: unknown): boolean | undefined {
  return typeof value === "boolean" ? value : undefined;
}

function settingPut(target: Record<string, unknown>, key: string, value: unknown) {
  if (value !== undefined) target[key] = value;
}

function settingRows(raw: unknown, fields: (row: Record<string, unknown>) => Record<string, unknown> | undefined) {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => {
    const row = settingRecord(item);
    const copy = row ? fields(row) : undefined;
    return copy && Object.keys(copy).length > 0 ? [copy] : [];
  });
}

function settingFilled(value: Record<string, unknown>): Record<string, unknown> | undefined {
  return Object.keys(value).length > 0 ? value : undefined;
}

function collectiveDiagnostics(raw: unknown) {
  const source = settingRecord(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  settingPut(copy, "status", settingText(source.status));
  settingPut(copy, "method", settingText(source.method));
  settingPut(copy, "observation_unit", settingText(source.observation_unit));
  for (const key of ["requested_folds", "attempted_folds", "completed_folds", "eligible_n", "evaluated_n", "excluded_n"]) {
    settingPut(copy, key, settingFinite(source[key]));
  }
  settingPut(copy, "reason_code", settingText(source.reason_code));
  settingPut(copy, "reason", settingText(source.reason));
  const failures = settingRows(source.failures, (row) => {
    const item: Record<string, unknown> = {};
    settingPut(item, "fold", settingFinite(row.fold));
    settingPut(item, "code", settingText(row.code));
    settingPut(item, "reason", settingText(row.reason));
    return settingFilled(item);
  });
  if (failures.length > 0) copy.failures = failures;
  return settingFilled(copy);
}

function collectiveValidation(raw: unknown) {
  const source = settingRecord(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  settingPut(copy, "status", settingText(source.status));
  settingPut(copy, "requested_folds", settingFinite(source.requested_folds));
  settingPut(copy, "completed_folds", settingFinite(source.completed_folds));
  const failures = settingRows(source.failures, (row) => {
    const item: Record<string, unknown> = {};
    settingPut(item, "reason", settingText(row.reason));
    return settingFilled(item);
  });
  if (failures.length > 0) copy.failures = failures;
  return settingFilled(copy);
}

function collectiveAnalysis(raw: unknown) {
  const source = settingRecord(raw);
  if (!source) return undefined;
  const copy: Record<string, unknown> = {};
  const conditions = settingRecord(source.conditions);
  if (conditions) {
    const kept: Record<string, unknown> = {};
    settingPut(kept, "exclude_outliers_iqr", settingFlag(conditions.exclude_outliers_iqr));
    settingPut(kept, "outlier_iqr_multiplier", settingFinite(conditions.outlier_iqr_multiplier));
    if (Object.keys(kept).length > 0) copy.conditions = kept;
  }
  const metrics = settingRows(source.metrics, (row) => {
    const item: Record<string, unknown> = {};
    settingPut(item, "role", settingText(row.role));
    const validation = collectiveValidation(row.validation);
    if (validation) item.validation = validation;
    return settingFilled(item);
  });
  if (metrics.length > 0) copy.metrics = metrics;
  const steps = settingRows(source.sample_steps, (row) => {
    const item: Record<string, unknown> = {};
    settingPut(item, "label", settingText(row.label));
    settingPut(item, "n", settingFinite(row.n));
    return settingFilled(item);
  });
  if (steps.length > 0) copy.sample_steps = steps;
  return settingFilled(copy);
}

/** 집합 회귀 문맥은 서버가 읽는 키만 담는다. 응답을 통째로 펼치지 않는다. */
function collectiveRegressionFacts(raw: unknown): Record<string, unknown> {
  const source = settingRecord(raw) ?? {};
  const facts: Record<string, unknown> = {};
  settingPut(facts, "conditions_changed", settingFlag(source.conditions_changed));
  settingPut(facts, "model_type", settingText(source.model_type));
  for (const key of ["n", "r_squared", "adj_r_squared", "price_adj_r_squared", "mape", "cv_mape", "f_p_value", "n_excluded_missing"]) {
    settingPut(facts, key, settingFinite(source[key]));
  }
  settingPut(facts, "missing_treatment_label", settingText(source.missing_treatment_label));
  settingPut(facts, "equation", settingText(source.equation));
  settingPut(facts, "time_reference", settingText(source.time_reference));
  settingPut(facts, "display_name", settingText(source.display_name));
  const warnings = Array.isArray(source.warnings)
    ? source.warnings.filter((item): item is string => settingText(item) !== undefined)
    : [];
  if (warnings.length > 0) facts.warnings = warnings;
  const coefficients = settingRows(source.coefficients, (row) => {
    const item: Record<string, unknown> = {};
    settingPut(item, "name", settingText(row.name));
    settingPut(item, "label", settingText(row.label));
    settingPut(item, "coef", settingFinite(row.coef));
    settingPut(item, "estimate", settingFinite(row.estimate));
    settingPut(item, "p", settingFinite(row.p));
    settingPut(item, "p_value", settingFinite(row.p_value));
    settingPut(item, "effect_plain", settingText(row.effect_plain));
    settingPut(item, "significant", settingFlag(row.significant));
    return settingFilled(item);
  });
  if (coefficients.length > 0) facts.coefficients = coefficients;
  const excluded = settingRows(source.excluded_variables, (row) => {
    const item: Record<string, unknown> = {};
    settingPut(item, "label", settingText(row.label));
    settingPut(item, "message", settingText(row.message));
    return settingFilled(item);
  });
  if (excluded.length > 0) facts.excluded_variables = excluded;
  const analysis = collectiveAnalysis(source.analysis);
  if (analysis) facts.analysis = analysis;
  const options = settingRecord(source.predict_options);
  const area = options ? settingRecord(options.exclusive_area) : undefined;
  if (area) {
    const range: Record<string, unknown> = {};
    settingPut(range, "min", settingFinite(area.min));
    settingPut(range, "max", settingFinite(area.max));
    if (Object.keys(range).length > 0) facts.predict_options = { exclusive_area: range };
  }
  const comparison = settingRecord(source.model_comparison);
  if (comparison) {
    const kept: Record<string, unknown> = {};
    settingPut(kept, "recommended", settingText(comparison.recommended));
    settingPut(kept, "metric_basis", settingText(comparison.metric_basis));
    for (const side of ["log", "linear"] as const) {
      const row = settingRecord(comparison[side]);
      if (!row) continue;
      const item: Record<string, unknown> = {};
      settingPut(item, "model_type", settingText(row.model_type));
      settingPut(item, "cv_method", settingText(row.cv_method));
      for (const metric of ["adj_r_squared", "mape", "rmse", "cv_mape", "cv_folds"]) {
        settingPut(item, metric, settingFinite(row[metric]));
      }
      const diagnostics = collectiveDiagnostics(row.cv_diagnostics);
      if (diagnostics) item.cv_diagnostics = diagnostics;
      if (Object.keys(item).length > 0) kept[side] = item;
    }
    if (Object.keys(kept).length > 0) facts.model_comparison = kept;
  }
  const candidates = settingRows(source.model_candidates, (row) => {
    const item: Record<string, unknown> = {};
    settingPut(item, "rank", settingFinite(row.rank));
    settingPut(item, "purpose", settingText(row.purpose));
    if (Array.isArray(row.blocks)) item.blocks = row.blocks.filter((entry) => typeof entry === "string");
    settingPut(item, "model_type", settingText(row.model_type));
    for (const key of ["n", "adj_r_squared", "mape", "cv_mape", "hold_mape"]) {
      settingPut(item, key, settingFinite(row[key]));
    }
    return settingFilled(item);
  });
  if (candidates.length > 0) facts.model_candidates = candidates;
  return facts;
}

export function buildCollectiveRegressionContext(
  regData: CollectiveRegressionResponse | CohortRegressionResponse,
  opts: {
    regionLabel: string;
    assetType: AssetType;
    cohort?: boolean;
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "BuildingRegressionPanel",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: collectiveRegressionFacts(regData),
  };
}

export function buildRegionalRegressionContext(
  data: RegionalRegressionRunResponse,
  opts: {
    regionLabel: string;
    assetType: string;
    tab: "local" | "twin";
    prediction?: RegionalRegressionPredictResponse | null;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "RegionalRegressionModal",
    purpose: "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      screen: "regional_regression",
      ran: true,
      tab: opts.tab,
      n: data.n,
      model_type: data.model_type,
      weight_mode: data.weight_mode,
      n_effective: data.n_effective,
      r_squared: data.r_squared,
      model_adj_r_squared: data.model_adj_r_squared,
      price_adj_r_squared: data.adj_r_squared,
      r_squared_scale: data.model_type === "log" ? "log_unit_price" : "unit_price",
      analysis: data.analysis,
      mape: data.mape,
      hold_mape: data.hold_mape,
      equation: data.equation,
      scope_label: data.scope_label,
      as_of_month: data.as_of_month,
      warnings: data.warnings,
      coefficients: data.coefficients,
      sample: data.sample,
      blocks: data.blocks,
      model_candidates: data.model_candidates ?? [],
      reference_categories: data.reference_categories,
      fitted: data.fitted.slice(0, 40).map((row) => ({
        display_name: row.display_name,
        asset_type: row.asset_type,
        y: row.y,
        y_hat: row.y_hat,
        ape: row.ape,
        households: row.households,
        max_floor: row.max_floor,
        building_age: row.building_age,
        parking_per_household: row.parking_per_household,
        structure_group: row.structure_group,
        builder_group: row.builder_group,
      })),
      prediction: opts.prediction
        ? {
            y_hat: opts.prediction.y_hat,
            unit: opts.prediction.unit,
            ci_lower: opts.prediction.ci_lower,
            ci_upper: opts.prediction.ci_upper,
            pi_lower: opts.prediction.pi_lower,
            pi_upper: opts.prediction.pi_upper,
            model_type: opts.prediction.model_type,
            warnings: opts.prediction.warnings,
          }
        : null,
    },
  };
}

export function buildCollectiveFloorIndexContext(
  data: (FloorIndexResponse | CohortFloorIndexResponse | CommercialFloorIndexResponse) & { n_total: number },
  opts: {
    regionLabel: string;
    assetType: string;
    cohort?: boolean;
    purpose?: AiPurpose;
    panel?: string;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: opts.panel ?? "FloorIndexPanel",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...data,
      n: data.n_regression ?? data.n_total,
      cohort: opts.cohort ?? false,
    },
  };
}

export function buildCollectiveRollingTrendContext(
  data: RollingStatsResponse,
  opts: {
    regionLabel: string;
    assetType: AssetType;
    cohort?: boolean;
    purpose?: AiPurpose;
    metric?: "mean" | "median";
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "TrendCard",
    purpose: opts.purpose ?? "market_analysis",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      rows: rollingPointsToRows(data.points),
      window_years: data.window_years,
      trend_kind: "rolling",
      trend_metric: opts.metric ?? "mean",
      cohort: opts.cohort ?? false,
    },
  };
}

/** 열린 단지 상세의 현재 탭. 효용지수·회귀는 각 패널이 따로 등록한다. */
export function buildOpenBuildingDetailContext(opts: {
  panel: string;
  regionLabel: string;
  assetType: AssetType;
  metric?: "mean" | "median";
  rolling?: RollingStatsResponse | null;
  areaRolling?: AreaRollingResponse | null;
  rollScope?: "all" | "area";
  cohortRolling?: RollingStatsResponse[] | null;
  labels?: Record<string, string | null | undefined>;
  yearly?: YearlyStatsResponse | YearlyStatPoint[] | null;
  cohortYearly?: YearlyStatsResponse[] | null;
  histogram?: HistogramResponse | CohortHistogramResponse | null;
  transactionTotal?: number | null;
  transactionLoaded?: number | null;
}): AiContextPayload | null {
  const shared = { regionLabel: opts.regionLabel, assetType: opts.assetType };
  if (opts.panel === "trend" && (opts.cohortRolling?.length ?? 0) > 1) {
    return buildCollectiveCohortRollingTrendContext(opts.cohortRolling ?? [], { ...shared, labels: opts.labels });
  }
  if (opts.panel === "trend" && opts.rollScope === "area" && (opts.areaRolling?.series.length ?? 0) > 0) {
    const area = opts.areaRolling;
    if (!area) return null;
    return {
      app: "collective",
      panel: "TrendCard",
      purpose: "market_analysis",
      scope: { region_label: opts.regionLabel, asset_type: opts.assetType },
      facts: {
        series: area.series.slice(0, 6).map((series) => ({
          label: series.area_label,
          points: series.points.map((point) => ({
            year: point.label,
            count: point.count,
            mean: point.mean,
            median: point.median,
          })),
        })),
        window_years: area.window_years,
        trend_kind: "rolling",
        trend_metric: opts.metric ?? "mean",
        cohort: false,
      },
    };
  }
  if (opts.panel === "trend" && (opts.rolling?.points.length ?? 0) > 0 && opts.rolling) {
    return buildCollectiveRollingTrendContext(opts.rolling, { ...shared, metric: opts.metric });
  }
  if (opts.panel === "long_term" && (opts.cohortYearly?.length ?? 0) > 1) {
    return {
      app: "collective",
      panel: "LongTermTrendPanel",
      purpose: "market_analysis",
      scope: { region_label: opts.regionLabel, asset_type: opts.assetType },
      facts: {
        series: (opts.cohortYearly ?? []).map((item) => ({
          label: opts.labels?.[item.building_key] || buildingDisplayName(item),
          points: item.points.map((point) => ({
            year: point.year,
            count: point.count,
            mean: point.mean,
            median: point.median ?? point.mean,
          })),
        })),
        trend_kind: "long_term",
        trend_metric: opts.metric ?? "mean",
        cohort: true,
      },
    };
  }
  if (opts.panel === "long_term" && opts.yearly) {
    const points = Array.isArray(opts.yearly) ? opts.yearly : opts.yearly.points;
    if (points.length === 0) return null;
    const context = buildCollectiveYearlyTrendContext(opts.yearly, shared);
    context.facts = { ...context.facts, trend_metric: opts.metric ?? "mean" };
    return context;
  }
  if (opts.panel === "histogram" && opts.histogram) {
    return buildCollectiveHistogramContext(opts.histogram, {
      ...shared,
      cohort: "building_keys" in opts.histogram,
    });
  }
  if (opts.panel === "transactions" && opts.transactionTotal != null) {
    return {
      app: "collective",
      panel: "TransactionsPanel",
      purpose: "statistics",
      scope: { region_label: opts.regionLabel, asset_type: opts.assetType },
      facts: {
        total: opts.transactionTotal,
        loaded: opts.transactionLoaded ?? 0,
      },
    };
  }
  return null;
}

export function buildCollectiveCohortRollingTrendContext(
  items: RollingStatsResponse[],
  opts: {
    regionLabel: string;
    assetType: AssetType;
    purpose?: AiPurpose;
    /** building_key → 표시 이름(C-2 분할 아파트 조각 「단지명 (YYYY년 준공)」). 없으면 응답의 display_label·display_name */
    labels?: Record<string, string | null | undefined>;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "TrendCard",
    purpose: opts.purpose ?? "market_analysis",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      series: items.map((item) => ({
        label: opts.labels?.[item.building_key] || buildingDisplayName(item),
        points: item.points.map((p) => ({
          year: p.label,
          count: p.count,
          mean: p.mean,
          median: p.mean,
        })),
      })),
      trend_kind: "rolling",
      cohort: true,
    },
  };
}

export function buildCollectiveYearlyTrendContext(
  data: YearlyStatsResponse | YearlyStatPoint[],
  opts: {
    regionLabel: string;
    assetType: AssetType;
    cohort?: boolean;
    purpose?: AiPurpose;
  },
): AiContextPayload {
  const points = Array.isArray(data) ? data : data.points;
  return {
    app: "collective",
    panel: "LongTermTrendPanel",
    purpose: opts.purpose ?? "market_analysis",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      series: [
        {
          points: points.map((p) => ({
            year: p.year,
            count: p.count,
            mean: p.mean,
            median: p.median ?? p.mean,
          })),
        },
      ],
      trend_kind: "long_term",
      cohort: opts.cohort ?? false,
    },
  };
}

export function buildCollectiveHistogramContext(
  data: HistogramResponse | CohortHistogramResponse,
  opts: {
    regionLabel: string;
    assetType: AssetType;
    cohort?: boolean;
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "HistogramPanel",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...data,
      cohort: opts.cohort ?? false,
    },
  };
}

export function buildCommercialRegressionContext(
  regData: CommercialRegressionResponse,
  opts: {
    regionLabel: string;
    assetType: "collective_shop" | "collective_factory";
    purpose?: AiPurpose;
    cohort?: boolean;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "CommercialRegressionPanel",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: collectiveRegressionFacts(regData),
  };
}

export function buildCommercialFloorIndexContext(
  data: CommercialFloorIndexResponse,
  opts: {
    regionLabel: string;
    assetType: "collective_shop" | "collective_factory";
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "CommercialFloorIndexPanel",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...data,
      n: data.n_regression ?? data.n_total,
    },
  };
}

export function buildCommercialYearlyTrendContext(
  points: YearlyStatPoint[],
  opts: {
    regionLabel: string;
    assetType: "collective_shop" | "collective_factory";
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "TrendCard",
    purpose: opts.purpose ?? "market_analysis",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      rows: yearlyPointsToRows(points),
      trend_kind: "yearly",
    },
  };
}

export function buildCommercialHistogramContext(
  data: CommercialHistogramResponse,
  opts: {
    regionLabel: string;
    assetType: "collective_shop" | "collective_factory";
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "collective",
    panel: "HistogramPanel",
    purpose: opts.purpose ?? "statistics",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...data,
    },
  };
}
