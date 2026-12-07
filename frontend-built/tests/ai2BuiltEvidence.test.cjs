const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

const file = path.resolve(__dirname, "../../shared/ai2-screen/builtEvidence.ts");
const compiled = ts.transpileModule(fs.readFileSync(file, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const source = new Module(file, module);
source._compile(compiled, file);
const { buildAi2PredictionEvidence, collectAi2BuiltEvidence } = source.exports;

const base = { n: 84, scope_label: "미아동", analysis: { model_signature: "base" }, coefficients: [] };
const upper = { n: 190, scope_label: "강북구", analysis: { model_signature: "upper" }, coefficients: [] };
const prediction = { inputSignature: "request", verified_model_signature: "base", y_hat: 6243.84, ci_lower: 2800.92,
  ci_upper: 8800.12, pi_lower: -32.6, pi_upper: 22001.03, interval_level: 0.8, input_ranges: [
    { name: "gross_area", label: "연면적", value: 420 },
  ] };

test("publishes only a prediction for the current inputs and verified fit", () => {
  assert.equal(buildAi2PredictionEvidence(base, prediction, "edited", false, []), null);
  assert.equal(buildAi2PredictionEvidence(upper, prediction, "request", false, []), null);
  const ready = buildAi2PredictionEvidence(base, prediction, "request", false, []);
  assert.equal(ready.y_hat, 6244);
  assert.equal(ready.ci_lower, 2801);
  assert.equal(ready.interval_percent, 80);
  assert.deepEqual(ready.inputs, [{ name: "gross_area", label: "연면적", value: 420 }]);
  assert.equal(buildAi2PredictionEvidence(base, prediction, "request", true, []).y_hat, undefined);
});

test("projects visible upper results and never copies residual dots or trade identifiers", () => {
  const regression = { primary: { ...base, residuals: {
    n: 84, groups: [{ key: "region", label: "private-location", groups: [{ label: "private-town", n: 7 }] }],
    influential: [{ rank: 490, price: 10000, label: "private-address", transaction_id: 123456 }],
    points: [{ x: 1, y: 2 }],
  } }, comparisons: [upper] };
  const ctx = { facts: { primary: { n: 84 } } };
  const result = buildAi2PredictionEvidence(base, prediction, "request", false, []);
  const upperResult = buildAi2PredictionEvidence(upper, { ...prediction, verified_model_signature: "upper" }, "request", false, []);
  const closed = collectAi2BuiltEvidence(ctx, regression, result, upperResult, false, false).facts;
  assert.equal(closed.screen_predictions.upper, undefined);
  assert.equal(closed.screen_upper_refits, undefined);
  const opened = collectAi2BuiltEvidence(ctx, regression, result, upperResult, true, true).facts;
  assert.equal(opened.screen_predictions.upper.n, 190);
  assert.equal(opened.screen_upper_refits[0].n, 190);
  assert.equal(opened.screen_regression_stale, true);
  assert.equal(opened.screen_residuals.influential[0].rank, 1);
  assert.doesNotMatch(JSON.stringify(opened.screen_residuals), /private|transaction_id|123456|points/);
  assert.deepEqual(ctx.facts, { primary: { n: 84 } });
});
