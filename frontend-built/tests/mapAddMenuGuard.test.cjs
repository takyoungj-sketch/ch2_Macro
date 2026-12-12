// IMP-015: 추가 메뉴 경합(확인 때 재판정) · 인접 수 중복 계산 · 오류 문구 5초 재시작 조건
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

function load(relative) {
  const file = path.resolve(__dirname, relative);
  const loaded = new Module(file, module);
  loaded.filename = file;
  loaded.paths = Module._nodeModulePaths(path.dirname(file));
  loaded._compile(ts.transpileModule(fs.readFileSync(file, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, file);
  return loaded.exports;
}

const {
  addMenuConfirmDecision, adjacencyBlockMessage, selectionBlockMessage, countAdjacentRegions, ALREADY_SELECTED_MESSAGE,
} = load("../src/utils/mapAddMenuGuard.ts");
const { canonAdminCode } = load("../src/utils/mapRegionScope.ts");
const { MAP_ERROR_CLEAR_MS, mapErrorStateOf } = load("../src/utils/mapErrorState.ts");

const MAX = 3;
const NOT_ADJACENT = "맞닿은 지역만 추가할 수 있습니다.";
const WOLGOK = "4311331034"; // 월곡리(선택됨)
const GUAM = "4311231032"; // 구암리(선택으로 바뀐 뒤)
const SUUI = "4311312300"; // 수의동(메뉴 대상)

/** 복합 허브 `confirmAddRegion`과 같은 순서: 범위 비교 → 이미 선택·상한 → 인접. */
function confirm({ opened, now, selected, count, graphReady, neighbors, fallback = true, spy }) {
  return addMenuConfirmDecision(opened, now, [
    () => selectionBlockMessage({ already: selected.has(opened.code), count, max: MAX }),
    () => adjacencyBlockMessage({
      graphReady,
      inGraph: neighbors.has(opened.code),
      fallbackAdjacent: () => { if (spy) spy.n += 1; return fallback; },
      graphMessage: NOT_ADJACENT,
      fallbackMessage: NOT_ADJACENT,
    }),
  ]);
}
const opened = { selectionKey: WOLGOK, level: "beopjungri", code: SUUI };
const base = { opened, now: { selectionKey: WOLGOK, level: "beopjungri" }, selected: new Set([WOLGOK]), count: 1, graphReady: true, neighbors: new Set([SUUI]) };

test("(a) 선택이나 레벨이 연 시점과 다르면 추가하지 않고 메뉴만 닫는다(문구 없음)", () => {
  assert.deepEqual(confirm({ ...base, now: { selectionKey: GUAM, level: "beopjungri" } }), { action: "close" });
  assert.deepEqual(confirm({ ...base, now: { selectionKey: WOLGOK, level: "eupmyeondong" } }), { action: "close" });
  assert.deepEqual(confirm({ ...base, now: { selectionKey: WOLGOK, level: null } }), { action: "close" });
  // 다른 막힘 사유가 있어도 범위 불일치가 먼저 — 문구가 뜨지 않는다
  assert.deepEqual(
    confirm({ ...base, now: { selectionKey: GUAM, level: "beopjungri" }, selected: new Set([SUUI]), neighbors: new Set() }),
    { action: "close" },
  );
});

test("(b) 같은 키에서 지금 이미 선택됨 · 상한 · 비이웃이면 추가하지 않고 메뉴를 열 때와 같은 문구", () => {
  assert.deepEqual(confirm({ ...base, selected: new Set([WOLGOK, SUUI]) }), { action: "block", message: ALREADY_SELECTED_MESSAGE });
  assert.equal(ALREADY_SELECTED_MESSAGE, "이미 선택된 지역입니다.");
  assert.deepEqual(confirm({ ...base, count: MAX }), { action: "block", message: `선택 지역은 최대 ${MAX}개까지입니다.` });
  assert.deepEqual(confirm({ ...base, neighbors: new Set([GUAM]) }), { action: "block", message: NOT_ADJACENT });
});

test("(b) 확인 순서: 이미 선택됨 → 상한 → 인접", () => {
  const all = { ...base, selected: new Set([SUUI]), count: MAX, neighbors: new Set() };
  assert.equal(confirm(all).message, ALREADY_SELECTED_MESSAGE);
  assert.equal(confirm({ ...all, selected: new Set() }).message, `선택 지역은 최대 ${MAX}개까지입니다.`);
  assert.equal(confirm({ ...all, selected: new Set(), count: 1 }).message, NOT_ADJACENT);
});

test("(b) 그래프를 못 쓰면 메뉴를 열 때와 같은 대체 판정(도형 맞닿음)을 쓴다 — 그래프가 있으면 부르지 않는다", () => {
  const spy = { n: 0 };
  assert.deepEqual(confirm({ ...base, spy }), { action: "add" });
  assert.equal(spy.n, 0);
  assert.deepEqual(confirm({ ...base, graphReady: false, neighbors: new Set(), fallback: false, spy }), { action: "block", message: NOT_ADJACENT });
  assert.equal(spy.n, 1);
  assert.deepEqual(confirm({ ...base, graphReady: false, neighbors: new Set(), fallback: true, spy }), { action: "add" });
});

test("(c) 정상이면 추가한다", () => {
  assert.deepEqual(confirm(base), { action: "add" });
  assert.deepEqual(confirm({ ...base, count: MAX - 1 }), { action: "add" });
});

test("T4 인접 수: 같은 지역의 10자리·8자리가 섞여도 지역 수로 센다", () => {
  const dong = ["4311312200", "43113122", "4311312300", "43113123", "4311312300"];
  assert.equal(countAdjacentRegions("eupmyeondong", dong, canonAdminCode), 2);
  // 원래 모양과 canon 모양을 둘 다 넣는 포함 판정용 집합은 옛 화면 수가 됐다 — 지역 수(2)보다 크다
  const legacy = new Set();
  for (const c of dong) { legacy.add(canonAdminCode("eupmyeondong", c)); legacy.add(c); }
  assert.ok(legacy.size > 2);
  assert.equal(countAdjacentRegions("beopjungri", ["4311331034", "4311331034", "4311312300"], canonAdminCode), 2);
  assert.equal(countAdjacentRegions("eupmyeondong", [], canonAdminCode), 0);
  assert.equal(countAdjacentRegions("eupmyeondong", undefined, canonAdminCode), 0);
});

test("T5 오류 문구: 같은 문구를 다시 세우면 새 객체(5초 재시작 조건), null·빈 문자열은 지움", () => {
  const a = mapErrorStateOf("이미 선택된 지역입니다.");
  const b = mapErrorStateOf("이미 선택된 지역입니다.");
  assert.deepEqual(a, b);
  assert.notStrictEqual(a, b);
  assert.equal(mapErrorStateOf(null), null);
  assert.equal(mapErrorStateOf(""), null);
  assert.equal(MAP_ERROR_CLEAR_MS, 5000);
});
