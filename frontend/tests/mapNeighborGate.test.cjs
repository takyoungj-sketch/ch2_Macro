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

const { neighborGateState, neighborAddDecision, canonAdminCode, mixParam } = load("../src/utils/mapNeighborGate.ts");
const { shouldShowNeighborStatus } = load("../../shared/region-picker/mapHubStatus.ts");

const DONG = "4311312200";
const RI = "4311331034";

test("이웃 조회 상태 4종", () => {
  assert.equal(neighborGateState({ data: undefined, isError: false }), "loading");
  assert.equal(neighborGateState({ data: undefined, isError: true }), "error");
  assert.equal(neighborGateState({ data: { graph_ready: false }, isError: false }), "out_of_range");
  assert.equal(neighborGateState({ data: { graph_ready: true }, isError: false }), "ready");
  // 같은 선택의 응답이 있으면 뒤의 재조회 실패로 막지 않는다
  assert.equal(neighborGateState({ data: { graph_ready: true }, isError: true }), "ready");
});

test("상태별 추가 가능 여부와 문구", () => {
  for (const isNeighbor of [true, false]) {
    assert.deepEqual(neighborAddDecision("loading", isNeighbor), {
      allowed: false,
      message: "인접 지역을 확인하는 중입니다.",
    });
    assert.deepEqual(neighborAddDecision("error", isNeighbor), {
      allowed: false,
      message: "인접 지역을 확인하지 못했습니다. 잠시 뒤 다시 시도해 주세요.",
    });
    assert.deepEqual(neighborAddDecision("out_of_range", isNeighbor), {
      allowed: false,
      message: "이 지역은 지도에서 인접 지역을 추가할 수 없습니다. 검색으로 추가해 주세요.",
    });
  }
  assert.deepEqual(neighborAddDecision("ready", true), { allowed: true });
  assert.deepEqual(neighborAddDecision("ready", false), {
    allowed: false,
    message: "맞닿은 지역만 추가할 수 있습니다.",
  });
});

test("법정동·리 레벨의 동 코드는 10자리를 유지한다", () => {
  assert.equal(canonAdminCode("beopjungri", DONG), DONG);
  assert.equal(canonAdminCode("beopjungri", RI), RI);
  assert.equal(canonAdminCode("eupmyeondong", DONG), DONG.slice(0, 8));
  assert.equal(canonAdminCode("eupmyeondong", "43113122"), "43113122");
});

test("혼합 파라미터는 법정동·리 레벨에만 붙는다", () => {
  assert.deepEqual(mixParam("beopjungri"), { mix: "1" });
  for (const level of ["sido", "sigungu", "eupmyeondong"]) assert.deepEqual(mixParam(level), {});
});

test("인접 후보 안내는 준비 상태·후보 있음·한도 미만에서만", () => {
  const base = { hasSelection: true, upperOnly: false, candidateCount: 6, withinSelectionLimit: true };
  assert.equal(shouldShowNeighborStatus({ ...base, neighborGraphReady: true }), true);
  assert.equal(shouldShowNeighborStatus({ ...base, neighborGraphReady: false }), false);
  assert.equal(shouldShowNeighborStatus({ ...base, neighborGraphReady: true, withinSelectionLimit: false }), false);
});
