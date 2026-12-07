import type { AiContextPayload } from "../ai-assistant/aiClient";
import type {
  PredictOptions, RegressionLevelResult, RegressionPredictResponse, RegressionRunResponse,
} from "../../frontend-built/src/types";

type SignedPrediction = RegressionPredictResponse & { inputSignature?: string };

export function buildAi2PredictionEvidence(
  fit: RegressionLevelResult | null | undefined,
  prediction: SignedPrediction | undefined,
  requestSignature: string,
  hidden: boolean,
  warnings: string[],
) {
  const modelSignature = fit?.analysis?.model_signature;
  if (!fit || !modelSignature || !prediction || prediction.inputSignature !== requestSignature ||
      prediction.verified_model_signature !== modelSignature) return null;

  return {
    model_signature: modelSignature,
    verified_model_signature: prediction.verified_model_signature,
    scope_label: fit.scope_label ?? prediction.scope_label,
    admin_level: fit.admin_level,
    n: fit.n,
    response_scale: prediction.response_scale,
    interval_percent: prediction.interval_level == null ? undefined : Math.round(prediction.interval_level * 100),
    extrapolation_level: prediction.extrapolation_level,
    nonpositive_estimate: prediction.nonpositive_estimate,
    negative_lower_bound: prediction.negative_lower_bound,
    hidden,
    inputs: [
      ...(prediction.input_ranges ?? []).map(({ name, label, value }) => ({ name, label, value })),
      ...(prediction.input_design_map?.categories ?? []).filter((category) => category.entered)
        .map(({ kind, selected_value }) => ({ name: kind, value: selected_value })),
    ],
    warnings,
    ...(!hidden ? {
      y_hat: Math.round(prediction.y_hat),
      ci_lower: Math.round(prediction.ci_lower),
      ci_upper: Math.round(prediction.ci_upper),
      pi_lower: Math.round(prediction.pi_lower),
      pi_upper: Math.round(prediction.pi_upper),
      unit_estimates: prediction.unit_estimates,
    } : {}),
  };
}

export type Ai2PredictionEvidence = NonNullable<ReturnType<typeof buildAi2PredictionEvidence>>;

export function regressionCategories(options: PredictOptions) {
  return {
    reference_categories: {
      "도로조건": options.road_width_reference, "용도지역": options.zone_reference,
      "건축물용도": options.building_use_reference, "구조": options.structure_reference,
      "유형": options.asset_type_reference, "지역": options.region_reference,
    },
    category_labels: {
      "도로조건": options.road_width_labels, "용도지역": options.zone_types,
      "건축물용도": options.building_uses, "구조": options.structure_groups,
      "유형": options.asset_types, "지역": options.region_leaves,
    },
  };
}

export function collectAi2BuiltEvidence(
  context: AiContextPayload,
  regression: RegressionRunResponse,
  basicPrediction: Ai2PredictionEvidence | null,
  upperPrediction: Ai2PredictionEvidence | null,
  upperOpened: boolean,
  regressionStale: boolean,
): AiContextPayload {
  const { primary, comparisons } = regression;
  const residuals = primary.residuals;
  const options = primary.predict_options;
  const facts: Record<string, unknown> = { ...context.facts, screen_regression_stale: regressionStale };
  delete facts.comparisons;
  const predictions: Record<string, Ai2PredictionEvidence> = {};
  if (basicPrediction && basicPrediction.model_signature === primary.analysis?.model_signature) {
    predictions.basic = basicPrediction;
  }
  if (upperOpened && upperPrediction &&
      upperPrediction.model_signature === comparisons[0]?.analysis?.model_signature) {
    predictions.upper = upperPrediction;
  }

  return { ...context, facts: {
    ...facts,
    ...(residuals ? { screen_residuals: {
      n: residuals.n,
      residual_definition: residuals.residual_definition,
      bias_pct: residuals.bias_pct,
      mean_bias_pct: residuals.mean_bias_pct,
      bias_note: residuals.bias_note,
      het_p_value: residuals.het_p_value,
      het_note: residuals.het_note,
      warning: residuals.warning,
      nonpositive_pred_n: residuals.nonpositive_pred_n,
      nonpositive_pred_note: residuals.nonpositive_pred_note,
      scale_bins: residuals.scale_bins,
      groups: residuals.groups.map((group) => group.key === "region" ? {
        ...group,
        label: "지역별 오차(비식별)",
        groups: group.groups.map((row, index) => ({ ...row, label: `집단 ${index + 1}` })),
      } : group),
      influential: residuals.influential.map(
        ({ contract_year, price, predicted, error_pct, gross_area, land_area, cooks_d, leverage }, index) => ({
          rank: index + 1, contract_year, price, predicted, error_pct, gross_area, land_area, cooks_d, leverage,
        }),
      ),
      refit_shifts: residuals.refit_shifts,
      refit_note: residuals.refit_note,
    } } : {}),
    ...(upperOpened && comparisons.length > 0 ? { screen_upper_refits: comparisons.map((fit) => ({
      scope_label: fit.scope_label,
      admin_level: fit.admin_level,
      n: fit.n,
      r_squared: fit.r_squared,
      adj_r_squared: fit.adj_r_squared,
      mape: fit.mape,
      cv_mape: fit.cv_mape,
      warning: fit.warning,
      identification_warning: fit.identification_warning,
      coefficients: fit.coefficients.map(({ name, estimate, p_value }) => ({ name, estimate, p_value })),
      entered_variables: fit.analysis?.variables?.filter(({ state }) => state === "included").map(({ name }) => name),
      ...(fit.predict_options ? regressionCategories(fit.predict_options) : {}),
    })) } : {}),
    ...(Object.keys(predictions).length > 0 ? { screen_predictions: predictions } : {}),
    ...(options ? { regression_category_labels: regressionCategories(options).category_labels } : {}),
  } };
}
