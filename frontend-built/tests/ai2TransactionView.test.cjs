const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");
const previous = require.extensions[".ts"];
require.extensions[".ts"] = (m, f) => m._compile(ts.transpileModule(fs.readFileSync(f, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, f);
const { buildAi2TransactionView } =
  require(path.resolve(__dirname, "../../shared/ai2-screen/transactionEvidence.ts"));
const similarity = require(path.resolve(__dirname, "../src/utils/similarity.ts"));
if (previous) require.extensions[".ts"] = previous;
else delete require.extensions[".ts"];

const { buildSimilarityRequest, initialSimilarityState, similarityReducer, similaritySnapshot } = similarity;
const ROAD = "가상누출로12길";
const SEARCH = "검색어ZQX";
const rows = [{ id: 987654301, land_area: 100, gross_area: 200, road_name: ROAD, lot_number: "산77-9" },
  { id: 987654302, land_area: 120, gross_area: 220, road_name: "다른길" }];

function draftState() {
  let state = initialSimilarityState("list-a");
  for (const [key, value] of [["land_area", "110"], ["zone_type", "일반상업"], ["road_name", ROAD]]) {
    state = similarityReducer(state, { type: "draft", key, value });
  }
  return state;
}

function done() {
  let state = draftState();
  const body = buildSimilarityRequest(state.draft, rows, state.filters, state.weights);
  state = similarityReducer(state, { type: "request", seq: 5 });
  const result = {
    variables_used: ["land_area", "zone", "road_name"], weights_applied: { land_area: .3333, zone: .3333, road_name: .3334 },
    weights_requested: {}, weights_ignored: [], weights_customized: false,
    filters_applied: { same_zone: { requested: false, applied: false, reason: "user_off" } },
    counts: { normal: 2, low_coverage: 0, excluded: 0, unlinked_candidates: 0 },
    items: [{ id: 987654301, group: "normal", similarity: 91, coverage: 1, reasons: [], distances: { land_area: .09, road_name: 0 },
      age: 3, age_from_ledger: false },
    { id: 987654302, group: "normal", similarity: 60, coverage: 1, reasons: [], distances: { land_area: .2, road_name: 1 },
      age: null, age_from_ledger: false }],
    calculation_snapshot: similaritySnapshot(body),
  };
  return similarityReducer(state, { type: "success", seq: 5, result });
}

function view(state, extra = {}) {
  const current = buildSimilarityRequest(state.draft, [], state.filters, state.weights);
  return buildAi2TransactionView({
    total: 90, loaded: 90, truncated: false, currentIds: new Set(rows.map((row) => row.id)),
    listIdentity: state.listIdentity, selectedRowId: 987654301, reviewedRowIds: new Set([987654302]),
    reviewedOnly: false, minScore: null, similarity: state,
    current: { subject: current.subject, filters: current.filters, weights: current.weights ?? {} }, ...extra,
  });
}

test("completed similarity sends ids, scores and road-name presence only", () => {
  const sent = view(done());
  assert.equal(sent.similarity.status, "done");
  assert.deepEqual(sent.similarity.items.map((item) => [item.id, item.similarity]), [[987654301, 91], [987654302, 60]]);
  assert.equal(sent.similarity.subject.road_name_input, true);
  assert.equal(sent.similarity.subject.land_area, 110);
  assert.deepEqual(sent.reviewed_ids, [987654302]);
  const text = JSON.stringify(sent);
  for (const secret of [ROAD, "다른길", "산77-9", SEARCH, "calculation_snapshot", "draft", "rows_hash", "lot_number"]) {
    assert.equal(text.includes(secret), false, secret);
  }
});

test("status is not_calculated, calculating, failed, stale by subject, weights, filters and list", () => {
  assert.deepEqual(view(initialSimilarityState("a")).similarity, { status: "not_calculated", stale_reasons: [] });
  assert.equal(view(similarityReducer(draftState(), { type: "request", seq: 1 })).similarity.status, "calculating");
  const failed = similarityReducer(similarityReducer(draftState(), { type: "request", seq: 2 }),
    { type: "failure", seq: 2, message: "x" });
  assert.equal(view(failed).similarity.status, "failed");
  assert.equal(view(failed).similarity.items, undefined);
  const cases = [
    [{ type: "draft", key: "land_area", value: "130" }, ["subject"]],
    [{ type: "weight", key: "land_area", value: 2 }, ["weights"]],
    [{ type: "filter", key: "same_zone", value: true }, ["filters"]],
  ];
  for (const [action, reasons] of cases) {
    const stale = view(similarityReducer(done(), action)).similarity;
    assert.equal(stale.status, "stale");
    assert.deepEqual(stale.stale_reasons, reasons);
    assert.equal(stale.items, undefined);
  }
  const listChanged = view(similarityReducer(done(), { type: "listChanged", identity: "list-b" })).similarity;
  assert.deepEqual(listChanged, { status: "stale", stale_reasons: ["list"] });
  const reset = view(similarityReducer(done(), { type: "reset", identity: "list-b" })).similarity;
  assert.equal(reset.status, "not_calculated");
});

test("selection, review-only view and score floor are carried without similarity", () => {
  const sent = view(initialSimilarityState("a"), { selectedRowId: null, reviewedOnly: true, minScore: 60,
    total: 7200, loaded: 5000, truncated: true });
  assert.equal(sent.selected_id, null);
  assert.equal(sent.reviewed_only, true);
  assert.equal(sent.min_score, 60);
  assert.deepEqual([sent.list_total, sent.list_loaded, sent.list_truncated], [7200, 5000, true]);
});

test("modal publishes null when closed and the AI2 button sends the view", () => {
  const modal = fs.readFileSync(path.resolve(__dirname, "../src/components/BuiltTransactionListModal.tsx"), "utf8");
  assert.match(modal, /if \(!open \|\| !txQ\.data\) \{\s*onAi2ViewChange\(null\);/);
  assert.match(modal, /useEffect\(\(\) => \(\) => onAi2ViewChange\?\.\(null\), \[onAi2ViewChange\]\);/);
  const button = fs.readFileSync(path.resolve(__dirname, "../../shared/ai2-screen/Ai2ScreenButton.tsx"), "utf8");
  assert.match(button, /if \(transactionView\) \{\s*\/\/[^\n]*\n\s*body\.append\("transaction_view", new Blob\(\[JSON\.stringify\(transactionView\)\], \{ type: "application\/json" \}\), "transaction_view\.json"\);/);
  assert.match(button, /import type \{ Ai2TransactionView \} from "\.\/transactionEvidence";/);
  const app = fs.readFileSync(path.resolve(__dirname, "../src/App.tsx"), "utf8");
  assert.match(app, /onAi2ViewChange=\{setAi2TransactionView\}/);
  assert.match(app, /transactionView=\{ai2TransactionView\}/);
});

// AI2-009 fix2: 목록이 바뀐 렌더(리듀서 반영 전·후)에서 이전 점수·대상 입력·이전 목록 선택/검토가 실리지 않는다.
test("list change publishes stale(list) and drops previous selection and review at every render step", () => {
  const newList = { currentIds: new Set([111, 112]), listIdentity: "list-b" };
  const before = done();
  assert.equal(view(before).similarity.status, "done");
  const steps = [
    ["first render, reducer not yet updated", before],
    ["after listChanged", similarityReducer(before, { type: "listChanged", identity: "list-b" })],
  ];
  for (const [name, state] of steps) {
    const sent = view(state, newList);
    assert.deepEqual(sent.similarity, { status: "stale", stale_reasons: ["list"] }, name);
    assert.equal(sent.selected_id, null, name);
    assert.deepEqual(sent.reviewed_ids, [], name);
    assert.equal(sent.selected_outside_list, true, name);
    assert.equal(sent.reviewed_outside_list_count, 1, name);
    const text = JSON.stringify(sent);
    for (const old of ["987654301", "987654302", "\"land_area\":110", "\"similarity\":91"]) {
      assert.equal(text.includes(old), false, `${name}: ${old}`);
    }
  }
  // 처음 열 때(이전 결과 없음) identity만 다르면 미계산.
  assert.deepEqual(view(initialSimilarityState(""), newList).similarity, { status: "not_calculated", stale_reasons: [] });
  // 같은 목록이면 선택·검토 그대로, 바깥 건수 0.
  const same = view(before);
  assert.equal(same.selected_id, 987654301);
  assert.deepEqual([same.selected_outside_list, same.reviewed_outside_list_count], [false, 0]);
});

test("modal passes current ids and list identity to the view builder", () => {
  const modal = fs.readFileSync(path.resolve(__dirname, "../src/components/BuiltTransactionListModal.tsx"), "utf8");
  assert.match(modal, /currentIds: new Set\(items\.map\(\(row\) => row\.id\)\),\s*listIdentity,/);
});
