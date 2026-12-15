import type { MapAdminLevel } from "./mapRegionScope";

/** 지도 화면 범위 — 어느 선택에서 잡은 범위인지(key)와 함께 둔다. */
export type MapViewport = { key: string; bbox: string };

/**
 * 경계를 새로 요청할 화면 폭·높이(도) 상한. 큰 쪽이 이 값을 넘으면 요청하지 않는다.
 * IMP-021 실측(청주·서울·영양)으로 정한 값: 가장 큰 응답이 압축 전 약 6.1MB, 레이어당 447개(VWorld 상한 1,000개).
 */
export const MAX_VIEWPORT_SPAN_DEG: Record<MapAdminLevel, number> = {
  beopjungri: 0.2,
  eupmyeondong: 0.2,
  sigungu: 0.4,
  sido: 0.4,
};

/** 선택을 가리키는 키(레벨 + 선택 코드). 선택이 없으면 빈 문자열. */
export function viewportScopeKey(level: MapAdminLevel | null, selectedCodes: readonly string[]): string {
  if (!level || selectedCodes.length === 0) return "";
  return [level, ...selectedCodes].join("|");
}

/** 지금 선택에서 잡은 범위일 때만 bbox 를 쓴다. 다른 선택의 범위면 null(= bbox 없는 context 요청). */
export function bboxForScope(viewport: MapViewport | null, scopeKey: string): string | null {
  return viewport && scopeKey && viewport.key === scopeKey ? viewport.bbox : null;
}

/** "서,남,동,북" 의 폭·높이가 레벨 한도를 넘는가. 한도와 같으면 넘지 않은 것. 못 읽으면 넘은 것으로 본다. */
export function isViewportTooWide(level: MapAdminLevel, bboxParam: string): boolean {
  const [west, south, east, north] = bboxParam.split(",").map(Number);
  const span = Math.max(east! - west!, north! - south!);
  // 좌표 뺄셈 오차(1e-13 수준)로 한도와 같은 값이 넘은 것으로 나오지 않게 한다.
  return !(span <= MAX_VIEWPORT_SPAN_DEG[level] + 1e-9);
}
