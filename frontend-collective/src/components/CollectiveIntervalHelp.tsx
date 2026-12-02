import type { AnalysisExplain } from "@ch2/analysis-help";
import { collectiveIntervalHelp } from "../utils/collectiveHelpPresentation";
import AnalysisHelpPanel from "./AnalysisHelpPanel";

function IntroContent({
  summary,
  points,
  notes,
}: {
  summary: string;
  points: string[];
  notes?: string[];
}) {
  return (
    <div className="space-y-3">
      <section className="space-y-1">
        <h4 className="font-semibold text-slate-700 dark:text-slate-200">요약</h4>
        <p className="text-slate-600 dark:text-slate-300 leading-relaxed">{summary}</p>
      </section>
      <section className="space-y-1">
        <h4 className="font-semibold text-slate-700 dark:text-slate-200">읽는 법</h4>
        <ul className="list-disc list-inside space-y-0.5 text-slate-600 dark:text-slate-300 leading-relaxed">
          {points.map((point) => <li key={point}>{point}</li>)}
        </ul>
      </section>
      {!!notes?.length && (
        <section className="space-y-1">
          <h4 className="font-semibold text-slate-700 dark:text-slate-200">주의</h4>
          <ul className="list-disc list-inside space-y-0.5 text-slate-600 dark:text-slate-300 leading-relaxed">
            {notes.map((note) => <li key={note}>{note}</li>)}
          </ul>
        </section>
      )}
    </div>
  );
}

export default function CollectiveIntervalHelp({
  explain,
  level,
  unit,
}: {
  explain: AnalysisExplain;
  level: number;
  unit: "거래" | "단지";
}) {
  const intro = collectiveIntervalHelp(level, unit);
  return (
    <AnalysisHelpPanel
      explain={explain}
      title={`${intro.title ?? "범위 수준"} 도움말`}
      buttonLabel="?"
      hideMetadata
      content={<IntroContent summary={intro.summary} points={intro.points} notes={intro.notes} />}
    />
  );
}
