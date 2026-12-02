import clsx from "clsx";
import {
  INTERVAL_READING,
  individualPredictLabel,
  intervalPercent,
  meanRangeLabel,
  outsideIntervalPhrase,
} from "@ch2/stats-glossary";
import { StatsGlossaryHelp } from "./StatsGlossaryHelp";
import type { RegressionPredictResponse } from "../types";
import PredictionSignNotice from "./PredictionSignNotice";
import { INTERVAL_LEVEL_CHOICES, linearIntervalWarning, resolveIntervalLevel, type IntervalLevelChoice } from "../utils/intervalLevel";

function amount(value?: number | null) {
  return value != null && Number.isFinite(value) ? `${Math.round(value).toLocaleString("ko-KR")}만원` : "—";
}

function IntervalLevelHelp({ level }: { level: number }) {
  return (
    <details className="relative">
      <summary
        className="flex h-5 w-5 cursor-pointer list-none items-center justify-center rounded-full border border-slate-300 text-[11px] font-bold text-slate-500 hover:border-indigo-400 hover:text-indigo-600 dark:border-slate-600 dark:text-slate-300 dark:hover:border-indigo-300 dark:hover:text-indigo-200"
        aria-label="범위 수준 설명"
      >
        ?
      </summary>
      <div className="absolute right-0 top-7 z-20 w-64 rounded-lg border border-indigo-200 bg-white p-3 text-xs font-normal leading-relaxed text-slate-600 shadow-lg dark:border-indigo-500/50 dark:bg-slate-800 dark:text-slate-200">
        범위 수준을 바꿔도 추정값과 모형 정확도는 그대로이고, 범위의 폭만 달라집니다. 처음 선택은 80%입니다.
        <span className="mt-1 block">현재 결과에 적용된 수준은 {intervalPercent(level)}%입니다.</span>
      </div>
    </details>
  );
}

function IntervalLevelSelector({
  value,
  displayedLevel,
  onChange,
}: {
  value: IntervalLevelChoice;
  displayedLevel: number;
  onChange: (level: IntervalLevelChoice) => void;
}) {
  return (
    <div className="flex items-center gap-1.5 shrink-0">
      <div role="group" aria-label="예측범위 수준" className="flex rounded border border-slate-200 dark:border-slate-600">
        {INTERVAL_LEVEL_CHOICES.map((choice) => (
          <button
            key={choice}
            type="button"
            aria-pressed={value === choice}
            className={clsx(
              "px-2 py-1 text-xs",
              value === choice
                ? "bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900"
                : "text-slate-600 dark:text-slate-300",
            )}
            onClick={() => onChange(choice)}
          >
            {Math.round(choice * 100)}%
          </button>
        ))}
      </div>
      <IntervalLevelHelp level={displayedLevel} />
    </div>
  );
}

export default function BasicPredictionResult({ result, hidden, badge, guidance, warnings, limited, intervalLevel = 0.8, displayIntervalLevel, individualRangeOpen, onIndividualRangeOpenChange, onIntervalLevelChange }: {
  result: RegressionPredictResponse;
  hidden: boolean;
  badge: { label: string; className: string } | null;
  guidance: string[];
  warnings: string[];
  limited: boolean;
  intervalLevel?: IntervalLevelChoice;
  displayIntervalLevel?: number;
  individualRangeOpen: boolean;
  onIndividualRangeOpenChange: (open: boolean) => void;
  onIntervalLevelChange: (level: IntervalLevelChoice) => void;
}) {
  const linearWarning = linearIntervalWarning(result.response_scale);
  const shownLevel = resolveIntervalLevel(displayIntervalLevel, intervalLevel);
  return <div className="space-y-4 rounded-xl border border-indigo-200 bg-indigo-50/40 p-4 dark:border-indigo-500/30 dark:bg-slate-900/60" data-basic-prediction-result>
    <div className="flex items-end justify-between gap-3">
      <div>
        <p className="text-sm text-slate-600 dark:text-slate-300">{result.nonpositive_estimate ? "선형식 계산값 (추정금액 아님)" : "통계적 추정금액"}</p>
      {hidden ? <p className="mt-2 text-base font-medium text-slate-700 dark:text-slate-200">입력 조건이 분석 범위를 크게 벗어나 추정금액을 표시하지 않습니다.</p>
        : <p className="mt-2 break-words text-3xl font-bold leading-tight tabular-nums text-indigo-700 dark:text-indigo-200 sm:text-4xl">{amount(result.y_hat)}</p>}
      </div>
      {!hidden && <IntervalLevelSelector value={intervalLevel} displayedLevel={shownLevel} onChange={onIntervalLevelChange} />}
    </div>
    {!hidden && <div className="rounded-lg bg-white/70 px-3 py-3 dark:bg-slate-800/70">
      <p className="flex items-center gap-1 text-sm text-slate-600 dark:text-slate-300">{meanRangeLabel(shownLevel)} <StatsGlossaryHelp termId="confidence_interval" size="xs" /></p>
      <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900 dark:text-slate-100">{amount(result.ci_lower)} ~ {amount(result.ci_upper)}</p>
      <p className="mt-1 text-xs leading-relaxed text-slate-600 dark:text-slate-300">이 조건 거래들의 평균 가격 수준 범위입니다. 개별 거래가격 범위가 아닙니다.</p>
    </div>}
    {!hidden && <details open={individualRangeOpen} onToggle={(event) => onIndividualRangeOpenChange((event.currentTarget as HTMLDetailsElement).open)} className="border-t border-slate-200 pt-3 text-sm dark:border-slate-700">
      <summary className="cursor-pointer font-medium">개별 거래 예측범위 보기 (평균 범위보다 넓습니다)</summary>
      <div className="mt-2 space-y-1 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
        <p className="flex items-center gap-1 font-medium text-slate-800 dark:text-slate-100">{individualPredictLabel(shownLevel)} <StatsGlossaryHelp termId="prediction_interval" level={shownLevel} size="xs" /></p>
        <p className="text-lg font-semibold tabular-nums text-slate-900 dark:text-slate-100">{amount(result.pi_lower)} ~ {amount(result.pi_upper)}</p>
        <p>{outsideIntervalPhrase(shownLevel)}.</p>
      </div>
    </details>}
    {badge && <span className={clsx("inline-block w-fit rounded px-2 py-1 text-xs font-medium", badge.className)}>{badge.label}</span>}
    {linearWarning && <p role="status" className="text-xs leading-relaxed text-amber-800 dark:text-amber-200">{linearWarning}</p>}
    {!hidden && <PredictionSignNotice result={result} />}
    {limited && <p role="status" className="text-xs leading-relaxed text-amber-800 dark:text-amber-200">일부 변수의 효과를 따로 구분하기 어려운 모형입니다. 추정값 해석에 주의해 주세요.</p>}
    {guidance.length > 0 && <div className="space-y-1 text-xs leading-relaxed text-amber-800 dark:text-amber-200">
      {guidance.map(line => <p key={line}>{line}</p>)}
    </div>}
    <p className="text-sm leading-relaxed text-slate-700 dark:text-slate-200">회귀모형의 통계적 참고값이며 감정평가액이 아닙니다.</p>
    <details className="border-t border-slate-200 pt-3 text-xs text-slate-600 dark:border-slate-700 dark:text-slate-300">
      <summary className="cursor-pointer font-medium">범위를 읽는 법 · 상세 주의사항{warnings.length > 0 ? ` · 주의사항 ${warnings.length}개` : ""}</summary>
      <div className="mt-3 space-y-3 leading-relaxed">
        <ol className="list-decimal space-y-1 pl-4">
          {INTERVAL_READING.map((line) => <li key={line}>{line}</li>)}
        </ol>
        <p>모형에 포함되지 않은 특성과 거래 조건에 따라 실제 금액은 달라질 수 있습니다. 표시한 범위가 실제 거래금액을 보장하지는 않습니다.</p>
        {warnings.map(warning => <p key={warning}>{warning}</p>)}
      </div>
    </details>
  </div>;
}
