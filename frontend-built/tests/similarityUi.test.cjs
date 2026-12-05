const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

function load(relative) {
  const filename = path.resolve(__dirname, relative);
  const compiled = ts.transpileModule(fs.readFileSync(filename, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const result = new Module(filename, module);
  result.filename = filename;
  result._compile(compiled, filename);
  return result.exports;
}

const similarity = load("../src/utils/similarity.ts");

test("요청 본문은 DTO 14필드만 보내고 금액·추가 필드를 보내지 않는다", () => {
  const body = similarity.buildSimilarityRequest(
    {
      ...similarity.EMPTY_SIMILARITY_DRAFT,
      land_area: "100.4",
      assessed_land_price: "1,234.9",
      structure_group: "RC",
    },
    [{
      id: 7,
      price: 999,
      gross_area: 800,
      land_area: 100,
      assessed_land_price: 1234,
      building_age: 10,
      match_tier: "A",
      extra: "must not pass",
    }],
    similarity.DEFAULT_SIMILARITY_FILTERS,
    { ...similarity.DEFAULT_SIMILARITY_WEIGHTS, land_price: 2, use: 2 },
  );
  assert.deepEqual(body.subject, {
    land_area: 100.4,
    gross_area: null,
    assessed_land_price: 1234,
    age: null,
    zone_type: null,
    road_width_label: null,
    road_name: null,
    building_use: null,
    structure_group: "RC",
  });
  assert.deepEqual(Object.keys(body.rows[0]).sort(), [
    "approve_year", "assessed_land_price", "building_age", "building_use",
    "contract_year", "gross_area", "id", "is_partial_ownership", "land_area",
    "match_tier", "road_name", "road_width_label", "structure_group", "zone_type",
  ].sort());
  assert.equal("price" in body.rows[0], false);
  assert.deepEqual(body.weights, { land_price: 2 });
  assert.deepEqual(body.filters, similarity.DEFAULT_SIMILARITY_FILTERS);
});

test("선택 행 채우기는 구조 코드와 서버 연식 보강 규칙을 사용한다", () => {
  const filled = similarity.fillDraftFromRow({
    id: 1,
    structure_group: "철콘",
    building_age: null,
    approve_year: 2010,
    contract_year: 2020,
    assessed_land_price: 12.9,
  });
  assert.equal(filled.structure_group, "");
  assert.equal(filled.age, "10");
  assert.equal(filled.assessed_land_price, "12");
  assert.equal(similarity.similarityAge({ building_age: 0, approve_year: 1990, contract_year: 2020 }).value, 0);
});

test("reducer는 입력 변경·늦은 응답·목록 변경·초기화를 분리한다", () => {
  let state = similarity.initialSimilarityState("a");
  state = similarity.similarityReducer(state, { type: "request", seq: 1 });
  state = similarity.similarityReducer(state, {
    type: "success",
    seq: 1,
    result: { variables_used: [], items: [], counts: { normal: 0, low_coverage: 0, excluded: 0, unlinked_candidates: 0 }, weights_customized: false },
  });
  state = similarity.similarityReducer(state, { type: "draft", key: "age", value: "0" });
  assert.match(state.staleMessage, /다시 계산/);
  const before = state.result;
  state = similarity.similarityReducer(state, { type: "success", seq: 0, result: null });
  assert.equal(state.result, before);
  state = similarity.similarityReducer(state, { type: "listChanged", identity: "b" });
  assert.equal(state.result, null);
  assert.equal(state.draft.age, "0");
  state = similarity.similarityReducer(state, { type: "reset", identity: "" });
  assert.equal(state.draft.age, "");
});

test("422 loc를 대상 필드·비중·일반 오류로 나눈다", () => {
  const errors = similarity.errorMapFromResponse({
    response: {
      data: {
        detail: [
          { loc: ["body", "subject", "age"], msg: "연식 오류" },
          { loc: ["body", "weights", "age"], msg: "비중 오류" },
          { loc: ["body", "rows"], msg: "목록 오류" },
        ],
      },
    },
  });
  assert.equal(errors.subject.age, "연식 오류");
  assert.equal(errors.weights.age, "비중 오류");
  assert.match(errors.general, /목록 오류/);
});
