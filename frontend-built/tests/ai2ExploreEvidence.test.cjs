const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");
const previous = require.extensions[".ts"];
require.extensions[".ts"] = (m, f) => m._compile(ts.transpileModule(fs.readFileSync(f, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, f);
const { buildAi2ExploreEvidence, attachAi2ExploreEvidence, twinComparison } =
  require(path.resolve(__dirname, "../../shared/ai2-screen/exploreEvidence.ts"));
const { collectAi2BuiltEvidence } = require(path.resolve(__dirname, "../../shared/ai2-screen/builtEvidence.ts"));
if (previous) require.extensions[".ts"] = previous;
else delete require.extensions[".ts"];

const first = { rank: 1, response_scale: "linear", blocks: ["land_area"], metrics: { cv_mape: 24.9, adj_r_squared: .71 },
  coefficients: [{ name: "land_area", estimate: 91.24, p_value: .004 }] };
const stage1 = { primary: first, alternate: first, fit_n: 86, selection_n: 86, candidates_predictive: [first], candidates_explanatory: [first] };
const stage2 = { ran: true, research_ran: true, pools: [], inspect_pool: { n: 218, region_codes: ["1111111100", "2222222200"],
  adj_r_squared: .815, cv_mape: 22.1, confirm_cv_mape: 31, paired_local_cv_mape: 24.1, scored_on: "anchor_common" },
  research: { n: 208, region_codes: ["1111111100", "2222222200"], blocks: ["land_area"] },
  twin_validation_details: [{ region_code: "2222222200", effective_count: 132 }], };
const data = { stage1, stage2, warnings: ["화면 표본 안내입니다. 아래를 확인하세요."],
  analysis_scope: { scope_label: "미아동", scope_n_tx: 87, time: { window_years: 5 },
    region_units: [{ code: "1111111100", name: "미아동" }], region_addrs: ["PRIVATE"] } };
const input = { scopeKey: "current", resultScopeKey: "current", data,
  choices: [{ code: "2222222200", label: "예시동", rank: 1, similarityScore: .91, detail_scores: { hidden: 12 } }],
  executed: ["2222222200"], checked: ["2222222200"] };

test("publishes only current successful explorer data and matched display fields", () => {
  assert.equal(buildAi2ExploreEvidence({ ...input, data: null }), null);
  assert.equal(buildAi2ExploreEvidence({ ...input, resultScopeKey: "stale" }), null);
  const scoped = buildAi2ExploreEvidence({ ...input, selected: { mode: "predict", stage: stage1, candidate: first },
    selectedRefit: { road_width_reference: "25m미만" } });
  assert.equal(scoped.local.predictive[0].search_cv_mape, 24.9);
  assert.equal(scoped.local.selected.refit_reference_categories["도로조건"], "25m미만");
  assert.equal(scoped.twins.twin1.n, 218);
  assert.deepEqual(scoped.twins.comparison.map(({ model_label, ...row }) => row),
    twinComparison(data, 0, "계산 완료", "계산 완료").modelValues);
  assert.deepEqual(scoped.twins.twin1.regions, ["미아동", "예시동"]);
  const attached = attachAi2ExploreEvidence({ facts: {} }, scoped, "current");
  assert.equal(attachAi2ExploreEvidence({ facts: {} }, scoped, "different").facts.screen_local_explore, undefined);
  assert.doesNotMatch(JSON.stringify(attached.facts), /1111111100|2222222200|detail_scores|PRIVATE|확인하세요/);
});

test("checked regions and matching predictions reflect what is open", () => {
  const value = { y_hat: 70000 };
  const open = { ...input, twinView: { poolIndex: 0, twin1Open: true, twin2Open: false },
    predictions: { twin1: value, twin2: value } };
  assert.equal(buildAi2ExploreEvidence(open).predictions.twin1.model_label, "Twin1");
  assert.equal(buildAi2ExploreEvidence(open).predictions.twin2, undefined);
  const changed = buildAi2ExploreEvidence({ ...open, checked: [] });
  assert.equal(changed.twins.selection_changed, true);
  assert.deepEqual(changed.twins.executed_regions, ["예시동"]);
  assert.equal(changed.predictions.twin1, undefined);
  const unrun = buildAi2ExploreEvidence({ ...input, data: { ...data, stage2: null } });
  assert.equal(unrun.twins.twin1, undefined);
  assert.equal(unrun.twins.twin2, undefined);
});

test("upper reference categories come from that fitted model", () => {
  const primary = { coefficients: [], predict_options: { road_width_reference: "8m미만" } };
  const upper = { coefficients: [], analysis: { variables: [] },
    predict_options: { road_width_reference: "12m미만", road_width_labels: ["12m미만", "25m이상"] } };
  const value = collectAi2BuiltEvidence({ facts: {} }, { primary, comparisons: [upper] }, null, null, true, false);
  const [refit] = value.facts.screen_upper_refits;
  assert.equal(refit.reference_categories["도로조건"], "12m미만");
  assert.deepEqual(refit.category_labels["도로조건"], ["12m미만", "25m이상"]);
});

test("explains the Local baseline and paired confirmation scope without equating it to the basic regression", () => {
  const pairedStage = { ...stage2,
    inspect_pool: { ...stage2.inspect_pool, paired_local_confirm_cv_mape: 22.75,
      paired_local_confirm_eval_n: 8, confirm_eval_n: 8 },
    research: { ...stage2.research, scored_on: "anchor_common", paired_local_confirm_cv_mape: 22.75,
      paired_local_confirm_eval_n: 8, confirm_eval_n: 8 } };
  const view = buildAi2ExploreEvidence({ ...input, data: { ...data, stage2: pairedStage } });
  const { screen_twin_explore: twin, screen_local_explore: local } =
    attachAi2ExploreEvidence({ facts: { primary: { n: 86 } } }, view, "current").facts;
  assert.deepEqual(twin.comparison.map(row => row.model_label),
    ["모형 탐색 예측형 1위 (탐색 공통 적합 표본)", "Twin1 확장 모형", "Twin2 확장 표본 재탐색 모형"]);
  assert.equal(twin.comparison[0].confirm, 22.75);
  assert.equal(twin.comparison[0].scale, "linear");
  assert.equal(twin.comparison_scope.common_confirm_eval_n, 8);
  assert.match(twin.comparison_scope.local_cv_basis, /Twin1 검사 풀/);
  assert.equal(twin.basic_regression_validation.fit_n, 86);
  assert.match(twin.basic_regression_validation.basis, /기본 회귀 자체 표본/);
  assert.deepEqual(local.basic_regression_validation, twin.basic_regression_validation);

  const differentLocal = { ...pairedStage, research: { ...pairedStage.research, paired_local_confirm_cv_mape: 29 } };
  const different = buildAi2ExploreEvidence({ ...input, data: { ...data, stage2: differentLocal } });
  assert.equal(different.twins.comparison_scope.common_confirm_eval_n, undefined);
  assert.equal(different.twins.comparison[0].confirm, 22.75);
  const withoutPair = { ...pairedStage, inspect_pool: { ...pairedStage.inspect_pool, scored_on: null } };
  const standalone = buildAi2ExploreEvidence({ ...input, data: { ...data, stage2: withoutPair } });
  assert.equal(standalone.twins.comparison_scope.common_confirm_eval_n, undefined);
  assert.equal(standalone.twins.comparison_scope.local_cv_basis, "Local 탐색 자체 검증값");
  assert.equal(standalone.twins.comparison[0].search, first.metrics.cv_mape);
});
