import type { RegressionValidationContext } from "./types";

export function validationCaption(report?: RegressionValidationContext | null): string {
  if (!report) return "";
  const label = report.method === "random_holdout" ? "분리 검증" : report.method === "rolling_year" ? "연도별 검증" : report.method === "last_year" ? "마지막 연도 확인" : "교차검증";
  const unit = report.observation_unit === "complex" ? "곳" : "건";
  const foldUnit = report.method === "rolling_year" || report.method === "last_year" ? "연도" : "분할";
  if (report.status === "not_run") return `${label} 미실행 · ${report.reason ?? "실행 기록이 없습니다."}`;
  const coverage = `완료 ${report.completed_folds}/${report.requested_folds}${foldUnit} · 정상 예측 ${report.evaluated_n.toLocaleString("ko-KR")}/${report.eligible_n.toLocaleString("ko-KR")}${unit}`;
  if (report.status === "available") return `${label} ${coverage}`;
  const causes = (report.failures ?? []).filter((failure) => (failure.cause_groups ?? []).length > 0);
  const groups = [...new Set(causes.flatMap((failure) => failure.cause_groups ?? []))];
  const labels: Record<string, string> = { floor: "층", dong: "동", dong_unknown: "동", contract_period: "거래시점" };
  const named = [...new Set(groups.map((group) => labels[group] ?? "다른 범주"))];
  const subjectParticle = (value: string): string => {
    const last = value.charCodeAt(value.length - 1);
    return last >= 0xac00 && last <= 0xd7a3 && (last - 0xac00) % 28 !== 0 ? "이" : "가";
  };
  const suffix = named.length
    ? ` · ${causes.length}개 분할은 학습 자료에 없는 ${named.join("·")}${subjectParticle(named[named.length - 1])} 검증에 나와 평가하지 못했습니다`
    : "";
  return `${label} ${report.status === "partial" ? "일부 제공" : "미제공"} · ${coverage} · ${report.reason ?? "전체 평가를 완료하지 못했습니다."}${suffix}`;
}
