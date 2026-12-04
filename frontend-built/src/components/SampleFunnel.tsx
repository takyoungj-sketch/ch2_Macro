import clsx from "clsx";
import type { FunnelStep, RegressionVariableSpec, SampleBreakdown, SampleComposition, SampleFlow } from "../types";
import { fmtNum } from "../utils/regressionFormat";

export default function SampleFunnel({ sample, flow, composition }: {
  sample?: SampleBreakdown | null;
  flow?: SampleFlow | null;
  composition?: SampleComposition | null;
}) {
  if (flow) return <SampleFlowDetails flow={flow} composition={composition} afterIqr={sample?.n_pool} />;
  if (!sample) return null;
  const steps = sample.funnel ?? [];
  if (!steps.length) {
    return (
      <p className="text-[11px] text-slate-500">
        조회 {sample.n_pool.toLocaleString("ko-KR")} · 적합 {sample.n_fit.toLocaleString("ko-KR")}
      </p>
    );
  }

  return (
    <div className="rounded-md border border-slate-200 dark:border-slate-600 overflow-hidden">
      <p className="px-2.5 py-1 text-[10px] font-medium text-slate-500 dark:text-slate-400">
        회귀분석 표본 구성
      </p>
      <ul className="list-none divide-y divide-slate-100 dark:divide-slate-700">
        {steps.map((step) => (
          <FunnelRow key={step.code} step={step} />
        ))}
      </ul>
    </div>
  );
}

function SampleFlowDetails({ flow, composition, afterIqr }: {
  flow: SampleFlow;
  composition?: SampleComposition | null;
  afterIqr?: number;
}) {
  const excluded = flow.variables.filter(variable => variable.handling === "excluded");
  const retainedUnknown = flow.variables.filter(variable => variable.unknown_kept > 0);
  const firstIqrRemoved = afterIqr == null ? flow.iqr_removed : flow.base_n - afterIqr;
  const otherMissing = flow.missing_excluded_total - (firstIqrRemoved - flow.iqr_removed)
    - excluded.reduce((sum, item) => sum + item.sequential_excluded, 0);
  return (
    <div className="rounded-md border border-slate-200 p-3 space-y-2 text-xs dark:border-slate-600">
      <dl className="space-y-1">
        <SampleCount label="지역·유형·기간 거래" count={flow.scope_n} />
        {flow.partial_excluded > 0 && <SampleCount label="지분거래 분석 제외" count={flow.partial_excluded} nested />}
        {flow.missing_excluded_total > 0 && <SampleCount label="결측 제외" count={flow.missing_excluded_total} nested />}
        {flow.iqr_removed > 0 && <SampleCount label="IQR 이상치 제외" count={flow.iqr_removed} nested />}
        <SampleCount label="최종 분석 표본" count={flow.final_n} />
      </dl>
      {excluded.length > 0 && <ul className="space-y-1 border-t border-slate-200 pt-2 dark:border-slate-700">
        {excluded.map(variable => <li key={variable.key}>
          {variable.label} 결측 {fmtNum(variable.missing)}건 · 빼면 +{fmtNum(variable.recover_if_dropped)}건
        </li>)}
      </ul>}
      {flow.age_backfilled > 0 && <p className="text-indigo-700 dark:text-indigo-300">대장으로 보강: 연식 {fmtNum(flow.age_backfilled)}건</p>}
      {retainedUnknown.length > 0 && <p className="text-slate-600 dark:text-slate-300">
        ‘미상’ 범주로 유지: {retainedUnknown.map(variable => `${variable.label} ${fmtNum(variable.unknown_kept)}건`).join(" · ")}
      </p>}
      {flow.dropped_from_formula.length > 0 && <ul className="space-y-1">
        {flow.dropped_from_formula.map(item => <li key={item.key}>{item.label}: {item.reason}</li>)}
      </ul>}
      <details>
        <summary className="cursor-pointer">처리 순서대로 보기</summary>
        <dl className="mt-1 space-y-1">
          {firstIqrRemoved > 0 && <SampleCount label="IQR을 먼저 적용해 제외" count={firstIqrRemoved} />}
          {excluded.filter(item => item.sequential_excluded > 0).map(item =>
            <SampleCount key={item.key} label={`${item.label} 결측 제외`} count={item.sequential_excluded} />)}
          {otherMissing > 0 && <SampleCount label="기타 적합 조건으로 제외" count={otherMissing} />}
        </dl>
      </details>
      {composition?.excluded && <details>
        <summary className="cursor-pointer">표본 구성 변화</summary>
        <div className="mt-1 overflow-auto">
          <table className="w-full min-w-[480px] text-left text-xs">
            <thead><tr>{["구분", "건수", "금액 중앙값", "계약연도", "유형"].map(label => <th key={label} className="px-1 py-1">{label}</th>)}</tr></thead>
            <tbody>{([["빠진 거래", composition.excluded], ["남은 거래", composition.retained]] as const).map(([label, group]) =>
              <tr key={label} className="border-t border-slate-200 dark:border-slate-700">
                <th scope="row" className="px-1 py-1 whitespace-nowrap">{label}</th>
                <td className="px-1">{fmtNum(group.n)}건</td>
                <td className="px-1">{group.median_price == null ? "—" : `${fmtNum(group.median_price)}만원`}</td>
                <td className="px-1">{formatDistribution(group.contract_year_counts)}</td>
                <td className="px-1">{formatDistribution(group.asset_type_counts)}</td>
              </tr>
            )}</tbody>
          </table>
        </div>
      </details>}
      <details>
        <summary className="cursor-pointer">자료 출처와 미상 범주</summary>
        <p className="mt-1">구조·공시지가·사용승인연도와 단독·다가구 용도지역은 건축물대장과 연결된 거래에만 있습니다.</p>
        <p className="mt-1">미상 계수에는 실제 특성뿐 아니라 자료 누락·대장 미연결 거래의 특성이 섞일 수 있습니다.</p>
      </details>
    </div>
  );
}

function SampleCount({ label, count, nested = false }: { label: string; count: number; nested?: boolean }) {
  return <div className={clsx("flex justify-between gap-3", nested ? "pl-3 text-slate-600 dark:text-slate-300" : "font-medium")}>
    <dt>{label}</dt><dd className="tabular-nums">{fmtNum(count)}건</dd>
  </div>;
}

function formatDistribution(counts: Record<string, number>) {
  return Object.entries(counts).filter(([, n]) => n > 0).map(([label, n]) => `${label} ${fmtNum(n)}건`).join(" · ") || "—";
}

export function SampleFlowNotices({ flow, allowRerun, onDropVariable, onKeepUnknown }: {
  flow: SampleFlow;
  allowRerun: boolean;
  onDropVariable?: (key: keyof RegressionVariableSpec) => void;
  onKeepUnknown?: () => void;
}) {
  if (!flow.notices.length) return null;
  const categoricalLoss = flow.variables.some(item => item.kind === "categorical" && item.sequential_excluded > 0);
  return <aside aria-label="표본 감소 안내" className="space-y-1 text-xs text-slate-700 dark:text-slate-200">
    {flow.notices.map(notice => {
      const variable = flow.variables.find(item => item.key === notice.key);
      if (notice.kind === "total_loss") return <p key={notice.kind}>
        결측으로 분석에서 빠진 거래가 {fmtNum(notice.count)}건({fmtNum(notice.pct, 1)}%)입니다. 상세 분석의 표본 구성을 확인하세요.
      </p>;
      if (!variable) return null;
      return <div key={variable.key} className="flex flex-wrap items-center gap-2">
        <p>{variable.label} 결측으로 표본이 줄었습니다. 이 변수를 빼면 {fmtNum(notice.count)}건({fmtNum(notice.pct, 1)}%)이 늘어납니다.</p>
        {allowRerun && onDropVariable && <button type="button" className="btn btn-ghost text-xs" onClick={() => onDropVariable(variable.key)}>
          {variable.label} 빼고 다시 실행
        </button>}
      </div>;
    })}
    {allowRerun && categoricalLoss && onKeepUnknown &&
      <button type="button" className="btn btn-ghost text-xs" onClick={onKeepUnknown}>미상 범주 유지로 다시 실행</button>}
  </aside>;
}

function FunnelRow({ step }: { step: FunnelStep }) {
  const count = step.n.toLocaleString("ko-KR");
  const reasons = step.reasons ?? [];
  const muted = step.kind === "drop" && step.n === 0;
  const rowClass = clsx(
    "flex items-center justify-between gap-3 px-2.5 py-1.5 text-[11px]",
    muted && "text-slate-400",
  );

  if (step.kind === "drop" && step.n > 0 && reasons.length > 0) {
    return (
      <li>
        <details>
          <summary
            className={clsx(
              rowClass,
              "cursor-pointer list-none [&::-webkit-details-marker]:hidden",
            )}
          >
            <span>
              {step.label}
              <span className="ml-1 font-normal text-[10px] text-slate-400">펼치기</span>
            </span>
            <span className="tabular-nums">{count}</span>
          </summary>
          <div className="px-2.5 pb-2 pt-0.5 space-y-1 bg-slate-50 dark:bg-slate-800/50">
            {step.note && <p className="text-[10px] text-slate-500">{step.note}</p>}
            <ul className="list-none space-y-0.5">
              {reasons.map((r) => (
                <li
                  key={r.code}
                  className="flex justify-between gap-3 text-[11px] text-slate-700 dark:text-slate-200"
                >
                  <span>{r.label}</span>
                  <span className="tabular-nums">{r.n.toLocaleString("ko-KR")}</span>
                </li>
              ))}
            </ul>
          </div>
        </details>
      </li>
    );
  }

  if (step.kind === "info") {
    return (
      <li className={clsx(rowClass, "text-slate-600 dark:text-slate-300")} title={step.note ?? undefined}>
        <span>
          {step.label}
          {step.note && <span className="block text-[10px] text-slate-500 dark:text-slate-400">{step.note}</span>}
        </span>
        <span className="tabular-nums">{count}건</span>
      </li>
    );
  }

  return (
    <li className={rowClass}>
      <span className={clsx(step.kind === "remain" && "font-medium")}>{step.label}</span>
      <span className="tabular-nums">{count}</span>
    </li>
  );
}
