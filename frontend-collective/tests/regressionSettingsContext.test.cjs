const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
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

const { buildCollectiveRegressionContext, buildCommercialRegressionContext } = require("../src/api/aiContext.ts");

test("집합 회귀 게시는 서버가 읽는 키만 남긴다", () => {
  const posted = buildCollectiveRegressionContext({
    n: 100,
    cv_mape: 12.5,
    model_type: "log",
    building_key: "BLD-1",
    transaction_id: "TX-999",
    display_name: "가락마을6단지",
    missing_treatment_label: "미상 범주 유지",
    n_excluded_missing: 59,
    excluded_variables: [{ variable: "dong_unknown", label: "동 미상", reason_code: "single", message: "한 가지 값", column: "dong" }],
    predict_options: { exclusive_area: { name: "exclusive_area", min: 40, max: 120 }, dongs: ["101동"] },
    analysis: {
      conditions: { exclude_outliers_iqr: true, outlier_iqr_multiplier: 3, variables: { floor: true } },
      sample_steps: [{ label: "조회 조건에 맞는 입력 거래", n: 180, excluded: 0 }],
      metrics: [{ role: "selection_validation", value: 12.5, validation: { status: "partial", requested_folds: 4, completed_folds: 3, failures: [{ fold: 2, code: "fit_failure", reason: "실패" }] } }],
    },
    coefficients: [{ name: "const", label: "절편", coef: 1, p: 0.01, transaction_id: "COEF-TX" }],
    residuals: { points: [{ transaction_id: "PT-1" }], influential: [{ transaction_id: "INF-1" }] },
  }, { regionLabel: "세종", assetType: "apt", cohort: true });
  const body = JSON.stringify(posted.facts);
  for (const hidden of ["TX-999", "BLD-1", "PT-1", "INF-1", "COEF-TX", "101동", "dong_unknown", "points", "influential", "cohort"]) {
    assert.equal(body.includes(hidden), false, hidden);
  }
  assert.equal(posted.facts.n, 100);
  assert.equal(posted.facts.analysis.conditions.exclude_outliers_iqr, true);
  assert.equal(posted.facts.analysis.conditions.variables, undefined);
  assert.equal(posted.facts.predict_options.exclusive_area.min, 40);
  assert.equal(posted.facts.predict_options.dongs, undefined);
  assert.equal(posted.facts.excluded_variables[0].variable, undefined);
  assert.equal(posted.facts.excluded_variables[0].label, "동 미상");
  assert.equal(posted.facts.display_name, "가락마을6단지");
  assert.equal(posted.panel, "BuildingRegressionPanel");
  assert.equal(posted.facts.model_comparison, undefined);
});

test("상업 클러스터 게시는 서버가 읽는 키만 남긴다", () => {
  const posted = buildCommercialRegressionContext({
    n: 40,
    cv_mape: 9,
    model_type: "linear",
    cluster_key: "CL-1",
    display_label: "중앙로",
    transaction_id: "TX-999",
    analysis: {
      conditions: { exclude_outliers_iqr: false, outlier_iqr_multiplier: 3, variables: { gross_area: true } },
      sample_steps: [{ label: "조회 조건에 맞는 입력 거래", n: 449 }],
      metrics: [{ role: "selection_validation", validation: { status: "unavailable", requested_folds: 5, completed_folds: 0 } }],
    },
    model_comparison: {
      recommended: "linear",
      metric_basis: "insample",
      linear: {
        model_type: "linear",
        cv_mape: 9,
        cv_method: "random_kfold",
        cv_diagnostics: {
          status: "unavailable",
          method: "random_kfold",
          requested_folds: 5,
          completed_folds: 0,
          failures: [{ fold: 1, code: "fit_failure", reason: "실패", transaction_id: "TX-999", points: [{ y: 1 }] }],
        },
      },
    },
    residuals: { points: [{ transaction_id: "PT-1" }], influential: [{ transaction_id: "INF-1" }] },
    coefficients: [{ name: "const", label: "절편", coef: 1, p: 0.2, effect_plain: "기준" }],
  }, { regionLabel: "청주", assetType: "collective_shop", cohort: true });
  const body = JSON.stringify(posted.facts);
  for (const hidden of ["TX-999", "CL-1", "PT-1", "INF-1", "points", "influential", "cohort", "중앙로", "display_label"]) {
    assert.equal(body.includes(hidden), false, hidden);
  }
  assert.equal(posted.panel, "CommercialRegressionPanel");
  assert.equal(posted.facts.analysis.conditions.exclude_outliers_iqr, false);
  assert.equal(posted.facts.analysis.conditions.variables, undefined);
  assert.equal(posted.facts.model_comparison.linear.cv_diagnostics.status, "unavailable");
  assert.equal(posted.facts.model_comparison.linear.cv_diagnostics.requested_folds, 5);
  assert.equal(posted.facts.model_comparison.linear.cv_diagnostics.failures[0].reason, "실패");
  assert.equal(posted.facts.model_comparison.linear.cv_diagnostics.failures[0].transaction_id, undefined);
  assert.equal(posted.facts.coefficients[0].effect_plain, "기준");
});
