const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const ts = require("typescript");

const filename = path.resolve(__dirname, "../src/utils/mapViewport.ts");
const loaded = new Module(filename, module);
loaded.filename = filename;
loaded._compile(ts.transpileModule(fs.readFileSync(filename, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, filename);
const { MAX_VIEWPORT_SPAN_DEG, bboxForScope, isViewportTooWide, viewportScopeKey } = loaded.exports;

const box = (width, height, west = 127.4, south = 36.5) =>
  `${west},${south},${west + width},${south + height}`;

test("선택 키는 레벨과 코드로 갈리고, 선택이 없으면 빈 값이다", () => {
  assert.equal(viewportScopeKey("beopjungri", ["4311110200"]), "beopjungri|4311110200");
  assert.notEqual(viewportScopeKey("beopjungri", ["A"]), viewportScopeKey("eupmyeondong", ["A"]));
  assert.notEqual(viewportScopeKey("beopjungri", ["A"]), viewportScopeKey("beopjungri", ["A", "B"]));
  assert.equal(viewportScopeKey(null, ["A"]), "");
  assert.equal(viewportScopeKey("sido", []), "");
});

test("지금 선택에서 잡은 범위만 쓰고, 이전 선택의 범위는 쓰지 않는다", () => {
  const viewport = { key: "beopjungri|A", bbox: "1,2,3,4" };
  assert.equal(bboxForScope(viewport, "beopjungri|A"), "1,2,3,4");
  assert.equal(bboxForScope(viewport, "beopjungri|B"), null);
  assert.equal(bboxForScope(viewport, "beopjungri|A|B"), null);
  assert.equal(bboxForScope(null, "beopjungri|A"), null);
  assert.equal(bboxForScope({ key: "", bbox: "1,2,3,4" }, ""), null);
});

test("레벨별 한도는 동·리와 읍면동 0.2도, 시군구와 시도 0.4도다", () => {
  assert.deepEqual(MAX_VIEWPORT_SPAN_DEG, { beopjungri: 0.2, eupmyeondong: 0.2, sigungu: 0.4, sido: 0.4 });
});

test("한도 바로 아래와 같은 값은 요청하고, 바로 위는 막는다", () => {
  for (const [level, limit] of Object.entries(MAX_VIEWPORT_SPAN_DEG)) {
    assert.equal(isViewportTooWide(level, box(limit - 0.001, 0.01)), false, level);
    assert.equal(isViewportTooWide(level, box(limit, 0.01)), false, level);
    assert.equal(isViewportTooWide(level, box(limit + 0.001, 0.01)), true, level);
  }
});

test("폭과 높이 중 큰 값으로 판정하고, 전국 화면과 읽을 수 없는 값은 막는다", () => {
  assert.equal(isViewportTooWide("beopjungri", box(0.05, 0.21)), true);
  assert.equal(isViewportTooWide("beopjungri", box(0.21, 0.05)), true);
  assert.equal(isViewportTooWide("sido", box(6.625, 2.638, 124.5, 34.9)), true);
  assert.equal(isViewportTooWide("beopjungri", ""), true);
  assert.equal(isViewportTooWide("beopjungri", "a,b,c,d"), true);
});
