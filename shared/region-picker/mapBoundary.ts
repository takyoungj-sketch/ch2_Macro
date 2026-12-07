export type MapBoundaryKind = "ri" | "dong" | "eupmyeon" | "unknown";

export type MapBoundaryProperties = {
  ch2_selectable?: unknown;
  ch2_kind?: unknown;
};

export function mapBoundaryAddability(
  properties: MapBoundaryProperties | null | undefined,
): { allowed: boolean; message?: string } {
  if (!properties || properties.ch2_selectable !== false) {
    return { allowed: true };
  }
  if (properties.ch2_kind === "eupmyeon") {
    return { allowed: false, message: "읍·면 전체는 추가할 수 없습니다. 리를 골라 주세요." };
  }
  return { allowed: false, message: "이 지역은 분석에 쓸 수 없는 행정코드라 추가할 수 없습니다." };
}
