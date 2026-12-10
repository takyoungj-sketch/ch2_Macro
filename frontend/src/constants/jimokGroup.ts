/** 지목군 7분류 — docs/LAND_JIMOK_GROUP_DESIGN.md / D-026 */
import type { MatrixRowAxis, ZoneGroupInfo } from "../types";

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

/**
 * 지목군별 지목 약칭 — 표 아래 범례용.
 * 출처: db/037_land_jimok_group_map.sql (18~74행, `land_jimok_group_map`).
 * 지목 하나에 약칭·긴 이름 두 키가 있으면 약칭(먼저 적힌 키)만 둔다. `other`는 그 밖의 지목 전부.
 * tests/zoneGroupMatrix.test.cjs 가 SQL 과 같은지 확인한다.
 */
export const JIMOK_GROUP_MEMBERS: Readonly<Record<string, readonly string[]>> = {
  agri: ["전", "답", "과", "양", "목"],
  forest: ["임"],
  dev: ["대", "장", "학", "차", "주", "창", "잡"],
  infra: ["도", "철", "제", "구", "수"],
  water: ["천", "유"],
  special: ["공", "체", "원", "종", "사적지", "묘", "광천지", "염전"],
};

const OTHER_MEMBERS_TEXT = "그 밖";

/** 매트릭스 표 아래 범례. 군 축마다 한 줄, 군 축이 없으면 빈 배열. */
export function buildMatrixGroupLegend(
  zoneGroups: readonly ZoneGroupInfo[] | null | undefined,
  landAxisLabel: string,
): string[] {
  const line = (title: string, parts: string[]) => `${title} — ${parts.join(" / ")}`;
  const lines: string[] = [];
  if (zoneGroups && zoneGroups.length > 0) {
    lines.push(
      line(
        "용도군",
        zoneGroups.map(
          (g) => `${g.label}: ${g.key === "other" ? OTHER_MEMBERS_TEXT : g.zones.join("·")}`,
        ),
      ),
    );
  }
  if (landAxisLabel === "지목군") {
    lines.push(
      line(
        "지목군",
        JIMOK_GROUP_ORDER.map(
          (g) => `${g.label}: ${JIMOK_GROUP_MEMBERS[g.code]?.join("·") ?? OTHER_MEMBERS_TEXT}`,
        ),
      ),
    );
  }
  return lines;
}

export function normalizeRowAxis(v: unknown): MatrixRowAxis {
  return v === "zone_group" ? "zone_group" : "zone";
}
