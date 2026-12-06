const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const ts = require("typescript");

const filename = require.resolve("../src/utils/builtTxDisplay.ts");
const tableSource = fs.readFileSync(require.resolve("../src/components/BuiltTransactionTable.tsx"), "utf8");
const compiled = ts.transpileModule(fs.readFileSync(filename, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const loaded = new Module(filename, module);
loaded.filename = filename;
loaded._compile(compiled, filename);
const display = loaded.exports;

const recovered = { id: 1, lot_number: "1**", recovered_lot: "산123-45" };
const recoveredWithoutOriginal = { id: 2, lot_number: null, recovered_lot: "45-6" };
const originalOnly = { id: 3, lot_number: "7**", recovered_lot: null };

test("복원 지번은 표시값과 추정·원자료 문구를 갖는다", () => {
  assert.deepEqual(display.builtTxLotDisplay(recovered), {
    text: "산123-45",
    recovered: true,
    title: "건축물대장 결합으로 복원한 지번입니다(추정). 신고 원자료: 1**",
  });
  assert.equal(display.builtTxLotDisplay(recoveredWithoutOriginal).title.endsWith("원자료: 없음"), true);
});

test("복원 지번이 없으면 원자료를 그대로 표시한다", () => {
  assert.deepEqual(display.builtTxLotDisplay(originalOnly), {
    text: "7**",
    recovered: false,
    title: "7**",
  });
  assert.equal("7**".includes("추"), false);
});

test("원자료 가림 별표는 복원 표시 요소로 오인하지 않는다", () => {
  assert.equal(Boolean(originalOnly.recovered_lot?.trim()), false);
  assert.equal("7**".includes("*"), true);
  assert.equal("7**".includes("추"), false);
  assert.equal(display.builtTxLotDisplay(originalOnly).recovered, false);
  assert.equal(display.builtTxLotDisplay(recovered).recovered, true);
  assert.match(tableSource, /lot\.recovered && \(\s*<sup[\s\S]*data-lot-recovered/);
  assert.equal((tableSource.match(/data-lot-recovered/g) ?? []).length, 1);
});

test("지번 정렬값은 표시값이고 검색은 복원·원자료 모두 일치한다", () => {
  assert.equal(display.builtTxSortValue(recovered, "lot"), "산123-45");
  assert.equal(display.builtTxLotMatches(recovered, "123-45"), true);
  assert.equal(display.builtTxLotMatches(recovered, "1**"), true);
  assert.equal(display.builtTxLotMatches(originalOnly, "7**"), true);
  assert.equal(display.builtTxLotMatches(recovered, "없는지번"), false);
});

test("범례는 현재 페이지의 복원 지번 유무로만 표시한다", () => {
  assert.equal(display.builtTxHasRecoveredLot([]), false);
  assert.equal(display.builtTxHasRecoveredLot([originalOnly]), false);
  assert.equal(display.builtTxHasRecoveredLot([recovered]), true);
  assert.equal(display.builtTxHasRecoveredLot([originalOnly, recovered]), true);
});
