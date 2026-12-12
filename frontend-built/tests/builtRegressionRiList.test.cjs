// IMP-017: 다른 시군구에서 추가한 리를 회귀 요청 ri_list에 합치기 · 지역 더미 옵션 조건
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

const { regressionRiList, regionDummyOption } = load("../src/utils/builtRegressionRiList.ts");

const WOL = { eup: "강내면", ri: "월곡리" };
const TAP = { eup: "강내면", ri: "탑연리" };
const unit = (over) => ({
  code: "4311231021", level: "beopjungri", name: "척산리", addr1: "충청북도", addr2: "청주시",
  eup: "남이면", crossParent: true, ...over,
});
const local = (p) => ({ code: "x", level: "beopjungri", name: p.ri, addr1: "충청북도", addr2: "청주시", eup: p.eup, crossParent: false });

test("(a) 교차 단위가 없으면 같은 배열을 그대로 돌려준다", () => {
  const ri = [WOL];
  assert.equal(regressionRiList(ri, [local(WOL)], "beopjungri"), ri);
  assert.equal(regressionRiList(ri, [], "beopjungri"), ri);
  const empty = [];
  assert.equal(regressionRiList(empty, [], undefined), empty);
});

test("(b) 교차 리 1개 → 2곳, riList 먼저, 중복은 한 번만", () => {
  const ri = [WOL];
  const out = regressionRiList(ri, [local(WOL), unit()], "beopjungri");
  assert.deepEqual(out, [WOL, { eup: "남이면", ri: "척산리" }]);
  assert.notEqual(out, ri);
  assert.deepEqual(ri, [WOL], "입력은 바뀌지 않는다");
  const twice = regressionRiList(ri, [unit(), unit({ code: "other" })], "beopjungri");
  assert.equal(twice.length, 2);
  // 교차 단위가 이미 riList에 있는 이름이면 더하지 않는다(같은 배열)
  const same = [WOL, { eup: "남이면", ri: "척산리" }];
  assert.equal(regressionRiList(same, [unit()], "beopjungri"), same);
});

test("(c) 읍면동 레벨이면 교차 리처럼 보이는 단위가 있어도 변화 없다", () => {
  const ri = [];
  assert.equal(regressionRiList(ri, [unit()], "eupmyeondong"), ri);
  assert.equal(regressionRiList(ri, [unit({ level: "eupmyeondong", eup: undefined, name: "남이면" })], "eupmyeondong"), ri);
  assert.equal(regressionRiList(ri, [unit()], undefined), ri);
});

test("(d) eup 없는 교차 단위·이름 없는 단위는 건너뛴다", () => {
  const ri = [WOL];
  assert.equal(regressionRiList(ri, [unit({ eup: undefined })], "beopjungri"), ri);
  assert.equal(regressionRiList(ri, [unit({ eup: "  " })], "beopjungri"), ri);
  assert.equal(regressionRiList(ri, [unit({ name: "" })], "beopjungri"), ri);
  const out = regressionRiList(ri, [unit({ eup: undefined }), unit({ code: "c2", name: "신흥리", eup: "남이면" })], "beopjungri");
  assert.deepEqual(out, [WOL, { eup: "남이면", ri: "신흥리" }]);
});

test("(e) 지역 더미 옵션: 같은 시군구 2곳 / 교차 포함 2곳 / 1곳", () => {
  // 리 — 같은 시군구 2곳(월곡리+탑연리): 지금과 같게 법정리
  const two = [WOL, TAP];
  assert.equal(regionDummyOption([], regressionRiList(two, [local(WOL), local(TAP)], "beopjungri"), [], "beopjungri"), "ri");
  // 리 — 월곡리 1곳: 옵션 없음(지금과 같음)
  assert.equal(regionDummyOption(["강내면"], regressionRiList([WOL], [local(WOL)], "beopjungri"), [], "beopjungri"), null);
  // 리 — 월곡리 + 교차 척산리: 합친 2곳 → 법정리
  const merged = regressionRiList([WOL], [local(WOL), unit()], "beopjungri");
  assert.equal(regionDummyOption(["강내면"], merged, [local(WOL), unit()], "beopjungri"), "ri");
  // 읍면동 — 같은 시군구 2곳: leafList 2 → 지역
  assert.equal(regionDummyOption(["강내면", "옥산면"], [], [], "eupmyeondong"), "leaf");
  // 읍면동 — 강내면 1곳: 없음
  assert.equal(regionDummyOption(["강내면"], [], [], "eupmyeondong"), null);
  // 읍면동 — 강내면 + 교차 남이면: 합쳐 2곳 → 지역
  const cross = unit({ level: "eupmyeondong", eup: undefined, name: "남이면", code: "43112310" });
  assert.equal(regionDummyOption(["강내면"], [], [cross], "eupmyeondong"), "leaf");
  // 예전 조건과 같은 입력(교차 없음)은 같은 답: leafList>=2 → leaf, 아니면 null
  assert.equal(regionDummyOption(["a", "b", "c"], [], [], undefined), "leaf");
  assert.equal(regionDummyOption([], [], [], undefined), null);
});
