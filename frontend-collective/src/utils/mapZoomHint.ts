// COL2-005: 집합2 지도 확대 안내 조건과 지도 오류 문구 유지 시간.
// 라벨 기준 값(PRICE_LABEL_ZOOM 등)은 허브에 그대로 두고, 여기서는 받은 기준과만 비교한다.

export const MAP_ZOOM_HINT_TEXT = "확대하면 단지·도로가 보입니다";

/** 지도 오류 문구를 보여 주는 시간(ms). 같은 문구가 다시 세워져도 이 시간부터 다시 센다. */
export const MAP_ERROR_CLEAR_MS = 5_000;

export type MapZoomHintInput = {
  combinedMap: boolean;
  zoom: number | null | undefined;
  labelZoom: number;
  buildingCount: number;
  roadCount: number;
};

/** 집합2(combinedMap)에서 확대가 라벨 기준보다 낮고 단지·도로 후보가 있을 때만 안내한다. */
export function shouldShowMapZoomHint({ combinedMap, zoom, labelZoom, buildingCount, roadCount }: MapZoomHintInput): boolean {
  if (!combinedMap) return false;
  if (zoom == null || !Number.isFinite(zoom)) return false;
  if (buildingCount <= 0 && roadCount <= 0) return false;
  return zoom < labelZoom;
}
