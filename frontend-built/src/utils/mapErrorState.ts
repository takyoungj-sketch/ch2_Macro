// IMP-015: 지도 오류 문구 유지 시간과 상태 모양. 집합 허브(COL2-005 `mapZoomHint.ts`)와 같은 이름·값·방식이다.

/** 지도 오류 문구를 보여 주는 시간(ms). 같은 문구가 다시 세워져도 이 시간부터 다시 센다. */
export const MAP_ERROR_CLEAR_MS = 5_000;

export type MapErrorState = { text: string };

/** 문구를 세울 때마다 새 객체를 만든다 → 같은 문구도 effect가 다시 돌아 5초를 다시 센다. null/빈 문자열은 지움. */
export function mapErrorStateOf(text: string | null): MapErrorState | null {
  return text ? { text } : null;
}
