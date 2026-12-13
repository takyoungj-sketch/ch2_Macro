const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");

const file = path.resolve(__dirname, "../src/utils/sampleSummary.ts");
const loaded = new Module(file, module);
loaded._compile(ts.transpileModule(fs.readFileSync(file, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, file);
const { sampleSummaryLine } = loaded.exports;

function sample(nPool, missing) {
  const nFit = nPool - missing;
  return {
    n_pool: nPool,
    n_fit: nFit,
    funnel: [
      { code: "pool", label: "조회 거래", n: nPool, kind: "remain" },
      ...(missing ? [{ code: "drop_numeric", label: "숫자 결측 제외", n: missing, kind: "drop",
        reasons: [{ code: "age", label: "연식 결측", n: missing }] }] : []),
      { code: "fit", label: "최종 표본", n: nFit, kind: "remain" },
      { code: "age_backfill", label: "대장 보강 연식", n: 3, kind: "info" },
    ],
  };
}
const flow = (baseN, iqrRemoved) => ({ base_n: baseN, iqr_removed: iqrRemoved });

test("IQR off keeps the old line byte for byte", () => {
  const old = "조회 166건 → 제외 2건(연식 결측 2) → 최종 164건 · 대장 보강 연식 3건";
  assert.equal(sampleSummaryLine(sample(166, 2)), old);
  assert.equal(sampleSummaryLine(sample(166, 2), [], flow(166, 0)), old);
});

test("IQR that removed nothing keeps the old line", () => {
  const data = sample(166, 2);
  assert.equal(sampleSummaryLine(data, [], flow(166, 0)), sampleSummaryLine(data));
});

test("no sample flow falls back to the old line", () => {
  const data = sample(162, 2);
  const old = "조회 162건 → 제외 2건(연식 결측 2) → 최종 160건 · 대장 보강 연식 3건";
  assert.equal(sampleSummaryLine(data, [], null), old);
  assert.equal(sampleSummaryLine(data, [], undefined), old);
});

test("IQR and missing both appear and the final count is unchanged", () => {
  assert.equal(
    sampleSummaryLine(sample(162, 2), [], flow(166, 4)),
    "조회 166건 → 제외 6건(IQR 이상치 4, 연식 결측 2) → 최종 160건 · 대장 보강 연식 3건",
  );
});

test("IQR only, without missing rows", () => {
  assert.equal(
    sampleSummaryLine(sample(162, 0), [], flow(166, 4)),
    "조회 166건 → 제외 4건(IQR 이상치 4) → 최종 162건 · 대장 보강 연식 3건",
  );
});

test("a missing row outside the IQR counts once, under IQR, and the overlap is named", () => {
  // IQR 로 4건이 빠졌고 그중 1건은 연식도 없다: flow.iqr_removed 는 3, funnel 결측은 2.
  assert.equal(
    sampleSummaryLine(sample(162, 2), [], flow(166, 3)),
    "조회 166건 → 제외 6건(IQR 이상치 4(결측 겹침 1 포함), 연식 결측 2) → 최종 160건 · 대장 보강 연식 3건",
  );
});

test("the overlap explains the gap to the detail panel count", () => {
  // 검수 사례(종로구): IQR 먼저 58건, 상세 상단 51건.
  assert.equal(
    sampleSummaryLine(sample(484, 176), [], flow(542, 51)),
    "조회 542건 → 제외 234건(IQR 이상치 58(결측 겹침 7 포함), 연식 결측 176) → 최종 308건 · 대장 보강 연식 3건",
  );
});

test("IQR removals that are all missing rows still appear", () => {
  assert.equal(
    sampleSummaryLine(sample(162, 5), [], flow(165, 0)),
    "조회 165건 → 제외 8건(IQR 이상치 3(결측 겹침 3 포함), 연식 결측 5) → 최종 157건 · 대장 보강 연식 3건",
  );
});

test("thousands separators and extra parts stay in the old format", () => {
  assert.equal(
    sampleSummaryLine(sample(1200, 0), ["추가"], flow(2500, 1300)),
    "조회 2,500건 → 제외 1,300건(IQR 이상치 1,300) → 최종 1,200건 · 대장 보강 연식 3건 · 추가",
  );
});
