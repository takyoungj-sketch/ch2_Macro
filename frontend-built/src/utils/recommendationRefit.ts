import type {
  RecommendationPoolCandidate, RegressionRunRequest, RegressionVariableSpec, ResponseScale,
} from "../types";

export type PredictTarget = {
  vars: RegressionVariableSpec;
  scale: ResponseScale;
  label: string;
  fitN?: number;
  pool?: RecommendationPoolCandidate;
  sampleLockBlocks?: string[];
};

export function recommendationRefitBody(regBody: RegressionRunRequest, target: PredictTarget): RegressionRunRequest {
  const pool = target.pool;
  const sampleLockBlocks = pool?.sample_lock_blocks?.length ? pool.sample_lock_blocks
    : pool?.blocks?.length ? pool.blocks : target.sampleLockBlocks;
  return {
    ...regBody,
    variables: target.vars,
    response_scale: target.scale,
    categorical_missing: "keep_unknown",
    ...(sampleLockBlocks?.length ? { sample_lock_blocks: sampleLockBlocks } : {}),
    ...(pool?.region_codes.length ? { region_codes: pool.region_codes, pool_refit: pool.pool_refit ?? undefined } : {}),
  };
}
