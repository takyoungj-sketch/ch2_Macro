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
  state = similarity.similarityReducer(state, { type: "listChanged", identity: "loading" });
  assert.match(state.staleMessage, /거래목록이 바뀌었습니다/);
  assert.equal(state.listChangePending, true);
  state = similarity.similarityReducer(state, { type: "request", seq: 2 });
  assert.equal(state.listChangePending, false);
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

test("기본 필수조건은 지분거래 제외만 켜고 입력 범위는 서버 계약과 같다", () => {
  assert.deepEqual(similarity.DEFAULT_SIMILARITY_FILTERS, {
    same_zone: false,
    land_ratio: false,
    gross_ratio: false,
    exclude_partial: true,
  });
  const invalid = similarity.validateSimilarityDraft({
    ...similarity.EMPTY_SIMILARITY_DRAFT,
    land_area: "0",
    gross_area: "10000001",
    assessed_land_price: "abc",
    age: "-1",
  });
  assert.equal(Object.keys(invalid).length, 4);
  assert.equal(similarity.validateSimilarityDraft({
    ...similarity.EMPTY_SIMILARITY_DRAFT,
    age: "0",
  }).age, undefined);
});

test("후보 14필드 해시는 같은 ID의 속성 변경을 감지하고 계산 스냅샷을 고정한다", () => {
  const rows = [{ id: 1, land_area: 100, price: 99 }];
  const request = similarity.buildSimilarityRequest(
    { ...similarity.EMPTY_SIMILARITY_DRAFT, land_area: "100" },
    rows,
    similarity.DEFAULT_SIMILARITY_FILTERS,
    similarity.DEFAULT_SIMILARITY_WEIGHTS,
  );
  const changedRows = [{ ...rows[0], land_area: 101 }];
  assert.notEqual(similarity.hashSimilarityRows(rows), similarity.hashSimilarityRows(changedRows));
  const snapshot = similarity.similaritySnapshot(request);
  assert.deepEqual(snapshot.subject, request.subject);
  assert.deepEqual(snapshot.filters, request.filters);
  assert.deepEqual(snapshot.weights, request.weights);
  assert.equal(typeof snapshot.rows_hash, "string");
});

test("적용 비중은 SIM-003의 10,000 단위 잔여 배분과 일치한다", () => {
  const subject = {
    ...similarity.EMPTY_SIMILARITY_DRAFT,
    land_area: "180",
    gross_area: "300",
    structure_group: "RC",
  };
  const applied = similarity.normalizeSimilarityWeights(
    similarity.subjectFromDraft(subject),
    { ...similarity.DEFAULT_SIMILARITY_WEIGHTS, land_area: 2, gross_area: 2, structure: 0.5 },
  );
  assert.deepEqual(applied, { land_area: 0.4445, gross_area: 0.4444, structure: 0.1111 });
});

test("범주 스냅샷과 구조 표시명을 요약한다", () => {
  assert.match(similarity.similaritySubjectSummary({
    zone_type: "일반상업지역",
    road_width_label: "12m미만",
    building_use: "제1종근린생활",
    structure_group: "RC",
    road_name: "테스트로",
  }), /용도지역 일반상업지역.*구조 철콘.*도로명 테스트로/);
});
