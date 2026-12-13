import type { SampleBreakdown, SampleFlow } from "../types";

/**
 * B-04: 「조회 → 제외(사유별) → 최종」 한 줄. 표본 구성(funnel)과 같은 숫자를 쓴다.
 * 예: 조회 376건 → 제외 84건(연식 결측 84) → 최종 292건 · 대장 보강 연식 36건
 *
 * funnel 은 IQR 을 먼저 적용한 뒤의 표본이다. IQR 로 빠진 거래가 있으면 flow 로
 * 「조회」를 IQR 전 수로 되돌리고 그 차이를 첫 제외 사유로 쓴다. flow 가 없으면 funnel 만 쓴다.
 * flow.iqr_removed 는 결측 거래를 빼고 센 수라, 겹침이 있으면 그 수를 함께 밝힌다.
 */
export function sampleSummaryLine(
  sample?: SampleBreakdown | null,
  extra: string[] = [],
  flow?: SampleFlow | null,
): string | null {
  if (!sample) return null;
  const fmt = (n: number) => n.toLocaleString("ko-KR");
  const steps = sample.funnel ?? [];
  const drops = steps.filter(s => s.kind === "drop" && s.n > 0);
  const reasons = drops.flatMap(s => (s.reasons?.length ? s.reasons.map(r => `${r.label} ${fmt(r.n)}`) : [`${s.label} ${fmt(s.n)}`]));
  let dropped = drops.reduce((acc, s) => acc + s.n, 0);
  // 결측이면서 IQR 밖인 거래는 먼저 적용한 IQR 에 센다. 상세의 「IQR을 먼저 적용해 제외」와 같은 수다.
  const byIqr = flow ? flow.base_n - sample.n_pool : 0;
  if (flow && byIqr > 0) {
    const overlap = byIqr - flow.iqr_removed;
    reasons.unshift(`IQR 이상치 ${fmt(byIqr)}${overlap > 0 ? `(결측 겹침 ${fmt(overlap)} 포함)` : ""}`);
    dropped += byIqr;
  }
  const parts = [`조회 ${fmt(sample.n_pool + Math.max(byIqr, 0))}건`];
  parts.push(dropped ? `제외 ${fmt(dropped)}건(${reasons.join(", ")})` : "제외 없음");
  parts.push(`최종 ${fmt(sample.n_fit)}건`);
  const infos = steps.filter(s => s.kind === "info" && s.n > 0).map(s => `${s.label} ${fmt(s.n)}건`);
  return [parts.join(" → "), ...infos, ...extra].join(" · ");
}
