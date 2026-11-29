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

const { conflictDetail, RERUN_REGRESSION_HINT } = load('../src/utils/regressionConflict.ts');
const detail = "분석 자료 또는 실제 모형이 변경되었습니다. 회귀를 다시 실행한 뒤 추정값을 계산하세요.";

test('409는 서버 detail을 쓰고 다시 실행 안내를 붙인다', () => {
  assert.equal(conflictDetail({ response: { status: 409, data: { detail } } }), detail);
  assert.match(RERUN_REGRESSION_HINT, /모형 탐색을 다시 실행/);
});

test('409가 아닌 오류는 문구를 바꾸지 않는다', () => {
  assert.equal(conflictDetail({ response: { status: 400, data: { detail: "다른 오류" } } }), null);
  assert.equal(conflictDetail({ message: "Request failed with status code 500" }), null);
});
