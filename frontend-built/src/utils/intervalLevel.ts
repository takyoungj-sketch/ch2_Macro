import type { RegressionPredictRequest } from "../types";

/** 화면 기본. 서버가 필드를 비우면 쓰는 95와 다르다. */
export const DEFAULT_INTERVAL_LEVEL = 0.8;

export const INTERVAL_LEVEL_CHOICES = [0.7, 0.8, 0.95] as const;

export type IntervalLevelChoice = (typeof INTERVAL_LEVEL_CHOICES)[number];

export function withIntervalLevel(
  body: RegressionPredictRequest,
  level: IntervalLevelChoice,
): RegressionPredictRequest {
  return { ...body, interval_level: level };
}

export function linearIntervalWarning(scale: string | null | undefined): string | null {
  if (scale !== "linear") return null;
  return "선형 모형은 금액이 높은 물건에서 범위가 부족해 실제 거래가 범위 밖에 나올 가능성이 높습니다(예측금액 상위 구간 적중률 저하 사례 확인). 로그 모형을 함께 보세요.";
}
