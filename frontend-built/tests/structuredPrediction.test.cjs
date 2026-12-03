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

const { buildStructuredPrediction, buildBuiltPredictionContext, publishedBuiltPredictionContext } = require("../src/api/aiContext.ts");
const { contentSignature } = require("../../shared/regression-ui/signature.ts");

const ALLOWED = new Set([
  "applicability", "model", "estimate", "coefficients", "fit", "validation",
  "sample", "design", "diagnostics", "unit_estimates",
]);

function regression() {
  return {
    admin_level: "eupmyeondong",
    n: 50,
    scope_label: "대소읍",
    r_squared: 0.7124,
    adj_r_squared: 0.6954,
    f_p_value: 0.0004,
    significant_count: 1,
    equation: "금액",
    coefficients: [
      { name: "const", estimate: 12.34, std_err: 0.2, t_value: 4.2, p_value: 0.0002, identifiable: true, transaction_id: "TX-999" },
      { name: "gross_area", estimate: 0.0000123, std_err: null, identifiable: true },
    ],
    vif: [{ name: "gross_area", vif: 12.2 }, { name: "land_area", vif: 3 }],
    residuals: { bias_pct: -3.2, points: [{ x: 1, y: 2, tx_id: "TX-999" }], influential: [{ transaction_id: "INF-1" }] },
    identification_warning: "일부 변수를 구분하기 어렵다",
    mape: 99,
    analysis: {
      model_signature: "fit-a",
      response_scale: "log",
      target: "price",
      target_unit: "만원",
      fit_years: [2025, 2021],
      variables: [{ name: "gross_area", state: "included" }, { name: "zone_type_dummy", state: "not_in_model" }],
      metrics: [
        { role: "training", value: 18.42 },
        { role: "selection_validation", value: 22.1, validation: { requested_folds: 4, completed_folds: 3, evaluated_n: 40, failures: [{ code: "SECRET-FOLD" }] } },
        { role: "independent_confirmation", value: null, validation: { requested_folds: 1, completed_folds: 0, reason: "마지막 연도" } },
      ],
    },
  };
}

function prediction(overrides = {}) {
  return {
    admin_level: "eupmyeondong",
    n: 50,
    y_hat: 1000.6,
    pi_lower: 800.2,
    pi_upper: 1200.8,
    ci_lower: 900.4,
    ci_upper: 1100.1,
    interval_level: 0.8,
    response_scale: "log",
    y_hat_suppressed: false,
    extrapolation_level: 0,
    warnings: [],
    verified_model_signature: "fit-a",
    price_base_year: 2025,
    trade_ids: ["TX-999"],
    input_ranges: [{ name: "gross_area", label: "연면적", value: 180.2, min: 40, max: 800, level: 0, inside: true, bound_ratio: 9 }],
    input_design_map: {
      intercept: "const",
      continuous_columns: [{ input_name: "gross_area", column: "gross_area", log_transformed: true, extra: "no" }],
      categories: [{ kind: "zone_type", entered: false, reference: "일반", coefficient_row: false }],
    },
    unit_estimates: {
      nonpositive_estimate: false,
      areas: [{ basis: "gross_area", status: "missing" }],
      values: [{ basis: "land_area", per: "m2", stat: "estimate", value: 50.04, unit: "만원/㎡", area_m2: 20 }],
    },
    ...overrides,
  };
}

test("정상 조합은 계약 키만 담고 없는 값과 금지 항목은 뺀다", () => {
  const before = regression();
  const structured = buildStructuredPrediction(before, prediction());
  assert.deepEqual(before, regression());
  assert.ok(structured);
  for (const key of Object.keys(structured)) assert.ok(ALLOWED.has(key), key);
  assert.equal(structured.model.signature, "fit-a");
  assert.equal(structured.model.dependent, "거래금액 (만원)");
  assert.equal(structured.model.transforms, undefined);
  assert.equal(structured.estimate.verified_model_signature, "fit-a");
  assert.equal(structured.estimate.y_hat, 1000.6);
  assert.equal(structured.estimate.duan_factor, undefined);
  assert.equal(structured.coefficients[0].label, "절편");
  assert.equal(structured.coefficients[0].transaction_id, undefined);
  assert.equal(structured.coefficients[1].std_err, undefined);
  assert.equal(structured.fit.r_squared, 0.7124);
  assert.equal(structured.validation.train_mape, 18.42);
  assert.equal(structured.validation.confirm_cv_mape, undefined);
  assert.equal(structured.validation.search.requested_folds, 4);
  assert.equal(structured.validation.search.failures, undefined);
  assert.equal(structured.sample.n, 50);
  assert.equal(structured.sample.n_vars, 1);
  assert.equal(structured.sample.region, "대소읍");
  assert.equal(structured.sample.period, "2021-2025");
  assert.equal(structured.sample.price_base_year, 2025);
  assert.equal(structured.applicability[0].bound_ratio, undefined);
  assert.equal(structured.design.continuous_columns[0].extra, undefined);
  assert.equal(structured.diagnostics.bias_pct, -3.2);
  assert.equal(structured.diagnostics.vif_ge_10, 1);
  assert.equal(structured.diagnostics.points, undefined);
  assert.equal(structured.unit_estimates.values[0].value, 50.04);
  assert.equal(structured.unit_estimates.nonpositive_estimate, undefined);
  const dumped = JSON.stringify(structured);
  assert.equal(dumped.includes("TX-999"), false);
  assert.equal(dumped.includes("INF-1"), false);
  assert.equal(dumped.includes("SECRET-FOLD"), false);
});

test("종속변수는 화면 한글 라벨이고 price는 출력에 없다", () => {
  const structured = buildStructuredPrediction(regression(), prediction());
  assert.equal(structured.model.dependent, "거래금액 (만원)");
  assert.equal(JSON.stringify(structured).includes('"price"'), false);
  const unknown = regression();
  unknown.analysis.target = "other_target";
  assert.equal(buildStructuredPrediction(unknown, prediction()).model.dependent, undefined);
  const land = regression();
  land.analysis.target = "unit_price";
  land.analysis.target_unit = "만원/㎡";
  assert.equal(buildStructuredPrediction(land, prediction()).model.dependent, "토지 단가 (만원/㎡)");
});

test("계수 라벨은 화면 표와 같다", () => {
  const { formatCoefName } = require("../src/utils/regressionFormat.ts");
  const fit = regression();
  fit.analysis.response_scale = "loglog";
  fit.coefficients = [
    { name: "gross_area", estimate: 1 },
    { name: "use_다가구", estimate: 1 },
    { name: "atype_factory", estimate: 1 },
  ];
  const structured = buildStructuredPrediction(fit, prediction(), "detached");
  for (const row of structured.coefficients) {
    assert.equal(row.label, formatCoefName(row.name, "detached", "loglog"));
  }
});

test("서명이 없으면 묶음을 만들지 않고 숨김 값은 지우지 않는다", () => {
  assert.equal(buildStructuredPrediction(regression(), prediction({ verified_model_signature: null })), undefined);
  const hidden = buildStructuredPrediction(regression(), prediction({
    y_hat_suppressed: true,
    extrapolation_level: 4,
    response_scale: "log",
    y_hat: 2222.2,
  }));
  assert.equal(hidden.estimate.y_hat, 2222.2);
  assert.equal(hidden.estimate.y_hat_suppressed, true);
  assert.equal(hidden.unit_estimates.values[0].value, 50.04);
});

test("서명이 달라도 프런트는 두 값을 그대로 둔다", () => {
  const structured = buildStructuredPrediction(regression(), prediction({ verified_model_signature: "fit-b" }));
  assert.equal(structured.model.signature, "fit-a");
  assert.equal(structured.estimate.verified_model_signature, "fit-b");
});

function requestSignature(regBody, intervalLevel, model = "fit-a") {
  const predictionSignature = contentSignature({
    regBody,
    inputs: { gross_area: "100" },
    model,
    level: "eupmyeondong",
  });
  return contentSignature({ predictionSignature, intervalLevel });
}

const body = { region_code: "41590", variables: { gross_area: true }, selected_twin_codes: [] };
const opts = { regionLabel: "대소읍", assetType: "commercial", regressionN: 50, adjR2: 0.6954 };

test("평면 게시는 서버가 읽는 키만 남긴다", () => {
  const junk = {
    transaction_id: "TX-999",
    residuals: { points: [{ tx_id: "PT-1", y: 2 }] },
    influential: [{ transaction_id: "INF-1" }],
    failures: [{ code: "SECRET-FOLD" }],
    explain: { summary: "설명 원문 LEAK-EXPLAIN" },
    continuous_assessments: [{ name: "gross_area", label: "연면적", value: 180, min: 40, max: 800, level: 0, bound_ratio: 9 }],
  };
  const fit = regression();
  fit.residuals.points = [{ tx_id: "PT-1" }];
  fit.residuals.influential = [{ transaction_id: "INF-1" }];
  fit.analysis.metrics[1].validation.failures = [{ code: "SECRET-FOLD" }];
  const current = requestSignature(body, 0.8);
  const posted = publishedBuiltPredictionContext(
    fit,
    { ...prediction(junk), inputSignature: current },
    current,
    opts,
  );
  const dumped = JSON.stringify(posted);
  for (const secret of ["TX-999", "PT-1", "INF-1", "SECRET-FOLD", "LEAK-EXPLAIN", "bound_ratio"]) {
    assert.equal(dumped.includes(secret), false, secret);
  }
  assert.equal(posted.facts.continuous_assessments[0].label, "연면적");
  assert.equal(posted.facts.adj_r_squared, 0.6954);
  const flat = buildBuiltPredictionContext(prediction({ ...junk, verified_model_signature: null }), {
    regionLabel: "대소읍", assetType: "commercial", regressionN: 50, adjR2: 0.6954, regression: fit,
  });
  assert.equal(flat.facts.structured, undefined);
  const nested = buildBuiltPredictionContext(prediction({
    prediction: { y_hat: 10, price_base_year: 1999, transaction_id: "NEST-TX" },
  }), { regionLabel: "대소읍", assetType: "commercial", regressionN: 50, adjR2: 0.6954 });
  assert.equal(nested.facts.prediction.y_hat, 10);
  assert.equal(nested.facts.prediction.price_base_year, undefined);
  assert.equal(nested.facts.price_base_year, 2025);
  assert.equal(flat.facts.adj_r_squared, 0.6954);
  assert.equal(JSON.stringify(flat).includes("TX-999"), false);
});

test("요청 서명이 같은 실행만 게시하고 평면 금액 반올림은 유지한다", () => {
  const current = requestSignature(body, 0.8);
  const posted = publishedBuiltPredictionContext(regression(), { ...prediction(), inputSignature: current }, current, opts);
  assert.equal(posted.facts.y_hat, 1001);
  assert.equal(posted.facts.structured.estimate.y_hat, 1000.6);
  assert.equal(posted.facts.adj_r_squared, 0.6954);
  assert.equal(posted.facts.regression_n, 50);
  const cases = [
    ["지역", requestSignature({ ...body, region_code: "41110" }, 0.8)],
    ["변수", requestSignature({ ...body, variables: { gross_area: true, land_area: true } }, 0.8)],
    ["Twin", requestSignature({ ...body, selected_twin_codes: ["11110"] }, 0.8)],
    ["예측구간 수준", requestSignature(body, 0.95)],
    ["회귀 재실행", requestSignature(body, 0.8, "fit-b")],
    ["역순 응답", requestSignature(body, 0.8, "fit-b")],
  ];
  for (const [name, signature] of cases) {
    const late = publishedBuiltPredictionContext(
      { ...regression(), analysis: { ...regression().analysis, model_signature: "fit-b" } },
      { ...prediction(), inputSignature: current },
      signature,
      opts,
    );
    assert.equal(late, null, name);
  }
});
