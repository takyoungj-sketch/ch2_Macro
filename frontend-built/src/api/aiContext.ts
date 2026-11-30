import type { AiContextPayload, AiPurpose } from "@ch2/ai-assistant/aiClient";

function screenManwon(value: number | null | undefined): number | undefined {
  if (value == null || !Number.isFinite(value)) return undefined;
  return Math.round(value);
}
import type {
  RegressionCompareResponse,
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
    facts: regData as unknown as Record<string, unknown>,
  };
}

export function buildBuiltPredictionContext(
  predict: RegressionPredictResponse,
  opts: {
    regionLabel: string;
    assetType: string;
    regressionN?: number;
    adjR2?: number | null;
    purpose?: AiPurpose;
  },
): AiContextPayload {
  return {
    app: "built",
    panel: "PredictionCard",
    purpose: opts.purpose ?? "prediction",
    scope: {
      region_label: opts.regionLabel,
      asset_type: opts.assetType,
    },
    facts: {
      ...predict,
      y_hat: screenManwon(predict.y_hat),
      pi_lower: screenManwon(predict.pi_lower),
      pi_upper: screenManwon(predict.pi_upper),
      ci_lower: screenManwon(predict.ci_lower),
      ci_upper: screenManwon(predict.ci_upper),
      interval_level: predict.interval_level,
      regression_n: opts.regressionN,
      adj_r_squared: opts.adjR2 ?? undefined,
    },
  };
}
