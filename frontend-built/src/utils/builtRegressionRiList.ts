/**
 * IMP-017 — 다른 시군구에서 지도로 추가한 리(`crossParent`)를 회귀 요청 `ri_list`에 합친다.
 *
 * 왼쪽 칩 상태(`riList`)는 앵커 시군구 기준이고 `riQ` effect가 앵커에 없는 리를 지우므로,
 * 상태에 넣지 않고 회귀 요청 본문을 만들 때만 합친다.
 */
import type { RiPick } from "../types";
import type { BuiltAnalysisLevel, BuiltAnalysisUnit } from "./builtAnalysisUnits";

export function riPickKey(p: RiPick): string {
  return `${p.eup}|${p.ri}`;
}

/**
 * 회귀 요청에 실제로 들어가는 `ri_list`.
 * - `region_code_level === "beopjungri"`일 때만 `riList` 뒤에 교차 리(`crossParent`·리·`eup` 있음)를 붙인다(중복 제거).
 * - 붙일 것이 없으면 `riList`를 **같은 배열 그대로** 돌려준다(요청 본문이 지금과 같다).
 * - `eup`이 없는 교차 단위는 건너뛴다(서버가 (읍·면, 리) 이름으로 자르기 때문).
 */
export function regressionRiList(
  riList: RiPick[],
  analysisUnits: BuiltAnalysisUnit[],
  regionCodeLevel: BuiltAnalysisLevel | undefined,
): RiPick[] {
  if (regionCodeLevel !== "beopjungri") return riList;
  const seen = new Set(riList.map(riPickKey));
  const extra: RiPick[] = [];
  for (const u of analysisUnits) {
    if (!u.crossParent || u.level !== "beopjungri") continue;
    const eup = (u.eup || "").trim();
    const ri = (u.name || "").trim();
    if (!eup || !ri) continue;
    const pick = { eup, ri };
    const key = riPickKey(pick);
    if (seen.has(key)) continue;
    seen.add(key);
    extra.push(pick);
  }
  return extra.length ? [...riList, ...extra] : riList;
}

export type RegionDummyOption = "ri" | "leaf" | null;

/**
 * 지역 더미 옵션 노출 조건. 회귀 요청에 들어가는 단위가 2곳 이상일 때만 보인다.
 * - 리: 합친 `ri_list` 길이(`regressionRiList`)
 * - 읍면동: 왼쪽 칩 `leafList` + 교차 읍면동(`crossParent`·읍면동) 수.
 *   서버는 읍면동 초점을 `region_codes`로 자르므로 교차 읍면동도 표본에 들어간다.
 *   `region_codes` 길이를 그대로 쓰지 않는 것은 칩 하나가 코드 여러 개로 풀릴 수 있어
 *   같은 시군구만 고른 경우의 동작이 달라질 수 있기 때문이다.
 * 교차 단위가 없으면 예전 조건(`leafList.length>=2 || riList.length>=2`)과 같다.
 */
export function regionDummyOption(
  leafList: string[],
  mergedRiList: RiPick[],
  analysisUnits: BuiltAnalysisUnit[],
  regionCodeLevel: BuiltAnalysisLevel | undefined,
): RegionDummyOption {
  if (mergedRiList.length >= 2) return "ri";
  const crossEup =
    regionCodeLevel === "eupmyeondong"
      ? analysisUnits.filter((u) => u.crossParent && u.level === "eupmyeondong").length
      : 0;
  if (leafList.length + crossEup >= 2) return "leaf";
  return null;
}
