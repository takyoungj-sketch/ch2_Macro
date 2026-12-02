import { test } from "node:test";
import assert from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
import type {
  CollectivePredictOptions,
  CollectiveRegressionPredictInputs,
  CollectiveRegressionPredictResponse,
} from "../../src/types";
import { PredictPanel } from "../../src/components/BuildingRegressionPanel";
import { collectiveWarningText } from "../../src/utils/collectiveHelpPresentation";

const opts: CollectivePredictOptions = {};
const vars = {
  exclusive_area: false,
  building_age: false,
  floor: false,
  dong: false,
  housing_subtype: false,
  households: false,
  parking: false,
  assessed_land_price: false,
  structure: false,
  asset_type_dummy: false,
  contract_period: false,
};

function prediction(
  intervalLevel: number,
  warnings: string[] = [],
): CollectiveRegressionPredictResponse & { inputSignature: string } {
  return {
    inputSignature: "same-content",
    n: 80,
    model_type: "linear",
    y_hat: 10000,
    pi_lower: 9000,
    pi_upper: 11000,
    ci_lower: 9800,
    ci_upper: 10200,
    interval_level: intervalLevel,
    warnings,
  };
}

function renderPrediction(
  result: CollectiveRegressionPredictResponse & { inputSignature: string },
  selectedLevel: 0.8 | 0.95,
  individualOpen: boolean,
) {
  return renderToStaticMarkup(
    <PredictPanel
      opts={opts}
      vars={vars}
      floorMode="relative"
      useCohort={false}
      inputs={{} as CollectiveRegressionPredictInputs}
      setInputs={() => {}}
      onPredict={() => {}}
      intervalLevel={selectedLevel}
      onIntervalLevel={() => {}}
      individualOpen={individualOpen}
      setIndividualOpen={() => {}}
      pending={false}
      disabled={false}
      result={result}
    />,
  );
}

test("실제 집합 예측 패널: 95% 응답 뒤 개별 범위 펼침 상태와 카드 유지", () => {
  const html = renderPrediction(prediction(0.95), 0.95, true);
  assert.match(html, /10,000만원/);
  assert.match(html, /95% 평균 추정범위/);
  assert.match(html, /95% 개별 거래 예측범위/);
  assert.match(html, /개별 거래 예측범위 보기 \(평균 범위보다 넓습니다\)/);
  assert.match(html, /<details open="">/);
});

test("응답 80%·선택 95% 상태에서도 80% 카드가 사라지지 않음", () => {
  const html = renderPrediction(prediction(0.8), 0.95, true);
  assert.match(html, /10,000만원/);
  assert.match(html, /80% 평균 추정범위/);
  assert.match(html, /80% 개별 거래 예측범위/);
  assert.match(html, /<details open="">/);
  assert.match(html, /aria-pressed="true"/);
});

test("거래형 서버 외삽 경고는 사용자 문구로 바꾸고 바깥·상세에 함께 표시", () => {
  const warning = "전용면적=180 — 표본 상한(130) 초과 (외삽)";
  const html = renderPrediction(prediction(0.8, [warning]), 0.8, false);
  const shown = "전용면적=180 — 표본 상한(130) 초과 (학습 자료 범위 밖 입력)";
  assert.equal(html.split(shown).length - 1, 2);
  assert.ok(!html.includes("(외삽)"));
  assert.equal(collectiveWarningText(warning), shown);
});
