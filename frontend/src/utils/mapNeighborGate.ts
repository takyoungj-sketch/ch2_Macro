/** 토지 지도 — 법정동·리 인접 추가 판정. 인접의 근거는 서버 `region_neighbors` 하나다. */

export type NeighborGateState = "loading" | "error" | "out_of_range" | "ready";

export const NEIGHBOR_GATE_MESSAGES = {
  loading: "인접 지역을 확인하는 중입니다.",
  error: "인접 지역을 확인하지 못했습니다. 잠시 뒤 다시 시도해 주세요.",
  out_of_range: "이 지역은 지도에서 인접 지역을 추가할 수 없습니다. 검색으로 추가해 주세요.",
  notNeighbor: "맞닿은 지역만 추가할 수 있습니다.",
} as const;

/**
 * 이웃 조회 → 상태. 현재 선택의 응답이 있으면(재조회 실패 포함) 그 응답을 따르고,
 * 응답이 없으면 실패인지 대기인지로 나눈다.
 */
export function neighborGateState(query: {
  data: { graph_ready: boolean } | undefined;
  isError: boolean;
}): NeighborGateState {
  if (query.data) return query.data.graph_ready === true ? "ready" : "out_of_range";
  return query.isError ? "error" : "loading";
}

export function neighborAddDecision(
  state: NeighborGateState,
  isNeighbor: boolean,
): { allowed: true } | { allowed: false; message: string } {
  switch (state) {
    case "loading":
    case "error":
    case "out_of_range":
      return { allowed: false, message: NEIGHBOR_GATE_MESSAGES[state] };
    case "ready":
      return isNeighbor
        ? { allowed: true }
        : { allowed: false, message: NEIGHBOR_GATE_MESSAGES.notNeighbor };
  }
}

/** 추가 메뉴를 연 시점의 선택 범위. */
export type AddMenuScope = { selectionKey: string; level: string | null | undefined };

/** 메뉴를 연 뒤 선택이나 레벨이 바뀌었으면 false — 그 메뉴로는 추가하지 않는다. */
export function addMenuScopeMatches(opened: AddMenuScope, now: AddMenuScope): boolean {
  return opened.selectionKey === now.selectionKey && (opened.level ?? null) === (now.level ?? null);
}

/** Selection 그래프 비교용 — 읍면동 레벨은 8자리, 법정동·리 레벨은 받은 코드 그대로. */
export function canonAdminCode(level: string | null | undefined, code: string): string {
  const c = code.trim();
  if (!c || level === "beopjungri") return c;
  if (c.length >= 8) return c.slice(0, 8);
  return c;
}

/** 법정동·리 레벨 요청에만 붙이는 혼합 표시 파라미터. */
export function mixParam(level: string): { mix?: "1" } {
  return level === "beopjungri" ? { mix: "1" } : {};
}
