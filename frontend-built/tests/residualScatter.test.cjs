const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');
const ts = require('typescript');

function load(relative) {
  const filename = path.resolve(__dirname, relative);
  const compiled = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const result = new Module(filename, module);
  result.filename = filename;
  result._compile(compiled, filename);
  return result.exports;
}

const { residualScatterModel } = load('../src/utils/residualScatter.ts');

test('금액대별 오차 점과 ±100% 라벨을 두고 높이는 280px를 넘지 않는다', () => {
  const points = Array.from({ length: 20 }, (_, i) => ({ x: 1000 + i * 100, y: i < 18 ? 20 : 400 }));
  const model = residualScatterModel(points);
  assert.ok(model);
  assert.equal(model.marks.length, 20);
  assert.equal(model.clippedCount, 2);
  assert.ok(model.marks.some((mark) => mark.clipped));
  assert.deepEqual(model.yTicks, [-100, 0, 100]);
  assert.equal(model.xTicks.length, 5);
  assert.ok(model.heightPx <= 280);
  assert.ok(model.heightPx >= 220);
  assert.ok(model.fontPx >= 11 && model.fontPx <= 13);
  assert.ok(model.pointPx < 8);
});
