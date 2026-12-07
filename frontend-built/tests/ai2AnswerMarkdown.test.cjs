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


test("renders bracket and dollar formulas with aligned lines and readable operators", () => {
  const answer = String.raw`#### 수식
\[\begin{aligned}
\widehat{\text{거래금액}} ={}& -1{,}055{,}648.79 \\
 & + \ln(\text{면적}) \cdot \mathbf{1}(A) + D_{\text{구조}}
\end{aligned}\]
$$
Y=2
$$
본문 \(R^2=0.818\) 및 **$I(B)$**, 그리고 유료 $5 또는 $10.`;
  const markup = renderToStaticMarkup(renderAnswerMarkdown(answer));
  assert.equal((markup.match(/overflow-x-auto/g) ?? []).length, 2);
  assert.match(markup, /거래금액\(추정\) = -1,055,648\.79\s*\+ ln\(면적\) · 1\(A\) \+ D\(구조\)/);
  assert.match(markup, /Y=2/);
  assert.match(markup, /<span class="font-mono">R²=0\.818<\/span>/);
  assert.match(markup, /<strong><span class="font-mono">I\(B\)<\/span><\/strong>/);
  assert.match(markup, /유료 \$5 또는 \$10/);
  assert.doesNotMatch(markup, /\\(?:widehat|text|begin)/);
});

test("keeps unknown math commands and preserves code and unmatched delimiters", () => {
  const answer = "코드 " + String.fromCharCode(96) + "$x$" + String.fromCharCode(96) +
    String.raw`와 \(\mystery{x}\), 그리고 \[미완성`;
  const markup = renderToStaticMarkup(renderAnswerMarkdown(answer));
  assert.match(markup, /<code>\$x\$<\/code>/);
  assert.match(markup, /\\mystery\{x\}/);
  assert.match(markup, /\\\[미완성/);
});

test("uses original UTF-16 number spans after formatting math", () => {
  const answer = "📊\r\n" + String.raw`\[\widehat{\text{Y}} = -1{,}055{,}648.79 + 2\]`;
  const raw = "-1{,}055{,}648.79";
  const start = answer.indexOf(raw);
  const markup = renderToStaticMarkup(renderAnswerMarkdown(answer, [
    { start, end: start + raw.length, kind: "unsupported" },
  ]));
  assert.match(markup, /Y\(추정\) = <span[^>]*decoration-orange-500[^>]*>-1,055,648\.79<\/span> \+ 2/);
});

test("evidence status and table count the same comparison rows", () => {
  const react = require("react");
  const componentPath = path.resolve(__dirname, "../../shared/ai2-screen/Ai2ScreenButton.tsx");
  const { outputText } = ts.transpileModule(
    fs.readFileSync(componentPath, "utf8").replace('import.meta.env.VITE_API_TOKEN', 'undefined'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } },
  );
  const instance = new Module(componentPath, module);
  instance.paths = module.paths;
  let state;
  const defaultRequire = instance.require.bind(instance);
  instance.require = (name) => {
    if (name === "react") return {
      ...react, useState: () => [state.shift(), () => {}], useEffect: () => {}, useRef: () => ({}),
    };
    if (name === "./answerMarkdown") return source.exports;
    return defaultRequire(name);
  };
  instance._compile(outputText, componentPath);
  for (const row_lookup of [{}, { 40: { contract_date: "2026-01-01" } }]) {
    state = [true, true, "금액?", [], { answer: "금액", verification: { transaction_matches: 2 }, row_lookup }, "", false];
    const markup = renderToStaticMarkup(react.createElement(instance.exports.default, { context: {}, queryScope: {} }));
    const count = Object.keys(row_lookup).length;
    assert.equal((markup.match(new RegExp("대조표 거래 " + count + "건", "g")) ?? []).length, 2);
    assert.equal(markup.includes("2026-01-01"), count === 1);
  }
});
