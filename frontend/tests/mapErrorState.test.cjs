// IMP-015: 토지 지도 오류 문구 — 같은 문구를 다시 세우면 새 객체(5초 재시작 조건)
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const ts = require("typescript");

function load(relative) {
  const filename = path.resolve(__dirname, relative);
  const loaded = new Module(filename, module);
  loaded.filename = filename;
  loaded.paths = Module._nodeModulePaths(path.dirname(filename));
  loaded._compile(ts.transpileModule(fs.readFileSync(filename, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, filename);
  return loaded.exports;
}

const { MAP_ERROR_CLEAR_MS, mapErrorStateOf } = load("../src/utils/mapErrorState.ts");
const { NEIGHBOR_GATE_MESSAGES } = load("../src/utils/mapNeighborGate.ts");

test("오류 문구: 같은 문구를 다시 세우면 새 객체라 5초를 다시 센다", () => {
  const a = mapErrorStateOf("이미 선택된 지역입니다.");
  const b = mapErrorStateOf("이미 선택된 지역입니다.");
  assert.deepEqual(a, b);
  assert.notStrictEqual(a, b);
  assert.equal(MAP_ERROR_CLEAR_MS, 5000);
});

test("오류 문구: null·빈 문자열은 지움", () => {
  assert.equal(mapErrorStateOf(null), null);
  assert.equal(mapErrorStateOf(""), null);
});

test("이웃 조회 대기 문구를 끝나면 지우는 처리(prev?.text === loading)가 객체 상태에서도 맞다", () => {
  const clearIfLoading = (prev) => (prev?.text === NEIGHBOR_GATE_MESSAGES.loading ? null : prev);
  assert.equal(clearIfLoading(mapErrorStateOf(NEIGHBOR_GATE_MESSAGES.loading)), null);
  const other = mapErrorStateOf(NEIGHBOR_GATE_MESSAGES.notNeighbor);
  assert.equal(clearIfLoading(other), other);
  assert.equal(clearIfLoading(null), null);
});
