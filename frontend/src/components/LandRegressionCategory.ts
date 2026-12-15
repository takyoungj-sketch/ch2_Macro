/** 칸 안 용도지역·지목 구분(LREG-001): 체크박스 표시 조건과 구성 한 줄. */
import { JIMOK_GROUP_MEMBERS, JIMOK_GROUP_ORDER } from "../constants/jimokGroup";
import type { LandRegressionResponse, LandRegressionVariables } from "../types";

export type CategoryFlag = "zone_type_fe" | "land_category_fe";
export type CategoryChoice = Record<CategoryFlag, boolean>;

export const CATEGORY_FLAG_LABEL: Record<CategoryFlag, string> = {
  zone_type_fe: "용도지역 구분",
  land_category_fe: "지목 구분",
};

/** 칸을 새로 열면 보이는 구분은 켜진 상태로 시작한다. */
export const DEFAULT_CATEGORY_CHOICE: CategoryChoice = { zone_type_fe: true, land_category_fe: true };

/** 이 칸에서 보여 줄 구분. 빈 용도지역(미지정)은 용도지역 수에 넣지 않는다. */
export function availableCategoryFlags(cell: {
  rowAxis: "zone" | "zone_group";
  matrixMode: "category" | "group";
  landCategory: string;
  zoneComposition?: Record<string, number> | null;
}): CategoryFlag[] {
  const flags: CategoryFlag[] = [];
  const zones = Object.entries(cell.zoneComposition ?? {}).filter(([zone, n]) => zone !== "미지정" && n > 0);
  if (cell.rowAxis === "zone_group" && zones.length >= 2) flags.push("zone_type_fe");
  const group = JIMOK_GROUP_ORDER.find((g) => g.label === cell.landCategory || g.code === cell.landCategory);
  if (cell.matrixMode === "group" && group && (JIMOK_GROUP_MEMBERS[group.code]?.length ?? 0) >= 2) {
    flags.push("land_category_fe");
  }
  return flags;
}

/** 보이면서 켜진 구분만 요청에 싣는다. */
export function withCategoryFlags(
  vars: LandRegressionVariables,
  available: readonly CategoryFlag[],
  choice: CategoryChoice,
): LandRegressionVariables {
  const out = { ...vars };
  for (const flag of available) if (choice[flag]) out[flag] = true;
  return out;
}

/** "칸 안 구성: 농림 601 · 보관 120 · 보녹 58 (기준: 농림)" — 적합 표본 기준, 켠 변수만. */
export function formatCategoryComposition(
  data: Pick<LandRegressionResponse, "category_counts" | "reference_categories">,
): string {
  const entries = Object.entries(data.category_counts ?? {});
  if (entries.length === 0) return "";
  const parts = entries.map(([label, counts]) => {
    const body = Object.entries(counts)
      .sort((a, b) => b[1] - a[1])
      .map(([name, n]) => `${name} ${n.toLocaleString("ko-KR")}`)
      .join(" · ");
    const reference = data.reference_categories[label];
    return `${entries.length > 1 ? `${label} ` : ""}${body}${reference ? ` (기준: ${reference})` : ""}`;
  });
  return `칸 안 구성: ${parts.join(" / ")}`;
}
