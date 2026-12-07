const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");
const { renderToStaticMarkup } = require("react-dom/server");

const filename = path.resolve(__dirname, "../../shared/ai2-screen/answerMarkdown.tsx");
const compiled = ts.transpileModule(fs.readFileSync(filename, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
const source = new Module(filename, module);
source.filename = filename;
source.paths = module.paths;
source._compile(compiled, filename);
const { renderAnswerMarkdown } = source.exports;

test("renders Markdown headers and bold cells as a table", () => {
  const markup = renderToStaticMarkup(renderAnswerMarkdown("| 사례 | 금액 |\n| --- | --- |\n| **거래** | 35억 |"));
  assert.match(markup, /<table\b/);
  assert.match(markup, /<th [^>]*>금액<\/th>/);
  assert.match(markup, /<td [^>]*><strong>거래<\/strong><\/td>/);
});

test("keeps a malformed table as text", () => {
  const input = "| 사례 | 금액 |\n| --- | --- |\n| 거래 |";
  const markup = renderToStaticMarkup(renderAnswerMarkdown(input));
  assert.doesNotMatch(markup, /<table\b/);
  for (const line of input.split("\n")) assert.ok(markup.includes(line));
});

test("preserves answer text and applies UTF-16 spans inside table cells", () => {
  const answer = "📊\r\n| 사례 | 금액 |\r\n|---|---|\r\n| 거래 | **3억 5,636만원** · 99 |";
  const red = "3억 5,636만원";
  const start = answer.indexOf(red);
  const orange = answer.indexOf("99");
  const markup = renderToStaticMarkup(renderAnswerMarkdown(answer, [
    { start, end: start + red.length, kind: "row_mismatch", detail: "40번 금액 356,364만원" },
    { start: orange, end: orange + 2, kind: "unsupported" },
  ]));
  assert.match(markup, /<strong><span class="[^"]*decoration-red-600[^"]*" title="40번 금액 356,364만원">3억 5,636만원<\/span><\/strong>/);
  assert.match(markup, /<span class="[^"]*decoration-orange-500[^"]*"[^>]*>99<\/span>/);
});

test("renders Markdown headings through level six and keeps inline hashes", () => {
  const markup = renderToStaticMarkup(renderAnswerMarkdown(
    "#### 제목 #3\n##### 두 번째\n###### 세 번째\n본문 #3",
  ));
  assert.equal(markup,
    '<p class="font-semibold">제목 #3</p><p class="font-semibold">두 번째</p>' +
    '<p class="font-semibold">세 번째</p><p>본문 #3</p>');
});
