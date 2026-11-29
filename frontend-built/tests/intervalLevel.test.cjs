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

test("라벨 기본값은 95이고 토지·집합이 쓰던 문구와 같다", () => {
  assert.equal(copy.meanRangeLabel(), "95% 평균 추정범위");
  assert.equal(copy.meanRangeLabel(), copy.ESTIMATE_COPY.meanRangeLabel);
  assert.equal(copy.individualRangeLabel(), "95% 개별 거래 예측범위");
  assert.equal(copy.individualRangeLabel("필지"), "95% 개별 필지 예측범위");
  assert.equal(copy.individualRangeLabel("단지"), "95% 단지 중앙단가 예측범위");
  assert.equal(copy.ESTIMATE_COPY.meanRangeHint, "이 조건에서 평균적인 가격수준을 추정한 범위");
});

test("70·80·95 문구는 범위 밖 건수를 같이 말한다", () => {
  assert.equal(
    copy.individualRangeExplain("거래", 0.8),
    "80% 개별 거래 예측범위 — 비슷한 거래 10건 중 약 2건은 이 범위 밖입니다",
  );
  assert.equal(copy.outsideIntervalPhrase(0.7), "비슷한 거래 10건 중 약 3건은 이 범위 밖입니다");
  assert.equal(copy.outsideIntervalPhrase(0.95), "비슷한 거래 20건 중 약 1건은 이 범위 밖입니다");
  assert.match(copy.meanRangeExplain(0.8), /^80% 평균 추정범위 — /);
  assert.equal(copy.intervalLevelSummary(0.95), null);
  assert.match(copy.intervalLevelSummary(0.8), /10건 중 약 2건/);
  assert.equal(copy.INTERVAL_READING.length, 6);
});

test("선형 모형만 고가 구간 경고를 붙인다", () => {
  assert.match(level.linearIntervalWarning("linear"), /금액이 높은 물건/);
  assert.equal(level.linearIntervalWarning("log"), null);
  assert.equal(level.linearIntervalWarning("loglog"), null);
});

test("예측 요청 본문에 화면이 고른 수준을 넣는다", () => {
  const body = level.withIntervalLevel({ admin_level: "eupmyeondong", gross_area: 100 }, 0.8);
  assert.equal(body.interval_level, 0.8);
  assert.equal(body.gross_area, 100);
  assert.equal(level.DEFAULT_INTERVAL_LEVEL, 0.8);
});
