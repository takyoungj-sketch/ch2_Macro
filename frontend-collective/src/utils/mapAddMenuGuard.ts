// IMP-015: 지도 허브 "추가 메뉴" 확인 때 다시 보는 판정과 인접 수 계산.
// 토지 허브(IMP-014 2b fix2)와 같은 방식이다. 메뉴를 열 때 쓰는 판정(이미 선택·상한·인접)을
// 그대로 함수로 빼서, 메뉴를 열 때와 확인할 때 같은 함수를 부른다. 새 판정은 만들지 않는다.
// 앱마다 같은 내용의 파일을 둔다(`shared/`는 건드리지 않는다).

/** 추가 메뉴를 연 시점의 선택 범위. */
export type AddMenuScope = { selectionKey: string; level: string | null | undefined };

/** 메뉴를 연 뒤 선택이나 레벨이 바뀌었으면 false — 그 메뉴로는 추가하지 않는다. */
export function addMenuScopeMatches(opened: AddMenuScope, now: AddMenuScope): boolean {
  return opened.selectionKey === now.selectionKey && (opened.level ?? null) === (now.level ?? null);
}

export const ALREADY_SELECTED_MESSAGE = "이미 선택된 지역입니다.";

/** 이미 선택됨 → 선택 상한 순서. 막히면 그 문구, 아니면 null. `max`가 없으면 상한은 보지 않는다. */
export function selectionBlockMessage(input: {
  already: boolean;
  count: number;
  max?: number;
}): string | null {
  if (input.already) return ALREADY_SELECTED_MESSAGE;
  if (input.max != null && input.count >= input.max) return `선택 지역은 최대 ${input.max}개까지입니다.`;
  return null;
}

/**
 * 인접 여부. 이웃 그래프를 쓸 수 있으면 그래프로, 아니면 폴백(도형 맞닿음)으로 본다.
 * 폴백은 비싸므로 함수로 받아 그래프를 못 쓸 때만 부른다.
 */
export function adjacencyBlockMessage(input: {
  graphReady: boolean;
  inGraph: boolean;
  fallbackAdjacent: () => boolean;
  graphMessage: string;
  fallbackMessage: string;
}): string | null {
  if (input.graphReady) return input.inGraph ? null : input.graphMessage;
  return input.fallbackAdjacent() ? null : input.fallbackMessage;
}

export type AddMenuConfirmDecision =
  | { action: "close" }
  | { action: "block"; message: string }
  | { action: "add" };

/**
 * `confirmAddRegion`의 확인 순서.
 * (a) 연 시점과 지금의 선택·레벨이 다르면 추가하지 않고 메뉴만 닫는다(문구 없음).
 * (b) 같으면 `checks`를 메뉴를 열 때와 같은 순서로 지금 상태에서 다시 돌려, 처음 막힌 문구를 돌려준다.
 */
export function addMenuConfirmDecision(
  opened: AddMenuScope,
  now: AddMenuScope,
  checks: ReadonlyArray<() => string | null>,
): AddMenuConfirmDecision {
  if (!addMenuScopeMatches(opened, now)) return { action: "close" };
  for (const check of checks) {
    const message = check();
    if (message) return { action: "block", message };
  }
  return { action: "add" };
}

/**
 * 인접 후보 수 — 이웃 코드를 `canon`(canonAdminCode)으로 바꾼 뒤 중복을 뺀 개수.
 * 포함 여부 판정용 집합은 원래 모양과 canon 모양을 둘 다 넣지만, 화면 수는 이 값으로 센다.
 */
export function countAdjacentRegions(
  level: string | null | undefined,
  codes: ReadonlyArray<string> | null | undefined,
  canon: (level: string | null | undefined, code: string) => string,
): number {
  const set = new Set<string>();
  for (const code of codes ?? []) {
    const c = canon(level, code);
    if (c) set.add(c);
  }
  return set.size;
}
