// IMP-015: 임대 추가 메뉴 경합(확인 때 재판정) · 인접 수 중복 계산 · 오류 문구 5초 재시작 조건
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  ALREADY_SELECTED_MESSAGE,
  addMenuConfirmDecision,
  adjacencyBlockMessage,
  countAdjacentRegions,
  selectionBlockMessage,
} from "../../src/utils/mapAddMenuGuard";
import { MAP_ERROR_CLEAR_MS, mapErrorStateOf } from "../../src/utils/mapErrorState";
import { canonAdminCode } from "../../src/utils/mapRegionScope";

const GRAPH_MSG = "인접한 지역만 추가할 수 있습니다. (위상 이웃만 선택 가능)";
const FALLBACK_MSG = "인접한 지역만 추가할 수 있습니다. (맞닿은 구역을 선택해 주세요)";
const SIGUNGU_MSG = "같은 시군구의 인접 지역만 추가할 수 있습니다.";
const WOLGOK = "4311331034"; // 월곡리(선택됨)
const GUAM = "4311231032"; // 구암리(선택으로 바뀐 뒤)
const SUUI = "4311312300"; // 수의동(메뉴 대상)

type Kind = "leaf" | "ri";
type Case = {
  kind: Kind;
  opened: { selectionKey: string; level: string | null; code: string };
  now: { selectionKey: string; level: string | null };
  selected: Set<string>;
  sameSigungu: boolean;
  graphReady: boolean;
  neighbors: Set<string>;
  fallback?: boolean;
  listed: boolean; // scope.leafList / scope.riPick에 이미 있음
  spy?: { n: number };
};

/** 임대 허브 `confirmAddRegion`과 같은 순서: 범위 비교 → 이미 선택 → 같은 시군구 → 인접 → 읍면동/리 중복. */
function confirm(c: Case) {
  return addMenuConfirmDecision(c.opened, c.now, [
    () => selectionBlockMessage({ already: c.selected.has(c.opened.code), count: c.selected.size }),
    () => (c.sameSigungu ? null : SIGUNGU_MSG),
    () =>
      adjacencyBlockMessage({
        graphReady: c.graphReady,
        inGraph: c.neighbors.has(c.opened.code),
        fallbackAdjacent: () => {
          if (c.spy) c.spy.n += 1;
          return c.fallback ?? true;
        },
        graphMessage: GRAPH_MSG,
        fallbackMessage: FALLBACK_MSG,
      }),
    () => (c.listed ? ALREADY_SELECTED_MESSAGE : null),
  ]);
}

function baseCase(kind: Kind): Case {
  return {
    kind,
    opened: { selectionKey: WOLGOK, level: kind === "ri" ? "beopjungri" : "eupmyeondong", code: SUUI },
    now: { selectionKey: WOLGOK, level: kind === "ri" ? "beopjungri" : "eupmyeondong" },
    selected: new Set([WOLGOK]),
    sameSigungu: true,
    graphReady: true,
    neighbors: new Set([SUUI]),
    listed: false,
  };
}

for (const kind of ["leaf", "ri"] as const) {
  test(`IMP-015 임대 ${kind} (a) 선택이나 레벨이 연 시점과 다르면 추가하지 않고 메뉴만 닫는다(문구 없음)`, () => {
    const b = baseCase(kind);
    assert.deepEqual(confirm({ ...b, now: { ...b.now, selectionKey: GUAM } }), { action: "close" });
    assert.deepEqual(confirm({ ...b, now: { ...b.now, level: "sigungu" } }), { action: "close" });
    assert.deepEqual(
      confirm({ ...b, now: { ...b.now, selectionKey: GUAM }, selected: new Set([SUUI]), neighbors: new Set(), listed: true }),
      { action: "close" },
    );
  });

  test(`IMP-015 임대 ${kind} (b) 같은 키에서 이미 선택됨·시군구·비이웃·목록 중복이면 추가 안 함 + 열 때와 같은 문구`, () => {
    const b = baseCase(kind);
    assert.deepEqual(confirm({ ...b, selected: new Set([WOLGOK, SUUI]) }), { action: "block", message: "이미 선택된 지역입니다." });
    assert.deepEqual(confirm({ ...b, sameSigungu: false }), { action: "block", message: SIGUNGU_MSG });
    assert.deepEqual(confirm({ ...b, neighbors: new Set([GUAM]) }), { action: "block", message: GRAPH_MSG });
    assert.deepEqual(confirm({ ...b, listed: true }), { action: "block", message: "이미 선택된 지역입니다." });
  });

  test(`IMP-015 임대 ${kind} (b) 확인 순서와 대체 판정`, () => {
    const b = baseCase(kind);
    const all: Case = { ...b, selected: new Set([SUUI]), sameSigungu: false, neighbors: new Set(), listed: true };
    assert.equal((confirm(all) as { message: string }).message, "이미 선택된 지역입니다.");
    assert.equal((confirm({ ...all, selected: new Set() }) as { message: string }).message, SIGUNGU_MSG);
    assert.equal((confirm({ ...all, selected: new Set(), sameSigungu: true }) as { message: string }).message, GRAPH_MSG);
    assert.equal((confirm({ ...all, selected: new Set(), sameSigungu: true, graphReady: true, neighbors: new Set([SUUI]) }) as { message: string }).message, "이미 선택된 지역입니다.");
    const spy = { n: 0 };
    assert.deepEqual(confirm({ ...b, spy }), { action: "add" });
    assert.equal(spy.n, 0);
    assert.deepEqual(confirm({ ...b, graphReady: false, neighbors: new Set(), fallback: false, spy }), { action: "block", message: FALLBACK_MSG });
    assert.equal(spy.n, 1);
  });

  test(`IMP-015 임대 ${kind} (c) 정상이면 추가한다`, () => {
    assert.deepEqual(confirm(baseCase(kind)), { action: "add" });
  });
}

test("IMP-015 임대 인접 수(선택가능 N): 같은 지역의 10자리·8자리가 섞여도 지역 수로 센다", () => {
  const dong = ["4311312200", "43113122", "4311312300", "43113123", "4311312300"];
  assert.equal(countAdjacentRegions("eupmyeondong", dong, canonAdminCode), 2);
  assert.equal(countAdjacentRegions("beopjungri", ["4311331034", "4311331034", "4311312300"], canonAdminCode), 2);
  assert.equal(countAdjacentRegions("eupmyeondong", undefined, canonAdminCode), 0);
});

test("IMP-015 임대 오류 문구: 같은 문구를 다시 세우면 새 객체(5초 재시작 조건)", () => {
  const a = mapErrorStateOf("이미 선택된 지역입니다.");
  const b = mapErrorStateOf("이미 선택된 지역입니다.");
  assert.deepEqual(a, b);
  assert.notStrictEqual(a, b);
  assert.equal(mapErrorStateOf(null), null);
  assert.equal(mapErrorStateOf(""), null);
  assert.equal(MAP_ERROR_CLEAR_MS, 5000);
});
