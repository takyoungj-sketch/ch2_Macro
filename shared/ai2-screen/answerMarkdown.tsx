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

function renderInline({ text, start }: TextRun, spans: NumberSpan[]) {
  let offset = start;
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, index) => {
    const position = offset;
    offset += part.length;
    if (part.startsWith("**") && part.endsWith("**")) {
      return <strong key={index}>{renderNumberSpans({ text: part.slice(2, -2), start: position + 2 }, spans)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      return <code key={index}>{renderNumberSpans({ text: part.slice(1, -1), start: position + 1 }, spans)}</code>;
    }
    return <Fragment key={index}>{renderNumberSpans({ text: part, start: position }, spans)}</Fragment>;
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
    const heading = line.text.match(/^#{1,3}\s+(?=\S)/);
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
