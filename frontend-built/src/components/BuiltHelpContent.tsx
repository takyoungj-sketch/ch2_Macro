import { createReadableHelpContent } from "@ch2/analysis-help";
import type { AnalysisExplain } from "@ch2/analysis-help";
import { builtHelpIntro, helpText } from "../utils/builtHelpPresentation";

const ReadableHelpContent = createReadableHelpContent(builtHelpIntro, helpText);

function PredictionHelpContent({ explain }: { explain: AnalysisExplain }) {
  const intro = builtHelpIntro(explain);
  if (!intro) return <ReadableHelpContent explain={explain} />;
  return (
    <div className="space-y-5 text-slate-600 dark:text-slate-300">
      <p className="leading-relaxed">{helpText(intro.summary)}</p>
      <section className="space-y-3">
        <h4 className="font-semibold text-slate-800 dark:text-slate-100">확인할 내용</h4>
        <ul className="list-disc pl-5 space-y-2 leading-relaxed">
          {intro.points.map((point) => <li key={point}>{helpText(point)}</li>)}
        </ul>
      </section>
      {intro.notes && intro.notes.length > 0 && (
        <section className="space-y-3">
          <h4 className="font-semibold text-slate-800 dark:text-slate-100">유의</h4>
          <ul className="list-disc pl-5 space-y-2 leading-relaxed">
            {intro.notes.map((note) => <li key={note}>{helpText(note)}</li>)}
          </ul>
        </section>
      )}
    </div>
  );
}

export default function BuiltHelpContent(props: { explain: AnalysisExplain; learnUrl?: string }) {
  const isPrediction = props.explain.spec_id === "built_prediction_static_v1" || props.explain.spec_id === "built_prediction_v1";
  return isPrediction ? <PredictionHelpContent explain={props.explain} /> : <ReadableHelpContent {...props} />;
}
