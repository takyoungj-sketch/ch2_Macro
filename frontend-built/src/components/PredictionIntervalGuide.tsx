import { INTERVAL_READING, intervalLevelSummary } from "@ch2/stats-glossary";
import { linearIntervalWarning } from "../utils/intervalLevel";

export default function PredictionIntervalGuide({
  level,
  responseScale,
}: {
  level: number;
  responseScale?: string | null;
}) {
  const summary = intervalLevelSummary(level);
  const linear = linearIntervalWarning(responseScale);
  return (
    <div className="space-y-1.5 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
      {linear && (
        <p role="status" className="text-amber-800 dark:text-amber-200">{linear}</p>
      )}
      {summary && <p>{summary}</p>}
      <details>
        <summary className="cursor-pointer font-medium">이 범위를 읽는 법</summary>
        <ol className="mt-1 list-decimal space-y-1 pl-4">
          {INTERVAL_READING.map((line) => <li key={line}>{line}</li>)}
        </ol>
      </details>
    </div>
  );
}
