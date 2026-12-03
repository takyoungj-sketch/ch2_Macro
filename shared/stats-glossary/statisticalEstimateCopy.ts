/** 회귀 예측 결과 카드 언어 — D-069. AVM 선언은 결과 카드에서 한 번만. */

export type EstimateRangeSubject = "거래" | "단지" | "필지";

export const ESTIMATE_COPY = {
  valueLabel: "통계적 추정값",
  valueCaption: "선택한 거래자료와 회귀모형에서 추정된 통계적 중심값입니다.",
  meanRangeLabel: "95% 평균 추정범위",
  meanRangeHint: "이 조건에서 평균적인 가격수준을 추정한 범위",
  avmOnce:
    "이 값은 AVM이나 감정평가액이 아닙니다. 선택한 거래자료에서 나타나는 가격관계를 회귀모형으로 추정한 통계적 참고값입니다.",
  howToUse:
    "실제 대상물건의 가액은 모형에 포함되지 않은 개별 특성이나 거래조건 등에 의해 추정값과 달라질 수 있습니다. 개별 물건의 가격을 판단하기보다는, 해당 지역에서 관찰되는 가격수준과 변수 간 관계를 파악하는 데 활용하세요.",
  rangeFootnote:
    "※ 위 범위는 회귀모형의 통계적 불확실성을 나타내며, 실제 대상물건의 가액을 보증하는 범위가 아닙니다.",
} as const;

/** 인자가 없으면 95. 토지·집합은 이 기본값을 그대로 쓴다. */
export function intervalPercent(level: number = 0.95): 70 | 80 | 95 {
  if (Math.abs(level - 0.7) < 1e-9) return 70;
  if (Math.abs(level - 0.8) < 1e-9) return 80;
  return 95;
}

export type IntervalObservationUnit = "거래" | "단지";

export function outsideIntervalPhrase(
  level: number = 0.95,
  unit: IntervalObservationUnit = "거래",
): string {
  const percent = intervalPercent(level);
  const assumption =
    unit === "단지"
      ? `모형의 가정이 맞다면, 비슷한 조건의 단지 중 약 ${percent}%는 중앙단가가 이 범위 안에 들어옵니다`
      : `모형의 가정이 맞다면, 비슷한 거래를 반복해서 예측할 때 약 ${percent}%는 이 범위 안에 들어옵니다`;
  if (percent === 70) return `${assumption}(${unit === "단지" ? "10곳" : "10건"} 중 약 3${unit === "단지" ? "곳" : "건"}은 범위 밖일 수 있습니다)`;
  if (percent === 80) return `${assumption}(${unit === "단지" ? "10곳" : "10건"} 중 약 2${unit === "단지" ? "곳" : "건"}은 범위 밖일 수 있습니다)`;
  return `${assumption}(${unit === "단지" ? "20곳" : "20건"} 중 약 1${unit === "단지" ? "곳" : "건"}은 범위 밖일 수 있습니다)`;
}

export function meanRangeLabel(level: number = 0.95): string {
  return `${intervalPercent(level)}% 평균 추정범위`;
}

export function meanRangeExplain(level: number = 0.95): string {
  return `${meanRangeLabel(level)} — 이 조건 거래들의 평균 가격 수준의 불확실성이며, 개별 거래 가격대가 아닙니다`;
}

export function individualRangeLabel(subject: EstimateRangeSubject = "거래", level: number = 0.95): string {
  const percent = intervalPercent(level);
  if (subject === "단지") return `${percent}% 단지 중앙단가 예측범위`;
  return `${percent}% 개별 ${subject} 예측범위`;
}

export function individualPredictLabel(level: number = 0.95): string {
  return `${intervalPercent(level)}% 개별 예측범위`;
}

export function individualRangeExplain(subject: EstimateRangeSubject = "거래", level: number = 0.95): string {
  const title = subject === "거래" ? individualPredictLabel(level) : individualRangeLabel(subject, level);
  return `${title} — ${outsideIntervalPhrase(level)}`;
}

export function individualRangeHint(subject: EstimateRangeSubject = "거래"): string {
  if (subject === "단지") return "동일 조건의 단지 기간 중앙단가 관측값의 변동을 고려한 통계적 범위";
  if (subject === "필지") return "개별 필지 가격의 변동까지 고려한 통계적 범위";
  return "개별 거래가격의 변동까지 고려한 통계적 범위";
}

export function intervalLevelSummary(level: number = 0.95): string | null {
  const percent = intervalPercent(level);
  if (percent === 95) return null;
  return `${outsideIntervalPhrase(level)}. 수준을 낮추면 범위는 좁아 보이지만, 이 수준은 실제 적중률을 보증하지 않습니다.`;
}

export const INTERVAL_LEVEL_RANGE_NOTE =
  "선택한 수준에 따라 다릅니다. 모형의 가정이 맞다면 70%는 10건 중 약 3건, 80%는 10건 중 약 2건, 95%는 20건 중 약 1건이 범위 밖일 수 있습니다.";

export function predictionIntervalHelp(level: number): { summary: string; points: readonly string[] } {
  return {
    summary:
      "입력한 조건에서 개별 거래의 변동까지 고려한 통계적 범위입니다. 라벨의 수준은 모형의 이론적 포함 비율이며 실제 적중률을 보증하지 않습니다.",
    points: [
      `평균 추정범위보다 넓을 수 있습니다. ${outsideIntervalPhrase(level)}.`,
      "수준을 낮추면 범위가 좁아 보이지만 추정값과 모형 정확도는 바뀌지 않습니다.",
    ],
  };
}

export const LINEAR_INTERVAL_WARNING =
  "선형 모형은 금액이 높은 물건에서 예측범위가 실제 가격 변동성을 충분히 반영하지 못할 수 있습니다. 로그 모형도 함께 확인하세요.";

export const INTERVAL_READING = [
  "범위는 모형이 맞고 오차가 일정하다고 가정해 계산한 통계 범위입니다. 거래가격을 보증하지 않으며 감정평가가 아닙니다.",
  "수준(70·80·95%)은 모형의 이론적 포함 비율이며 실제 적중률을 보증하지 않습니다.",
  "수준을 바꿔도 추정값과 모형 정확도는 그대로이고 범위의 폭만 달라집니다. 수준을 낮추면 범위가 좁아 보이지만, 모형의 가정이 맞다면 범위 밖 거래가 늘어납니다. 보수적으로 보려면 95%를 고르세요.",
  "평균 추정범위는 이 조건 거래들의 평균 가격 수준의 불확실성이고, 개별 예측범위는 거래 한 건의 가격대입니다. 개별 범위가 훨씬 넓은 것이 정상입니다.",
  "표본이 작거나(예: 20건 안팎) 입력 조건이 학습 자료 범위 밖이면 범위를 믿기 어렵습니다.",
  "로그 모형은 평균 보정 때문에 추정값이 범위의 가운데가 아닐 수 있습니다.",
  "쌍둥이 지역 거래를 합쳐도 범위가 항상 좁아지지는 않습니다.",
] as const;

export function collectiveIntervalReading(unit: IntervalObservationUnit = "거래"): readonly string[] {
  const unitReading =
    unit === "단지"
      ? "평균 추정범위는 이 조건 단지들의 평균 중앙단가의 불확실성이고, 개별 예측범위는 단지 하나의 중앙단가 범위입니다. 개별 거래가격 범위가 아닙니다."
      : "평균 추정범위는 이 조건 거래들의 평균 가격 수준의 불확실성이고, 개별 예측범위는 거래 한 건의 가격대입니다.";
  return [
    "범위는 모형이 맞고 오차가 일정하다고 가정해 계산한 통계 범위입니다. 가격을 보증하지 않으며 감정평가가 아닙니다.",
    "수준(70·80·95%)은 모형의 이론적 포함 비율이며 실제 적중률을 보증하지 않습니다.",
    "수준을 바꿔도 추정값과 모형 정확도는 그대로이고 범위의 폭만 달라집니다. 수준을 낮추면 범위가 좁아 보이지만, 모형의 가정이 맞다면 범위 밖이 늘어납니다. 보수적으로 보려면 95%를 고르세요.",
    unitReading,
    "가격대에 따라 실제로 범위에 들어오는 비율이 다를 수 있습니다. 특히 가격이 아주 낮거나 높은 쪽은 범위를 벗어나는 경우가 더 많을 수 있습니다.",
    "표본이 작거나 입력 조건이 학습 자료 범위 밖이면 범위를 믿기 어렵습니다.",
    "로그 모형은 평균 보정 때문에 추정값이 범위의 가운데가 아닐 수 있습니다.",
  ] as const;
}
