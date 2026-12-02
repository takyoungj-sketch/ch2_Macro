const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

function load(file) {
  const loaded = new Module(file, module);
  loaded.filename = file;
  loaded.paths = Module._nodeModulePaths(path.dirname(file));
  loaded._compile(ts.transpileModule(fs.readFileSync(file, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, file);
  return loaded.exports;
}

const copy = load(path.resolve(__dirname, "../../shared/stats-glossary/statisticalEstimateCopy.ts"));
const level = load(path.resolve(__dirname, "../src/utils/intervalLevel.ts"));
const extrapolation = load(path.resolve(__dirname, "../src/utils/extrapolationPolicy.ts"));

test("라벨 기본값은 95이고 토지·집합이 쓰던 문구와 같다", () => {
  assert.equal(copy.meanRangeLabel(), "95% 평균 추정범위");
  assert.equal(copy.meanRangeLabel(), copy.ESTIMATE_COPY.meanRangeLabel);
  assert.equal(copy.individualRangeLabel(), "95% 개별 거래 예측범위");
  assert.equal(copy.individualRangeLabel("필지"), "95% 개별 필지 예측범위");
  assert.equal(copy.individualRangeLabel("단지"), "95% 단지 중앙단가 예측범위");
  assert.equal(copy.ESTIMATE_COPY.meanRangeHint, "이 조건에서 평균적인 가격수준을 추정한 범위");
});

test("70·80·95 문구는 가정이 맞을 때의 범위 밖 건수를 말한다", () => {
  const at80 = copy.individualRangeExplain("거래", 0.8);
  assert.match(at80, /^80% 개별 예측범위 — /);
  assert.match(at80, /모형의 가정이 맞다면/);
  assert.match(at80, /10건 중 약 2건은 범위 밖일 수 있습니다/);
  assert.match(copy.outsideIntervalPhrase(0.7), /10건 중 약 3건은 범위 밖일 수 있습니다/);
  assert.match(copy.outsideIntervalPhrase(0.95), /20건 중 약 1건은 범위 밖일 수 있습니다/);
  assert.match(copy.meanRangeExplain(0.8), /^80% 평균 추정범위 — /);
  assert.equal(copy.intervalLevelSummary(0.95), null);
  assert.match(copy.intervalLevelSummary(0.8), /모형의 가정이 맞다면/);
  assert.ok(copy.INTERVAL_READING.some((line) => line.includes("이론적 포함 비율")));
  assert.ok(copy.INTERVAL_READING.every((line) => line.endsWith("다.") || line.endsWith("세요.")));
});

test("선형 모형만 완화된 경고를 붙이고 선택 옆 고정 문장이 있다", () => {
  const warning = level.linearIntervalWarning("linear");
  assert.match(warning, /충분히 반영하지 못할 수 있습니다/);
  assert.doesNotMatch(warning, /가능성이 높습니다|사례 확인/);
  assert.equal(level.linearIntervalWarning("log"), null);
  assert.equal(level.linearIntervalWarning("loglog"), null);
  assert.match(level.INTERVAL_LEVEL_SCOPE_NOTE, /범위의 폭만 달라집니다/);
  const panel = fs.readFileSync(path.resolve(__dirname, "../src/components/PredictPanel.tsx"), "utf8");
  assert.match(panel, /INTERVAL_LEVEL_SCOPE_NOTE/);
});

test("팝오버는 고른 수준만 말하고 정적 도움말은 세 수준을 같이 말한다", () => {
  const React = require("react");
  const { renderToStaticMarkup } = require("react-dom/server");
  const body = (value) => {
    const help = copy.predictionIntervalHelp(value);
    return renderToStaticMarkup(React.createElement("div", null, `${help.summary} ${help.points.join(" ")}`));
  };
  const at70 = body(0.7);
  const at80 = body(0.8);
  const at95 = body(0.95);
  assert.match(at70, /모형의 가정이 맞다면/);
  assert.match(at70, /10건 중 약 3건은 범위 밖일 수 있습니다/);
  assert.doesNotMatch(at70, /약 2건|20건 중 약 1건/);
  assert.match(at80, /10건 중 약 2건은 범위 밖일 수 있습니다/);
  assert.doesNotMatch(at80, /약 3건|20건 중 약 1건/);
  assert.match(at95, /20건 중 약 1건은 범위 밖일 수 있습니다/);
  assert.doesNotMatch(at95, /약 2건|약 3건/);
  assert.notEqual(at70, at80);
  assert.notEqual(at80, at95);
  const note = copy.INTERVAL_LEVEL_RANGE_NOTE;
  assert.equal(note, "선택한 수준에 따라 다릅니다. 모형의 가정이 맞다면 70%는 10건 중 약 3건, 80%는 10건 중 약 2건, 95%는 20건 중 약 1건이 범위 밖일 수 있습니다.");
  assert.match(note, /모형의 가정이 맞다면/);
  const result = fs.readFileSync(path.resolve(__dirname, "../src/components/BasicPredictionResult.tsx"), "utf8");
  assert.match(result, /termId="prediction_interval" level=\{shownLevel\}/);
  assert.match(result, /개별 거래 예측범위 보기 \(평균 범위보다 넓습니다\)/);
  assert.match(result, /이 조건 거래들의 평균 가격 수준 범위입니다\. 개별 거래가격 범위가 아닙니다\./);
  assert.match(result, /범위를 읽는 법 · 상세 주의사항/);
  assert.doesNotMatch(result, /PredictionIntervalGuide/);
  const panel = fs.readFileSync(path.resolve(__dirname, "../src/components/PredictPanel.tsx"), "utf8");
  assert.match(panel, /!basicPresentation && <div role="group" aria-label="예측범위 수준"/);
  assert.match(panel, /!basicPresentation && <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">\{INTERVAL_LEVEL_SCOPE_NOTE\}/);
  for (const file of ["src/utils/builtAnalysisHelp.ts", "src/utils/builtHelpPresentation.ts", "src/components/StatsGlossaryHelp.tsx"]) {
    const text = fs.readFileSync(path.resolve(__dirname, "..", file), "utf8");
    assert.match(text, /INTERVAL_LEVEL_RANGE_NOTE/);
    assert.doesNotMatch(text, /약 80%는/);
  }
  const presentation = fs.readFileSync(path.resolve(__dirname, "../src/utils/builtHelpPresentation.ts"), "utf8");
  assert.doesNotMatch(presentation, /AVM|ŷ|Xβ|외삽/);
});

test("보완 v1은 응답 수준을 표시하고 개별 범위 펼침 상태를 유지하며 basic 배지에서 외삽을 숨긴다", () => {
  assert.equal(
    copy.meanRangeLabel(level.resolveIntervalLevel(0.8, 0.95)),
    "80% 평균 추정범위",
  );
  assert.match(copy.outsideIntervalPhrase(level.resolveIntervalLevel(0.8, 0.95)), /10건 중 약 2건/);

  const basicBadge = extrapolation.basicExtrapolationBadge(extrapolation.extrapolationBadge(2));
  const extremeBadge = extrapolation.basicExtrapolationBadge(extrapolation.extrapolationBadge(4));
  assert.equal(basicBadge.label, "학습 자료 범위 밖 입력");
  assert.equal(extremeBadge.label, "학습 자료 범위를 크게 벗어난 입력");
  assert.doesNotMatch(`${basicBadge.label} ${extremeBadge.label}`, /외삽/);

  const result = fs.readFileSync(path.resolve(__dirname, "../src/components/BasicPredictionResult.tsx"), "utf8");
  assert.match(result, /meanRangeLabel\(shownLevel\)/);
  assert.match(result, /open=\{individualRangeOpen\}/);
  assert.match(result, /onIndividualRangeOpenChange/);
  const panel = fs.readFileSync(path.resolve(__dirname, "../src/components/PredictPanel.tsx"), "utf8");
  assert.match(panel, /const \[individualRangeOpen, setIndividualRangeOpen\] = useState\(false\)/);
  assert.match(panel, /displayIntervalLevel=\{shownLevel\}/);
  assert.match(panel, /individualRangeOpen=\{individualRangeOpen\}/);
  assert.match(panel, /onIndividualRangeOpenChange=\{setIndividualRangeOpen\}/);
});

test("예측 문맥은 고른 수준과 화면과 같은 만원 정수를 넘긴다", () => {
  const ctx = load(path.resolve(__dirname, "../src/api/aiContext.ts"));
  const built = ctx.buildBuiltPredictionContext({
    y_hat: 38752.12,
    pi_lower: 26499.975,
    pi_upper: 51000.4,
    ci_lower: 30000.5,
    ci_upper: 40000.2,
    interval_level: 0.95,
  }, { regionLabel: "대전 중구", assetType: "commercial,detached" });
  assert.equal(built.panel, "PredictionCard");
  assert.equal(built.facts.interval_level, 0.95);
  assert.equal(built.facts.y_hat, 38752);
  assert.equal(built.facts.pi_lower, 26500);
  assert.equal(built.facts.ci_lower, 30001);
  const omitted = ctx.buildBuiltPredictionContext({
    y_hat: 10.2, pi_lower: 1, pi_upper: 2, ci_lower: 3, ci_upper: 4,
  }, { regionLabel: "대전", assetType: "commercial" });
  assert.equal(omitted.facts.interval_level, undefined);
});

test("질문 범위 줄은 답변과 같은 유형 이름을 쓴다", () => {
  const labels = load(path.resolve(__dirname, "../../shared/ai-assistant/assetLabel.ts"));
  assert.equal(labels.displayAssetType("commercial,detached"), "상업업무·단독다가구");
  assert.equal(labels.displayAssetType("상업업무·단독다가구"), "상업업무·단독다가구");
  assert.equal(labels.displayAssetType("apartment"), "apartment");
  assert.equal(labels.displayAssetType(""), undefined);
});

test("예측 요청 본문에 화면이 고른 수준을 넣는다", () => {
  const body = level.withIntervalLevel({ admin_level: "eupmyeondong", gross_area: 100 }, 0.8);
  assert.equal(body.interval_level, 0.8);
  assert.equal(body.gross_area, 100);
  assert.equal(level.DEFAULT_INTERVAL_LEVEL, 0.8);
});
