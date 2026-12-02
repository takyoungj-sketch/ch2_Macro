import type { RegressionPredictRequest } from "../types";

/** 화면 기본. 서버가 필드를 비우면 쓰는 95와 다르다. */
export const DEFAULT_INTERVAL_LEVEL = 0.8;

export const INTERVAL_LEVEL_CHOICES = [0.7, 0.8, 0.95] as const;

export type IntervalLevelChoice = (typeof INTERVAL_LEVEL_CHOICES)[number];

export function resolveIntervalLevel(
  responseLevel: number | null | undefined,
  selectedLevel: IntervalLevelChoice,
): number {
  return responseLevel ?? selectedLevel;
}

export function withIntervalLevel(
  body: RegressionPredictRequest,
  level: IntervalLevelChoice,
): RegressionPredictRequest {
  return { ...body, interval_level: level };
}

export const INTERVAL_LEVEL_SCOPE_NOTE =
  "범위 수준을 바꿔도 추정값과 모형 정확도(회귀계수, 결정계수, MAPE·CV-MAPE, 모형 추천 순위)는 바뀌지 않습니다. 범위의 폭만 달라집니다.";

export function linearIntervalWarning(scale: string | null | undefined): string | null {
  if (scale !== "linear") return null;
  return "선형 모형은 금액이 높은 물건에서 예측범위가 실제 가격 변동성을 충분히 반영하지 못할 수 있습니다. 로그 모형도 함께 확인하세요.";
}
