// @ts-nocheck — shared 패키지는 각 frontend의 node_modules에서 타입을 해석한다.
import { Fragment } from "react";

export type NumberSpan = {
  start: number;
  end: number;
  kind: "evidence_match" | "row_match" | "unsupported" | "row_mismatch";
  detail?: string | null;
};

type TextRun = { text: string; start: number };

function renderNumberSpans({ text, start }: TextRun, spans: NumberSpan[]) {
  const parts: JSX.Element[] = [];
  let cursor = 0;
  for (const span of spans) {
    if (span.kind !== "unsupported" && span.kind !== "row_mismatch") continue;
    const left = Math.max(cursor, span.start - start);
    const right = Math.min(text.length, span.end - start);
    if (right <= left) continue;
    const mismatch = span.kind === "row_mismatch";
    parts.push(
      <Fragment key={left}>
        {text.slice(cursor, left)}
        <span
          className={mismatch ? "underline decoration-red-600 decoration-2" : "underline decoration-orange-500 decoration-2"}
          title={span.detail ?? "근거에 없는 숫자"}
        >
          {text.slice(left, right)}
        </span>
      </Fragment>,
    );
    cursor = right;
  }
  return <>{parts}{text.slice(cursor)}</>;
}

const MATH_SYMBOLS: Record<string, string> = {
  "\\ln": "ln", "\\log": "log", "\\cdot": "·", "\\times": "×",
  "\\geq": "≥", "\\leq": "≤", "\\ge": "≥", "\\le": "≤",
  "\\quad": "  ", "\\qquad": "    ", "\\,": " ", "\\;": " ", "\\!": "",
  "\\left": "", "\\right": "", "\\{": "{", "\\}": "}",
};

function renderMath({ text, start }: TextRun, spans: NumberSpan[]) {
  const markup = /\\widehat\{(?:\\text\{([^{}]*)\}|([^{}]*))\}|_\{\\text\{([^{}]*)\}\}|\\(?:text|mathbf)\{([^{}]*)\}|\\(?:begin|end)\{aligned\}|(?:R\^\{2\}|R\^2(?!\d))|(?<==)\{\}(?=&)|\{,\}|\\\\[ \t]*(?:\r?\n[ \t]*)?|\\(?:ln|log|cdot|times|geq|leq|ge|le|quad|qquad|left|right)(?![A-Za-z])|\\[,;!{}]|&/g;
  const sourcePositions: number[] = [];
  let formatted = "";
  let cursor = 0;
  function append(value: string, sourceStart: number, copyOffsets = false) {
    formatted += value;
    for (let i = 0; i < value.length; i += 1) sourcePositions.push(start + sourceStart + (copyOffsets ? i : 0));
  }
  for (const match of text.matchAll(markup)) {
    const [token, hatText, hat, subscript, literal] = match;
    const pos = match.index ?? 0;
    append(text.slice(cursor, pos), cursor, true);
    if (hatText !== undefined || hat !== undefined) {
      const base = hatText ?? hat;
      append(base, pos + (hatText === undefined ? "\\widehat{".length : "\\widehat{\\text{".length), true);
      append("(추정)", pos + token.length - 1);
    } else if (subscript !== undefined) {
      append("(", pos);
      append(subscript, pos + "_{\\text{".length, true);
      append(")", pos + token.length - 1);
    } else if (literal !== undefined) {
      append(literal, pos + token.indexOf("{") + 1, true);
    } else if (token === "{,}") {
      append(",", pos + 1);
    } else if (token.startsWith("R^")) {
      append("R²", pos, true);
    } else if (token.startsWith("\\\\")) {
      append("\n", pos);
    } else if (Object.hasOwn(MATH_SYMBOLS, token)) {
      append(MATH_SYMBOLS[token], pos);
    }
    cursor = pos + token.length;
  }
  append(text.slice(cursor), cursor, true);

  const mathSpans = spans.flatMap((span) => {
    if (span.kind === "evidence_match" || span.kind === "row_match" || span.end <= start
        || span.start >= start + text.length) return [];
    const from = sourcePositions.findIndex((pos) => pos >= span.start);
    if (from === -1) return [];
    const to = sourcePositions.findIndex((pos) => pos >= span.end);
    return [{ ...span, start: from, end: to === -1 ? formatted.length : to }];
  });
  return renderNumberSpans({ text: formatted, start: 0 }, mathSpans);
}

function renderInlineMath({ text, start }: TextRun, spans: NumberSpan[]) {
  const delimiters = /\\\((.+?)\\\)|\\\[(.+?)\\\]|\$\$(.+?)\$\$|(?<![\\$])\$(?![$\s])([^$\r\n]*?[^$\s])\$(?![$\d])/g;
  const parts: JSX.Element[] = [];
  let cursor = 0;
  for (const match of text.matchAll(delimiters)) {
    const index = match.index ?? 0;
    const formula = match[1] ?? match[2] ?? match[3] ?? match[4];
    const markerLength = match[4] === undefined ? 2 : 1;
    parts.push(
      <Fragment key={index}>
        {renderNumberSpans({ text: text.slice(cursor, index), start: start + cursor }, spans)}
        <span className="font-mono">
          {renderMath({ text: formula, start: start + index + markerLength }, spans)}
        </span>
      </Fragment>,
    );
    cursor = index + match[0].length;
  }
  return <>{parts}{renderNumberSpans({ text: text.slice(cursor), start: start + cursor }, spans)}</>;
}

function renderInline({ text, start }: TextRun, spans: NumberSpan[]) {
  let offset = start;
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, index) => {
    const position = offset;
    offset += part.length;
    if (part.startsWith("**") && part.endsWith("**")) {
      return <strong key={index}>{renderInlineMath({ text: part.slice(2, -2), start: position + 2 }, spans)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      return <code key={index}>{renderNumberSpans({ text: part.slice(1, -1), start: position + 1 }, spans)}</code>;
    }
    return <Fragment key={index}>{renderInlineMath({ text: part, start: position }, spans)}</Fragment>;
  });
}

function tableCells(line: TextRun): TextRun[] {
  if (!line.text.includes("|")) return [];
  const cells: TextRun[] = [];
  let offset = line.start;
  for (const raw of line.text.split("|")) {
    cells.push({ text: raw.trim(), start: offset + raw.length - raw.trimStart().length });
    offset += raw.length + 1;
  }
  if (line.text.trimStart().startsWith("|")) cells.shift();
  if (line.text.trimEnd().endsWith("|")) cells.pop();
  return cells;
}

function tableAt(lines: TextRun[], index: number) {
  const head = tableCells(lines[index]);
  const divider = lines[index + 1] ? tableCells(lines[index + 1]) : [];
  if (!head.length || divider.length !== head.length || !divider.every(({ text }) => /^:?-{3,}:?$/.test(text))) return null;
  const body: TextRun[][] = [];
  let end = index + 2;
  while (end < lines.length && lines[end].text.includes("|")) {
    const cells = tableCells(lines[end]);
    if (cells.length !== head.length) return null;
    body.push(cells);
    end += 1;
  }
  return { head, body, end };
}

export function renderAnswerMarkdown(value: string, spans: NumberSpan[] = []) {
  const lines = Array.from(value.matchAll(/[^\r\n]*(?:\r?\n|$)/g), (match) => ({
    text: match[0].replace(/\r?\n$/, ""), start: match.index ?? 0,
  }));
  if (lines.length > 1 && !value.endsWith("\n") && lines.at(-1)?.text === "") lines.pop();

  const blocks: JSX.Element[] = [];
  let bullets: TextRun[] = [];
  const flushBullets = () => {
    if (bullets.length === 0) return;
    blocks.push(
      <ul key={bullets[0].start} className="list-disc space-y-1 pl-5">
        {bullets.map((item) => <li key={item.start}>{renderInline(item, spans)}</li>)}
      </ul>,
    );
    bullets = [];
  };

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    const blockStart = line.text.match(/^\s*(\\\[|\$\$)/);
    if (blockStart) {
      const delimiter = blockStart[1] === "$$" ? "$$" : "\\]";
      const start = line.start + blockStart[0].length;
      const end = value.indexOf(delimiter, start);
      if (end !== -1) {
        let lastLine = i;
        while (lastLine + 1 < lines.length && lines[lastLine + 1].start <= end) lastLine += 1;
        if (!lines[lastLine].text.slice(end - lines[lastLine].start + delimiter.length).trim()) {
          const raw = value.slice(start, end);
          flushBullets();
          blocks.push(
            <div key={line.start} className="my-2 overflow-x-auto rounded border border-slate-200 bg-slate-50 p-2 font-mono whitespace-pre-wrap [overflow-wrap:anywhere] dark:border-slate-600 dark:bg-slate-900">
              {renderMath({ text: raw.trim(), start: start + raw.length - raw.trimStart().length }, spans)}
            </div>,
          );
          i = lastLine;
          continue;
        }
      }
    }

    const bullet = line.text.match(/^\s*[-*]\s+(?=\S)/);
    if (bullet) {
      bullets.push({ text: line.text.slice(bullet[0].length), start: line.start + bullet[0].length });
      continue;
    }
    flushBullets();
    const table = tableAt(lines, i);
    if (table) {
      blocks.push(
        <div key={line.start} className="my-2 overflow-x-auto">
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr>{table.head.map((cell) => <th key={cell.start} scope="col" className="border px-2 py-1">{renderInline(cell, spans)}</th>)}</tr>
            </thead>
            <tbody>
              {table.body.map((row) => (
                <tr key={row[0].start}>{row.map((cell) => <td key={cell.start} className="border px-2 py-1">{renderInline(cell, spans)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      i = table.end - 1;
      continue;
    }
    if (!line.text.trim()) {
      blocks.push(<div key={line.start} className="h-2" />);
      continue;
    }
    const heading = line.text.match(/^#{1,6}\s+(?=\S)/);
    const marker = heading?.[0].length ?? 0;
    blocks.push(
      <p key={line.start} className={heading ? "font-semibold" : undefined}>
        {renderInline({ text: line.text.slice(marker), start: line.start + marker }, spans)}
      </p>,
    );
  }
  flushBullets();
  return blocks;
}
