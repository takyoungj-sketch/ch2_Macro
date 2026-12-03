const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");

require.extensions[".ts"] = function compileTypeScript(mod, filename) {
  const source = fs.readFileSync(filename, "utf8");
  const output = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
    },
  }).outputText;
  mod._compile(output, filename);
};

const { buildBuiltRegressionContext } = require("../src/api/aiContext.ts");

test("복합 회귀 게시는 서버가 읽는 키만 남긴다", () => {
  const posted = buildBuiltRegressionContext({
    response_scale: "log",
    include_partial: false,
    partial_tx_count: 7,
    transaction_id: "TX-999",
    primary: {
      n: 80,
      cv_mape: 14,
      confirm_cv_mape: 16.2,
      scope_label: "서원구",
      missing_treatment_label: "범주 결측 거래 3건 제외",
      n_excluded_missing: 3,
      dropped_design_columns: [{ name: "zone_미상", reason: "all_zero", detail: "용도지역 미상 제외" }],
      predict_options: { continuous: [{ name: "gross_area", label: "연면적", min: 20, max: 400 }], zone_reference: "제2종일반주거" },
      sample: { funnel: [{ label: "조회 거래", n: 120, reasons: [{ code: "missing_age", label: "연식 결측", n: 30 }] }] },
      residuals: { points: [{ x: 1, transaction_id: "PT-1" }], influential: [{ transaction_id: "INF-1" }] },
      analysis: { metrics: [{ role: "selection_validation", validation: { status: "available", requested_folds: 4, completed_folds: 4, failures: [{ fold: 1, code: "x", reason: "실패" }] } }] },
      coefficients: [{ name: "gross_area", estimate: 0.01, p_value: 0.04, transaction_id: "COEF-TX" }],
    },
    analysis_scope: {
      region_addrs: ["청주시 서원구 비밀로 1"],
      sample_filters: { exclude_outliers_iqr: true, outlier_iqr_multiplier: 1.5, zone_types: ["비밀"] },
      exclude_direct_trades: true,
      direct_tx_excluded: 4,
    },
    comparisons: [{ scope_label: "청주시", residuals: { influential: [{ transaction_id: "CMP-1" }] } }],
    correlations: [{ label: "연면적", variable: "gross_area", pearson_r: 0.2, points: [{ transaction_id: "CORR-1" }] }],
  }, { regionLabel: "서원구", assetType: "commercial" });
  const body = JSON.stringify(posted.facts);
  for (const hidden of ["TX-999", "PT-1", "INF-1", "COEF-TX", "CMP-1", "CORR-1", "비밀로", "points", "influential"]) {
    assert.equal(body.includes(hidden), false, hidden);
  }
  assert.equal(posted.facts.primary.n, 80);
  assert.equal(posted.facts.primary.residuals, undefined);
  assert.equal(posted.facts.analysis_scope.sample_filters.exclude_outliers_iqr, true);
  assert.equal(posted.facts.analysis_scope.region_addrs, undefined);
  assert.equal(posted.facts.primary.sample.funnel[0].reasons[0].code, undefined);
  assert.equal(posted.facts.primary.sample.funnel[0].reasons[0].label, "연식 결측");
  assert.equal(posted.facts.comparisons[0].residuals, undefined);
  assert.equal(posted.facts.comparisons[0].scope_label, "청주시");
  assert.equal(posted.facts.correlations[0].points, undefined);
});
