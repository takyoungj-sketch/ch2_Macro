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
