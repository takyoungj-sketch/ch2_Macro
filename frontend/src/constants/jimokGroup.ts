/** 지목군 7분류 — docs/LAND_JIMOK_GROUP_DESIGN.md / D-026 */
import type { MatrixRowAxis } from "../types";

export type { MatrixRowAxis };

export type MatrixMode = "category" | "group";

export const JIMOK_GROUP_ORDER: ReadonlyArray<{ code: string; label: string }> = [
  { code: "agri", label: "농경지" },
  { code: "forest", label: "산림지" },
  { code: "dev", label: "개발지" },
  { code: "infra", label: "기반시설" },
  { code: "water", label: "수면" },
  { code: "special", label: "특수용도" },
  { code: "other", label: "기타" },
];

export const MATRIX_MODE_LABEL: Record<MatrixMode, string> = {
  category: "용도 × 지목",
  group: "용도 × 지목군",
};


/** 매트릭스 버튼 4개(행 축 × 열 축). 순서 = 화면 순서. */
export const MATRIX_VIEW_OPTIONS: ReadonlyArray<{
  rowAxis: MatrixRowAxis;
  mode: MatrixMode;
  label: string;
}> = [
  { rowAxis: "zone", mode: "category", label: "용도 × 지목" },
  { rowAxis: "zone", mode: "group", label: "용도 × 지목군" },
  { rowAxis: "zone_group", mode: "category", label: "용도군 × 지목" },
  { rowAxis: "zone_group", mode: "group", label: "용도군 × 지목군" },
];

export function normalizeRowAxis(v: unknown): MatrixRowAxis {
  return v === "zone_group" ? "zone_group" : "zone";
}
