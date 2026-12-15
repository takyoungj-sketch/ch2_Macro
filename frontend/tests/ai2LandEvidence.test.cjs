// AI2-012 토지 매트릭스: 서버 조회 조건, 상태 글, 버튼 문구.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");
const react = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

const shared = path.resolve(__dirname, "../../shared/ai2-screen");
const src = path.resolve(__dirname, "../src");

function load(filename, stubs = {}) {
  const mod = new Module(filename, module);
  mod.filename = filename;
  mod.paths = module.paths;
  const nativeRequire = mod.require.bind(mod);
  mod.require = (id) => stubs[id] ?? nativeRequire(id);
  const { outputText } = ts.transpileModule(
    fs.readFileSync(filename, "utf8").replace("import.meta.env.VITE_API_TOKEN", "undefined"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } },
  );
  mod._compile(outputText, filename);
  return mod.exports;
}

const land = load(path.join(shared, "landEvidence.ts"));

/** useState 자리 순서: enabled, open, question, images, answer, error, busy */
function renderButton(props, { enabled = true, answer = null, question = "질문" } = {}) {
  const state = [enabled, true, question, [], answer, "", false];
  const button = load(path.join(shared, "Ai2ScreenButton.tsx"), {
    react: { ...react, useState: () => [state.shift(), () => {}], useEffect: () => {}, useRef: () => ({}) },
    "./answerMarkdown": { renderAnswerMarkdown: (value) => value },
  }).default;
  return renderToStaticMarkup(react.createElement(button, { queryScope: {}, ...props }));
}

const landProps = {
  intro: land.AI2_LAND_INTRO,
  placeholder: land.AI2_LAND_PLACEHOLDER,
  evidenceStatus: land.ai2LandEvidenceStatus,
  showRowTable: false,
  emptyNotice: land.AI2_LAND_EMPTY,
};

test("basic scope uses response values and the route the screen called", () => {
  const grouped = { window_years: 7, as_of_month: "2026-11-01", matrix_mode: "group", row_axis: "zone_group" };
  assert.deepEqual(land.ai2LandBasicScope(grouped, { level: "city", code: "43110" }, ["4311110100", "4311110200"]), {
    kind: "basic", route: "upper", level: "city", region_codes: ["43110"],
    window_years: 7, as_of_month: "2026-11-01", matrix_mode: "group", row_axis: "zone_group",
  });
  // 용도지역 축이면 응답에 row_axis 키가 없다.
  const plain = { window_years: 5, as_of_month: "2026-11-01", matrix_mode: "category" };
  const single = land.ai2LandBasicScope(plain, null, ["4311110100"]);
  assert.equal(single.route, "single");
  assert.equal(single.row_axis, "zone");
  assert.equal("level" in single, false);
  const bulk = land.ai2LandBasicScope(plain, null, ["4311110100", "4311110200"]);
  assert.equal(bulk.route, "bulk");
  assert.deepEqual(bulk.region_codes, ["4311110100", "4311110200"]);
});

test("filtered scope sends the executed request with region codes once", () => {
  const executed = {
    region_selections: [{ scope_type: "beopjungri", code: "4311110100" }],
    region_codes: ["4311110100"], years: [2025], exclude_partial: true, exclude_outlier: true,
    outlier_iqr_multiplier: 1.5, matrix_mode: "group", row_axis: "zone_group",
  };
  const scope = land.ai2LandFilteredScope(executed);
  const { region_selections: _dropped, ...rest } = executed;
  assert.deepEqual(scope, { kind: "filtered", request: rest });
  assert.equal(JSON.stringify(scope).split("4311110100").length - 1, 1);
  assert.ok(executed.region_selections);
});

test("land button shows land text, cell status and no transaction table", () => {
  const answer = {
    answer: "답",
    evidence: {
      images: { count: 1 },
      blocks: [{ name: "matrix_cells", count: 232 }, { name: "comparison", status: "mismatch" }],
    },
    verification: { status: "warning", checked_numbers: 3, unsupported_numbers: ["9"] },
  };
  const markup = renderButton({ ...landProps, context: {} }, { answer });
  assert.ok(markup.includes(land.AI2_LAND_INTRO));
  assert.ok(markup.includes(
    "[근거 상태] 매트릭스 셀 232개(서버 재계산) · 화면 대조 불일치 · 이미지 1장 · 근거 일치 3개 · 근거 밖 1개 · 검증 warning",
  ));
  assert.equal(/대조표|거래 행|복합/.test(markup), false);
});

test("land button waits for a result; hidden when the status gate fails", () => {
  const waiting = renderButton({ ...landProps, context: null });
  assert.ok(waiting.includes(land.AI2_LAND_EMPTY));
  assert.match(waiting, /<button[^>]*disabled=""[^>]*>묻기/);
  const ready = renderButton({ ...landProps, context: {} });
  assert.equal(ready.includes(land.AI2_LAND_EMPTY), false);
  assert.equal(/disabled=""/.test(ready), false);
  assert.equal(renderButton({ ...landProps, context: {} }, { enabled: false }), "");
});

test("default button text stays the built screen text", () => {
  const answer = { answer: "답", evidence: { transactions: { sent: 2, total: 5, screen_query: 5, fit: 4 } }, verification: {} };
  const markup = renderButton({ context: null }, { answer });
  assert.ok(markup.includes("복합 회귀 화면의 서버 근거와 거래 행을 사용합니다. 이미지는 저장하지 않습니다."));
  assert.ok(markup.includes("이상해 보이는 거래가 있어?"));
  assert.ok(markup.includes(
    "[근거 상태] 거래 행 2/5건 · 화면 조회 5건 · 적합 4건 · 이미지 0장 · 근거 일치 0개 · 대조표 거래 0건 · 근거 밖 0개 · 검증 unknown",
  ));
  assert.ok(markup.includes("대조표에 표시할 거래가 없습니다."));
  assert.equal(/disabled=""/.test(markup), false);
});

test("panels publish the shown result and clear it when it goes away", () => {
  const read = (name) => fs.readFileSync(path.join(src, "components", name), "utf8");
  const basic = read("FreeStatsPanel.tsx");
  const filtered = read("PaidAnalysisPanel.tsx");
  for (const text of [basic, filtered]) assert.ok(text.includes("return () => setAi2LandEvidence(null);"));
  assert.match(basic, /if \(!statsShown \|\| !data\) return;/);
  assert.match(filtered, /if \(status !== "success" \|\| !result \|\| !aiFilteredContext\) return;/);
  const app = fs.readFileSync(path.join(src, "App.tsx"), "utf8");
  assert.match(app, /const aiSlot = entitled && !narrow \? \(\s*<Ai2HeaderSlot[\s\S]*?<Ai2ScreenButton/);
});
