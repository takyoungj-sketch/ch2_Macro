// LREG-001 칸 안 용도지역·지목 구분: 표시 조건·요청 본문·구성 문구·칸 전환 초기화.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

const src = path.resolve(__dirname, "../src");
function load(filename) {
  const mod = new Module(filename, module);
  mod.filename = filename;
  mod.paths = module.paths;
  mod.require = (id) => (id.startsWith(".") ? load(path.resolve(path.dirname(filename), `${id}.ts`)) : require(id));
  mod._compile(
    ts.transpileModule(fs.readFileSync(filename, "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText,
    filename,
  );
  return mod.exports;
}
const cat = load(path.join(src, "components/LandRegressionCategory.ts"));
const flags = (over) =>
  cat.availableCategoryFlags({
    rowAxis: "zone_group", matrixMode: "group", landCategory: "농경지",
    zoneComposition: { 농림: 601, 보관: 120 }, ...over,
  });

test("용도지역 구분은 용도군 칸에 용도지역이 2개 이상일 때만 보인다", () => {
  assert.deepEqual(flags({ matrixMode: "category", landCategory: "전" }), ["zone_type_fe"]);
  for (const zoneComposition of [null, {}, { 농림: 10 }, { 농림: 10, 보관: 0 }, { 농림: 10, 미지정: 7 }]) {
    assert.deepEqual(flags({ matrixMode: "category", zoneComposition }), []);
  }
  assert.deepEqual(flags({ rowAxis: "zone", matrixMode: "category" }), []);
});

test("지목 구분은 정의상 지목이 2개 이상인 지목군에서만 보인다", () => {
  const jimok = (landCategory, matrixMode = "group") => flags({ rowAxis: "zone", landCategory, matrixMode });
  for (const group of ["농경지", "개발지", "기반시설", "수면", "특수용도"]) {
    assert.deepEqual(jimok(group), ["land_category_fe"], group);
  }
  for (const group of ["산림지", "기타"]) assert.deepEqual(jimok(group), [], group);
  assert.deepEqual(jimok("전", "category"), []);
});

test("보이면서 켜진 구분만 요청에 싣고 false 키는 만들지 않는다", () => {
  const vars = { area_sqm: true };
  const on = cat.DEFAULT_CATEGORY_CHOICE;
  assert.deepEqual(cat.withCategoryFlags(vars, flags({}), on), {
    area_sqm: true, zone_type_fe: true, land_category_fe: true,
  });
  assert.deepEqual(cat.withCategoryFlags(vars, [], on), vars);
  assert.deepEqual(cat.withCategoryFlags(vars, flags({}), { ...on, zone_type_fe: false }), {
    area_sqm: true, land_category_fe: true,
  });
});

test("구성 한 줄은 켠 변수만 건수 많은 순으로 적는다", () => {
  const one = { category_counts: { 용도지역: { 보녹: 58, 농림: 1601, 보관: 120 } }, reference_categories: { 용도지역: "농림" } };
  assert.equal(cat.formatCategoryComposition(one), "칸 안 구성: 농림 1,601 · 보관 120 · 보녹 58 (기준: 농림)");
  const both = {
    category_counts: { ...one.category_counts, 지목: { 답: 9 } },
    reference_categories: one.reference_categories,
  };
  assert.equal(
    cat.formatCategoryComposition(both),
    "칸 안 구성: 용도지역 농림 1,601 · 보관 120 · 보녹 58 (기준: 농림) / 지목 답 9",
  );
  assert.equal(cat.formatCategoryComposition({ reference_categories: {} }), "");
});

test("칸·모드가 바뀌거나 모달을 새로 열면 선택을 기본값으로 되돌린다", () => {
  const modal = fs.readFileSync(path.join(src, "components/PaidMatrixYearlyModal.tsx"), "utf8");
  assert.match(
    modal,
    /setCategoryChoice\(DEFAULT_CATEGORY_CHOICE\);\s*\}, \[open, zoneType, landCategory, matrixMode, rowAxis\]\);/,
  );
});
