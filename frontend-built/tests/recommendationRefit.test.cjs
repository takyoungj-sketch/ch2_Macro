const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

const file = path.resolve(__dirname, "../src/utils/recommendationRefit.ts");
const loaded = new Module(file, module);
loaded._compile(ts.transpileModule(fs.readFileSync(file, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, file);
const { recommendationRefitBody } = loaded.exports;

const original = {
  region_codes: ["30140101", "30140102"],
  window_years: 3,
  as_of_month: "2026-10",
  include_partial: false,
  exclude_outliers_iqr: true,
};
const local = {
  vars: { gross_area: true },
  scale: "loglog",
  label: "Local",
  sampleLockBlocks: ["gross_area", "building_age"],
};

test("Twin1 uses final fit codes and keeps the recommendation filters", () => {
  const pool = {
    candidate_id: "twin_selected",
    region_codes: [...original.region_codes, "44131101"],
    sample_lock_blocks: ["gross_area", "region_leaf"],
    pool_refit: { admin_level: "eupmyeondong", region_column: "addr3", model_signature: "twin1" },
  };
  const body = recommendationRefitBody(original, {
    ...local,
    vars: { gross_area: true, region_leaf_dummy: true },
    pool,
  });
  assert.deepEqual(body.region_codes, pool.region_codes);
  assert.ok(!body.region_codes.includes("43111109"));
  assert.equal(body.exclude_outliers_iqr, original.exclude_outliers_iqr);
  assert.equal(body.as_of_month, original.as_of_month);
  assert.equal(body.window_years, original.window_years);
  assert.equal(body.include_partial, original.include_partial);
  assert.deepEqual(body.variables, { gross_area: true, region_leaf_dummy: true });
  assert.deepEqual(body.sample_lock_blocks, pool.sample_lock_blocks);
  assert.deepEqual(body.pool_refit, pool.pool_refit);
});

test("Local retains only its original region codes and its own sample lock", () => {
  const body = recommendationRefitBody(original, local);
  assert.deepEqual(body.region_codes, original.region_codes);
  assert.deepEqual(body.sample_lock_blocks, local.sampleLockBlocks);
  assert.equal(body.pool_refit, undefined);
});

test("Twin2 uses the research result's codes, model and sample lock", () => {
  const pool = {
    candidate_id: "twin_research",
    region_codes: [...original.region_codes, "43111103"],
    blocks: ["gross_area"],
    sample_lock_blocks: ["gross_area", "land_area"],
    pool_refit: { admin_level: "eupmyeondong", model_signature: "twin2" },
  };
  const body = recommendationRefitBody(original, { ...local, scale: "linear", pool });
  assert.deepEqual(body.region_codes, pool.region_codes);
  assert.deepEqual(body.sample_lock_blocks, pool.sample_lock_blocks);
  assert.equal(body.pool_refit.model_signature, "twin2");
  assert.equal(body.response_scale, "linear");
});
