/** 건축물대장 결합 안내 문구. */

export const ENRICH_NOTICE = [
  "실거래 원장과 건축물대장을 가능한 거래에 상시 결합합니다. 원장 값이 있으면 원장을 우선하고, 없으면 계약연도 기준 대장 값을 사용합니다.",
  "용도지역·연식 등 비어 있던 항목을 건축물대장으로 채우므로, 같은 조건이라도 표본 수와 결과가 일부 달라질 수 있습니다.",
  "연결되지 않거나 확인되지 않은 정보는 임의로 채우지 않고 결측으로 보여 줍니다.",
] as const;

export const ENRICH_MATCH_RATE = "선택한 범위의 변수별 충족률을 표시합니다.";

export const ENRICH_LIST_BADGE = "건축물대장 확인";

/** 백엔드 `MATCH_RULE_LABELS` 와 같아야 한다. */
export const MATCH_RULE_LABELS: Record<string, string> = {
  gross_exact: "법정동·연면적 일치",
  gross_exact_land_tiebreak: "법정동·연면적 일치, 대지면적으로 동률 해소",
};

export function isBuiltTitleMatch(tier?: string | null): boolean {
  const t = (tier ?? "").trim();
  return t === "A1" || t === "A2";
}

export function builtMatchHoverTitle(
  tier?: string | null,
  rule?: string | null,
): string {
  const ruleKey = (rule ?? "").trim();
  const ruleLabel = MATCH_RULE_LABELS[ruleKey] || ruleKey;
  const parts = [ENRICH_LIST_BADGE];
  if (ruleLabel) parts.push(ruleLabel);
  const t = (tier ?? "").trim();
  if (t) parts.push(t);
  return parts.join(" — ");
}
