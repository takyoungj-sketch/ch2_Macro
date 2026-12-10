// IMP-016 용도군 행 축: 버튼 4개·요청 본문·초기화 동작.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

const src = path.resolve(__dirname, "../src");
const code = "4377025626";

function setup() {
  const calls = [];
  const api = {
    fetchFreeStatsBulk: async () => { throw new Error("Unexpected bulk lookup"); },
    runPaidAnalysis: async (request) => {
      calls.push(request);
      const echo = structuredClone(request);
      // 서버는 기본 행 축(zone)을 되돌림에 남기지 않는다.
      if (echo.row_axis !== "zone_group") delete echo.row_axis;
      return { request: echo };
    },
  };
  const loaded = new Map();
  function load(filename) {
    if (loaded.has(filename)) return loaded.get(filename).exports;
    const mod = new Module(filename, module);
    mod.filename = filename;
    mod.paths = module.paths;
    loaded.set(filename, mod);
    const nativeRequire = mod.require.bind(mod);
    mod.require = (id) => {
      if (id === "./api/client") return api;
      if (id === "@ch2/region-picker") {
        return load(path.resolve(src, "../../shared/region-picker/legalDongWithoutRi.ts"));
      }
      if (id.startsWith(".")) return load(path.resolve(path.dirname(filename), id + ".ts"));
      return nativeRequire(id);
    };
    mod._compile(ts.transpileModule(fs.readFileSync(filename, "utf8"), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
    }).outputText, filename);
    return mod.exports;
  }
  const { useAppStore } = load(path.join(src, "store.ts"));
  const { buildPaidMatrixCellRequest } = load(path.join(src, "utils/paidAnalysisPayload.ts"));
  const jimok = load(path.join(src, "constants/jimokGroup.ts"));
  return { state: useAppStore.getState, calls, buildPaidMatrixCellRequest, jimok };
}

test("매트릭스 버튼은 4개, 기존 두 개가 앞에 같은 이름으로 남는다", () => {
  const { jimok } = setup();
  assert.deepEqual(
    jimok.MATRIX_VIEW_OPTIONS.map((o) => [o.rowAxis, o.mode, o.label]),
    [
      ["zone", "category", "용도 × 지목"],
      ["zone", "group", "용도 × 지목군"],
      ["zone_group", "category", "용도군 × 지목"],
      ["zone_group", "group", "용도군 × 지목군"],
    ],
  );
  assert.equal(jimok.MATRIX_VIEW_OPTIONS[0].label, jimok.MATRIX_MODE_LABEL.category);
  assert.equal(jimok.MATRIX_VIEW_OPTIONS[1].label, jimok.MATRIX_MODE_LABEL.group);
  assert.equal(jimok.normalizeRowAxis(undefined), "zone");
  assert.equal(jimok.normalizeRowAxis("zone_group"), "zone_group");
  assert.equal(jimok.normalizeRowAxis("x"), "zone");
});

test("기본 행 축이면 필터 분석 요청 본문에 row_axis 키가 없다", async () => {
  const { state, calls } = setup();
  state().kickPaidBasicStatsAnalysis();
  state().commitStatsDisplayScope(code);
  await state().runPaidFilteredAnalysis([code]);
  assert.equal(Object.prototype.hasOwnProperty.call(calls[0], "row_axis"), false);
  assert.equal("row_axis" in JSON.parse(JSON.stringify(calls[0])), false);
});

test("용도군을 고르면 요청과 칸 상세 요청이 row_axis 를 싣는다", async () => {
  const { state, calls, buildPaidMatrixCellRequest } = setup();
  state().kickPaidBasicStatsAnalysis();
  state().commitStatsDisplayScope(code);
  state().setPaidRequest({ matrix_mode: "group", row_axis: "zone_group" });
  await state().runPaidFilteredAnalysis([code]);
  assert.equal(calls[0].row_axis, "zone_group");
  assert.equal(calls[0].matrix_mode, "group");
  const cell = buildPaidMatrixCellRequest(state().paidAnalysisResult.request, "농림·보전", "농경지");
  assert.equal(cell.row_axis, "zone_group");
  assert.equal(cell.zone_type, "농림·보전");
});

test("필터 초기화는 matrix_mode 처럼 행 축을 유지한다", () => {
  const { state } = setup();
  state().setPaidRequest({ matrix_mode: "group", row_axis: "zone_group", exclude_outlier: true });
  state().resetPaidFilters();
  assert.equal(state().paidRequest.row_axis, "zone_group");
  assert.equal(state().paidRequest.matrix_mode, "group");
  assert.equal(state().paidRequest.exclude_outlier, false);
  state().setPaidRequest({ matrix_mode: "category", row_axis: undefined });
  state().resetPaidFilters();
  assert.equal("row_axis" in state().paidRequest, false);
});

test("지목군 범례 상수는 db/037 매핑의 약칭과 같다", () => {
  const { jimok } = setup();
  const sql = fs.readFileSync(path.resolve(__dirname, "../../db/037_land_jimok_group_map.sql"), "utf8");
  const rows = [...sql.matchAll(/\(\s*'([^']+)',\s*'([^']+)',\s*'([^']+)',\s*'([^']+)',\s*\d+\s*\)/g)];
  assert.ok(rows.length >= 40);
  const members = {};
  const seen = new Set();
  const labels = {};
  for (const [, key, jimokLabel, code, groupLabel] of rows) {
    labels[code] = groupLabel;
    if (seen.has(jimokLabel)) continue;
    seen.add(jimokLabel);
    (members[code] ??= []).push(key);
  }
  assert.deepEqual(members, jimok.JIMOK_GROUP_MEMBERS);
  for (const [code, label] of Object.entries(labels)) {
    assert.equal(jimok.JIMOK_GROUP_ORDER.find((g) => g.code === code)?.label, label);
  }
});

test("범례는 군 축마다 한 줄이고 용도군 내용은 응답 zone_groups 에서 온다", () => {
  const { jimok } = setup();
  const zoneGroups = [
    { key: "residential", label: "주거", zones: ["1전", "준주"] },
    { key: "other", label: "기타", zones: ["기타"] },
  ];
  const zoneLine = "용도군 — 주거: 1전·준주 / 기타: 그 밖";
  assert.deepEqual(jimok.buildMatrixGroupLegend(null, "지목"), []);
  assert.deepEqual(jimok.buildMatrixGroupLegend(zoneGroups, "지목"), [zoneLine]);
  const jimokOnly = jimok.buildMatrixGroupLegend(null, "지목군");
  assert.equal(jimokOnly.length, 1);
  assert.ok(jimokOnly[0].startsWith("지목군 — 농경지: 전·답·과·양·목 / 산림지: 임 / "));
  assert.ok(jimokOnly[0].endsWith(" / 기타: 그 밖"));
  assert.deepEqual(jimok.buildMatrixGroupLegend(zoneGroups, "지목군"), [zoneLine, ...jimokOnly]);
});
