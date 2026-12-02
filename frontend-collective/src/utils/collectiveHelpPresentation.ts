import type { AnalysisExplain, ReadableHelpIntro } from "@ch2/analysis-help";
import { collectiveIntervalReading, outsideIntervalPhrase, type IntervalObservationUnit } from "@ch2/stats-glossary";

const METRICS: Record<string, ReadableHelpIntro> = {
  rolling_window: { title: "롤링 구간", summary: "직전 월말을 기준으로 최근 3년·5년·7년의 계약을 조회합니다.", points: ["계약일을 기준으로 하므로 달력 연도별 집계와 기간이 다를 수 있습니다.", "기간을 바꾸면 조회 거래 수와 분석 표본도 달라집니다."], notes: ["다른 화면의 통계와 비교할 때는 시작일·종료일이 같은지 먼저 확인해 주세요."] },
  floor_utility_index: { title: "층·면적 효용지수", summary: "선택한 단지나 도로명 묶음에서 층·면적 구간에 따른 상대적인 단가 수준을 비교합니다.", points: ["기준이 100%일 때 112%는 기준보다 약 12% 높은 수준입니다. 실제 기준 구간을 함께 확인해 주세요.", "보정한 지수와 원자료의 평균은 다를 수 있습니다. 회귀·단순 집계 등 화면에 표시된 계산 방식을 확인해 주세요."], notes: ["표본이 부족해 지수가 제공되지 않는 구간은 값을 임의로 채우지 않습니다. 지수는 인과관계나 적정가격을 뜻하지 않습니다."] },
  commercial_cluster: { title: "도로명 묶음", summary: "비주거 집합은 같은 시군구에서 도로명을 기준으로 묶은 거래를 분석합니다.", points: ["개별 건물이나 주거 단지 단위와 다릅니다. 목록의 단가는 해당 도로명 묶음의 거래를 기준으로 합니다."], notes: ["도로명 하나가 하나의 상권을 뜻하지는 않습니다. 같은 도로에서도 건물·층·입지 차이가 남을 수 있습니다."] },
  type_stats_vs_complex_scale: { title: "유형별 통계와 단지 전체 규모", summary: "같은 지번의 아파트·오피스텔도 거래 통계는 유형별로 구분합니다.", points: ["거래 수와 중앙값은 선택한 유형의 자료입니다. 세대수·주차·시공사 등은 단지 전체 정보일 수 있습니다.", "다른 유형의 거래를 보려면 해당 유형의 목록이나 비교 화면을 확인해 주세요."], notes: ["단지 전체 세대수를 특정 유형의 세대수로 해석하지 마세요."] },
  r_squared: { title: "결정계수 R²", summary: "모형이 분석 대상 값의 변동을 얼마나 설명하는지 나타내는 적합도 지표입니다.", points: ["같은 표본과 척도에서는 값이 클수록 표본 안의 변동을 많이 설명합니다.", "로그 척도와 원래 척도의 R²는 직접 비교하지 마세요."], notes: ["높은 설명력이 새로운 거래의 정확한 예측이나 인과관계를 보장하지는 않습니다."] },
  adj_r_squared: { title: "조정 R²", summary: "표본 수와 변수 수를 고려해 결정계수를 조정한 값입니다.", points: ["같은 표본에서 변수를 늘렸을 때 설명력이 개선되는지 참고할 수 있습니다."], notes: ["표본·단위·척도가 다르면 수치만으로 모형의 우열을 판단하기 어렵습니다."] },
  mape: { title: "학습 MAPE", summary: "분석에 사용한 자료에서 실제값과 예측값의 차이를 절대오차율로 계산한 평균입니다.", points: ["값이 작을수록 해당 표본 안의 오차가 작습니다. 높게 또는 낮게 추정한 방향을 나타내지는 않습니다.", "거래금액과 단지 단가 등 분석 대상과 단위를 확인해 주세요."], notes: ["새로운 자료의 예측 성능과 다를 수 있습니다. 서로 다른 분석 단위·가중 방식의 오차를 같은 지표처럼 비교하지 마세요."] },
  cv_mape: { title: "교차검증 MAPE", summary: "학습에 사용하지 않은 자료를 예측해 계산한 절대오차율의 평균입니다.", points: ["5겹 교차검증은 자료를 다섯 부분으로 나누고, 한 부분씩 평가하는 방식입니다. 실제 화면에 표시된 검증 방법과 완료 여부를 확인해 주세요.", "분리 검증 오차는 학습·모형 선정에 사용하지 않은 별도 자료의 오차입니다. 학습 오차와 구분해서 읽어 주세요."], notes: ["평가 표본·완료 구간·계산 기준이 다른 결과는 단순 비교하지 마세요. 검증을 완료하지 못한 경우 값을 임의로 채우지 않습니다."] },
  fit_n: { title: "적합 표본 수", summary: "현재 회귀계수를 계산하는 데 실제로 사용한 관측값의 수입니다.", points: ["분석에 따라 거래 또는 단지가 관측 단위입니다. 화면의 분석 단위를 먼저 확인해 주세요.", "조회 건수와 실제 적합 표본 수는 결측치·필터 등의 처리로 다를 수 있습니다."], notes: ["표본 수만으로 모형의 품질을 판단할 수는 없습니다. 실제 반영 변수와 제외 내역도 함께 확인해 주세요."] },
  coefficient: { title: "회귀계수", summary: "다른 조건이 같을 때 각 변수와 분석 대상 값이 어떤 관계를 보이는지 나타냅니다.", points: ["숫자 변수는 단위 변화에 따른 차이로, 범주형 변수는 기준 범주와의 차이로 읽습니다.", "선형·로그 모형은 계수의 의미가 다릅니다. 표의 효과 해석과 실제 반영 변수를 함께 확인해 주세요."], notes: ["유의한 계수도 인과적 효과를 뜻하지 않습니다. 변수끼리 정보가 겹치면 계수를 따로 해석하기 어려울 수 있습니다."] },
  se: { title: "표준오차 SE", summary: "추정한 회귀계수의 불확실성을 나타냅니다.", points: ["같은 계수와 단위에서는 값이 클수록 추정의 불확실성이 큽니다. 계수·t값·p값을 함께 확인해 주세요."], notes: ["단위가 다른 변수의 표준오차 크기를 그대로 비교하지 마세요."] },
  p_value: { title: "p값", summary: "검정의 기준 가정 아래에서 관측한 결과 이상으로 극단적인 결과가 나타날 확률입니다.", points: ["회귀계수 검정은 일반적으로 계수가 0이라는 가정과 자료가 얼마나 어긋나는지 살펴봅니다."], notes: ["가정이 참일 확률이나 분석이 틀렸을 확률이 아닙니다. 작은 p값이 큰 효과나 높은 예측 정확도를 뜻하지도 않습니다."] },
  f_p_value: { title: "모형 전체의 F 검정", summary: "설명변수를 함께 고려한 모형의 통계적 연관성을 확인합니다.", points: ["일반적으로 절편을 제외한 설명변수의 계수가 모두 0이라는 가정을 검정합니다."], notes: ["유의하더라도 모든 변수가 유의하거나 개별 거래의 예측이 정확하다는 뜻은 아닙니다."] },
  confidence_interval: { title: "평균 추정범위", summary: "입력 조건에서 평균적인 분석 대상 수준에 대한 불확실성을 나타내는 범위입니다.", points: ["화면에 표시된 단위가 거래금액인지 단지 단가인지 확인해 주세요. 개별 거래의 변동은 포함하지 않습니다."], notes: ["개별 부동산의 적정가격 범위나 실제 거래의 보장 범위가 아닙니다."] },
  prediction_interval: { title: "개별 예측범위", summary: "입력 조건에서 개별 관측값의 변동까지 고려한 통계적 범위입니다.", points: ["거래·단지 등 화면에 표시된 예측 단위에 맞춰 읽어 주세요. 평균 추정범위보다 넓을 수 있습니다."], notes: ["실제 결과가 반드시 포함되는 범위가 아니며 감정평가 구간도 아닙니다."] },
  log_model: { title: "로그모형", summary: "분석 대상 값에 로그를 적용해 상대적인 변화와 변수의 관계를 살펴보는 모형입니다.", points: ["선형모형과 계수의 단위가 다릅니다. 계수 표의 효과 해석을 함께 확인해 주세요."], notes: ["로그 계수는 정확한 지수변환을 적용해 해석해야 합니다. 모형 종류만으로 더 정확하다고 판단하지 마세요."] },
  aic: { title: "AIC", summary: "적합도와 변수 수를 함께 고려하는 모형 비교 기준입니다.", points: ["같은 비교 조건에서는 값이 낮은 모형을 선호합니다."], notes: ["절대값을 정확도 점수로 읽지 마세요. 표본과 종속변수 척도가 다른 후보는 직접 비교하기 어렵습니다."] },
  bic: { title: "BIC", summary: "적합도와 모형의 복잡도를 함께 고려하며 표본 수에 따라 변수 수에 부담을 주는 기준입니다.", points: ["같은 비교 조건에서는 낮은 값을 선호하며, AIC보다 단순한 모형을 선호하는 경향이 있습니다."], notes: ["표본·척도가 다른 후보는 수치만으로 비교하지 마세요."] },
};

export function collectiveHelpIntro(explain: AnalysisExplain): ReadableHelpIntro | undefined {
  const id = explain.spec_id;
  if (id.startsWith("collective.glossary.")) return METRICS[id.slice("collective.glossary.".length)];
  if (id.includes("regression_explore")) {
    const commercial = id.startsWith("commercial");
    return {
      title: commercial ? "도로명별 회귀 결과 읽기" : "단지 회귀 결과 읽기",
      summary: commercial ? "선택한 도로명 묶음의 거래로 금액과 여러 조건의 관계를 분석합니다." : "선택한 단지와 추가 단지의 거래로 금액과 여러 조건의 관계를 분석합니다.",
      points: ["선형모형은 금액의 차이로, 로그모형은 금액의 상대적 차이로 계수를 읽습니다. 계수 표의 효과 해석을 함께 확인해 주세요.", "학습 MAPE는 분석에 사용한 자료의 오차입니다. 교차검증·분리 검증 오차와 구분하고, 완료한 평가 구간과 거래 수를 확인해 주세요.", "실제 반영 변수와 기준 범주는 결과에서 확인할 수 있습니다. 조건이나 변수를 바꿨다면 회귀분석을 다시 실행해 주세요."],
      notes: ["계수는 통계적 관계이며 인과관계나 개별 부동산의 적정가격을 뜻하지 않습니다.", commercial ? "같은 도로명 묶음 안에서도 건물과 입지 차이가 남을 수 있습니다. 건물 한 곳만의 결과로 해석하지 마세요." : "선택한 단지·기간·표본 안의 관계입니다. 추가 단지의 구성에 따라 계수와 추정 결과가 달라질 수 있습니다."],
    };
  }
  if (id.includes("floor_index")) return {
    title: id.startsWith("commercial") || id.startsWith("cluster") ? "도로명별 효용지수 읽기" : "단지 효용지수 읽기",
    summary: "층·면적 구간 등 선택한 조건의 상대적인 가격 수준을 지수로 비교합니다. 회귀 보정과 단순 집계 중 화면에 표시된 계산 방식을 먼저 확인해 주세요.",
    points: ["기준 지수가 100%일 때 112%는 기준보다 약 12% 높은 수준입니다. 사용한 기준 구간을 함께 확인해 주세요.", ...(explain.reference ? [explain.reference] : ["층과 면적, 주거·비주거는 기준 구간이 다를 수 있습니다."]), "평균 열은 원자료의 평균이며, 보정한 지수와 다를 수 있습니다. 금액을 분석하는 회귀 탭과도 분석 목적이 다릅니다."],
    notes: ["지수는 해당 자료에서 관찰된 상대적 수준입니다. 인과관계나 개별 부동산의 적정가격을 뜻하지 않습니다.", "표본이 적어 지수가 제공되지 않거나 참고용으로 표시된 구간은 신중하게 해석해 주세요."],
  };
  if (id === "apt_twin_region_tab_v1") return {
    title: "쌍둥이 지역 선택", summary: "기준 지역과 아파트 단지 구성·가격분포가 가까운 지역을 찾아 보여 줍니다.",
    points: ["후보 순위는 아파트 자료를 기준으로 계산합니다. 오피스텔과 연립·다세대의 유사도 순위는 아닙니다.", "선택한 지역을 추가하면 기존 선택 지역과 합쳐 회귀분석할 수 있습니다. 표본 수와 지역 구성을 함께 확인해 주세요.", "지역 변수를 켜면 지역별 금액 수준 차이를 구분합니다. 실제 반영된 변수와 추정 대상 지역을 확인해 주세요."],
    notes: ["유사한 지역이라는 이유만으로 예측이 더 정확해지는 것은 아닙니다. 추가 전후의 결과를 함께 살펴봐 주세요."],
  };
  const other: Record<string, ReadableHelpIntro> = {
    "collective.trend.v1": { title: "단기 추세 읽기", summary: "선택한 기간의 거래로 최근 가격 흐름을 살펴봅니다.", points: ["거래 수와 집계 기간을 함께 확인해 주세요. 거래된 면적과 유형이 달라지면 가격 수준도 달라질 수 있습니다."], notes: ["과거 거래의 흐름이며 향후 가격을 보장하지 않습니다."] },
    "collective.long_term.v1": { title: "장기 추세 읽기", summary: "연도별 거래를 비교해 장기적인 가격 흐름을 살펴봅니다.", points: ["연도마다 표본 수와 거래 구성이 다를 수 있습니다. 거래가 적은 연도는 신중하게 비교해 주세요."], notes: ["거래 구성 차이와 시점 변화가 함께 반영될 수 있습니다."] },
    "collective.histogram.v1": { title: "거래 분포 읽기", summary: "선택한 거래가 어느 금액·면적 등의 구간에 모여 있는지 보여 줍니다.", points: ["막대의 구간과 거래 수를 확인해 주세요. 필터나 기간을 바꾸면 분포도 달라집니다."], notes: ["거래가 많이 모인 구간이 개별 부동산의 적정가격을 뜻하지는 않습니다."] },
    "collective.tx_list.v1": { title: "거래목록 이용 방법", summary: "현재 조회 조건에 해당하는 개별 거래를 확인합니다.", points: ["열별 필터와 거래 수를 확인해 주세요. 목록에 보이는 거래와 회귀에 사용된 거래는 결측치 등의 처리로 다를 수 있습니다."], notes: ["원자료의 결측이나 공개 범위에 따라 일부 항목은 표시되지 않을 수 있습니다."] },
    sale_rent_join_v1: { title: "매매·전월세 자료 연결", summary: "매매자료와 전월세자료를 같은 건물 기준으로 연결해 살펴봅니다.", points: ["건물의 연결 여부와 매매·전월세의 각각의 조회 기간을 확인해 주세요. 연결되지 않은 자료는 확인된 정보처럼 해석하지 마세요."], notes: ["같은 건물의 거래라도 개별 호실·면적·계약 조건은 다를 수 있습니다."] },
  };
  return other[id];
}

export function collectiveHelpText(text: string): string {
  return text.replace(/\*\*/g, "").replace(/\bscope\b/g, "분석 범위")
    .replace(/\bcontract_date\b/g, "계약일")
    .replace(/\bcluster\b/g, "도로명 묶음").replace(/\bcohort\b/g, "함께 분석할 단지 묶음")
    .replace(/\bin-sample\b/g, "학습 표본 안").replace(/\bfold\b/g, "평가 구간")
    .replace(/\bbaseline\b/g, "기준선").replace(/\btime_adjust\b/g, "거래시점 반영")
    .replace(/\bdrop_first\b/g, "기준 범주 제외").replace(/\bspec\b/g, "계산 기준")
    .replace(/\bFE\b/g, "고정효과");
}

export function collectiveIntervalHelp(
  level: number,
  unit: IntervalObservationUnit,
): ReadableHelpIntro {
  const percent = Math.round(level * 100);
  return {
    title: `${percent}% 범위 수준`,
    summary: outsideIntervalPhrase(level, unit),
    points: [...collectiveIntervalReading(unit)],
    notes: ["범위 수준은 버튼 선택값보다 서버 응답을 우선해 표시합니다."],
  };
}

export function collectiveWarningText(text: string): string {
  return text
    .replace(/극단 외삽/g, "학습 자료 범위를 크게 벗어난 입력")
    .replace(/외삽/g, "학습 자료 범위 밖 입력");
}

export function shouldRequestIntervalPrediction(
  selectedLevel: number,
  appliedLevel: number,
  pendingLevel: number | null | undefined,
): boolean {
  return selectedLevel !== appliedLevel || pendingLevel !== selectedLevel;
}

export function shouldAcceptIntervalResponse(
  responseLevel: number,
  selectedLevel: number,
): boolean {
  return responseLevel === selectedLevel;
}
