const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const ts = require("typescript");

const filename = path.resolve(__dirname, "../../shared/region-picker/mapBoundary.ts");
const loaded = new Module(filename, module);
loaded.filename = filename;
loaded._compile(ts.transpileModule(fs.readFileSync(filename, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, filename);
const { mapBoundaryAddability } = loaded.exports;
const statusFilename = path.resolve(__dirname, "../../shared/region-picker/mapHubStatus.ts");
const statusLoaded = new Module(statusFilename, module);
statusLoaded.filename = statusFilename;
statusLoaded._compile(ts.transpileModule(fs.readFileSync(statusFilename, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, statusFilename);
const { isMapSetupUnavailable, shouldShowNeighborStatus } = statusLoaded.exports;

test("경계 선택 가능 속성이 true이거나 없으면 기존 추가 흐름을 유지한다", () => {
  assert.deepEqual(mapBoundaryAddability({ ch2_selectable: true, ch2_kind: "dong" }), { allowed: true });
  assert.deepEqual(mapBoundaryAddability({}), { allowed: true });
  assert.deepEqual(mapBoundaryAddability(undefined), { allowed: true });
});

test("선택 불가 읍면과 알 수 없는 코드는 분기 문구를 낸다", () => {
  assert.deepEqual(mapBoundaryAddability({ ch2_selectable: false, ch2_kind: "eupmyeon" }), {
    allowed: false,
    message: "읍·면 전체는 추가할 수 없습니다. 리를 골라 주세요.",
  });
  assert.deepEqual(mapBoundaryAddability({ ch2_selectable: false, ch2_kind: "unknown" }), {
    allowed: false,
    message: "이 지역은 분석에 쓸 수 없는 행정코드라 추가할 수 없습니다.",
  });
});

test("인접 후보 상태는 선택 한도 미만에서만 표시하고 해제 후 다시 표시한다", () => {
  const base = {
    hasSelection: true,
    upperOnly: false,
    neighborGraphReady: true,
    candidateCount: 3,
  };
  assert.equal(shouldShowNeighborStatus({ ...base, withinSelectionLimit: true }), true);
  assert.equal(shouldShowNeighborStatus({ ...base, withinSelectionLimit: false }), false);
  assert.equal(shouldShowNeighborStatus({ ...base, withinSelectionLimit: true }), true);
  assert.equal(shouldShowNeighborStatus({ ...base, candidateCount: 0, withinSelectionLimit: true }), false);
});

test("지도 설정 안내는 대기 중 숨기고 false 또는 최종 오류에서 표시한다", () => {
  assert.equal(isMapSetupUnavailable("", undefined, false), false);
  assert.equal(isMapSetupUnavailable("", true, false), false);
  assert.equal(isMapSetupUnavailable("", false, false), true);
  assert.equal(isMapSetupUnavailable("", undefined, true), true);
  assert.equal(isMapSetupUnavailable("client-key", undefined, true), false);
});
