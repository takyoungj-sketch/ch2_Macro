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

const {
  filterReviewedTransactions,
  nextSelectedTransactionId,
  toggleTransactionReview,
} = load('../src/utils/transactionReviewState.ts');
const tableSource = fs.readFileSync(
  path.resolve(__dirname, '../src/components/BuiltTransactionTable.tsx'),
  'utf8',
);
const modalSource = fs.readFileSync(
  path.resolve(__dirname, '../src/components/BuiltTransactionListModal.tsx'),
  'utf8',
);

test('행 선택은 같은 거래를 다시 누르면 해제되고 다른 거래로 이동한다', () => {
  assert.equal(nextSelectedTransactionId(null, 11), 11);
  assert.equal(nextSelectedTransactionId(11, 11), null);
  assert.equal(nextSelectedTransactionId(11, 12), 12);
});

test('검토함은 ID로 토글되고 검토 필터는 정렬·페이지 상태와 독립적으로 적용된다', () => {
  const reviewed = toggleTransactionReview(new Set(), 11);
  assert.deepEqual([...reviewed], [11]);
  assert.deepEqual(
    filterReviewedTransactions(
      [{ id: 12, price: 20 }, { id: 11, price: 10 }],
      reviewed,
      true,
    ).map((row) => row.id),
    [11],
  );
  assert.deepEqual([...toggleTransactionReview(reviewed, 11)], []);
});

test('거래표 렌더 계약은 선택·검토 색상, aria 상태와 검토 체크 열을 포함한다', () => {
  assert.match(tableSource, /aria-selected=\{selectedRowId === r\.id\}/);
  assert.match(tableSource, /onKeyDown=\{\(e\) =>/);
  assert.match(tableSource, /bg-indigo-200/);
  assert.match(tableSource, /bg-amber-50/);
  assert.match(tableSource, /aria-label=\{`거래 \$\{r\.id\} 검토함/);
  assert.match(tableSource, /<th className="[^"]*">[\s\S]*검토/);
  assert.match(tableSource, /filterReviewedTransactions\(items, reviewedRowIds, reviewedOnly\)/);
});

test('모달은 선택·검토 상태를 보관하고 닫힘 시 초기화하며 목록과 연결한다', () => {
  assert.match(modalSource, /const \[selectedRowId, setSelectedRowId\]/);
  assert.match(modalSource, /const \[reviewedRowIds, setReviewedRowIds\]/);
  assert.match(modalSource, /const \[reviewedOnly, setReviewedOnly\]/);
  assert.match(modalSource, /setSelectedRowId\(null\)/);
  assert.match(modalSource, /setReviewedRowIds\(new Set\(\)\)/);
  assert.match(modalSource, /검토한 것만 보기 · 검토/);
  assert.match(modalSource, /selectedRowId=\{selectedRowId\}/);
  assert.match(modalSource, /reviewedOnly=\{reviewedOnly\}/);
});
