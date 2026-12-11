import { test } from "node:test";
import assert from "node:assert/strict";
import { MAP_ERROR_CLEAR_MS, MAP_ZOOM_HINT_TEXT, shouldShowMapZoomHint } from "../../src/utils/mapZoomHint";

const BASE = { combinedMap: true, zoom: 12, labelZoom: 14.5, buildingCount: 3, roadCount: 0 };

test("COL2-005 확대 안내: 라벨 기준 경계 14.49 / 14.5", () => {
  assert.equal(shouldShowMapZoomHint({ ...BASE, zoom: 14.49 }), true);
  assert.equal(shouldShowMapZoomHint({ ...BASE, zoom: 14.5 }), false);
  assert.equal(shouldShowMapZoomHint({ ...BASE, zoom: 16 }), false);
});

test("COL2-005 확대 안내: 공개 집합 화면(combinedMap 거짓)에는 없음", () => {
  assert.equal(shouldShowMapZoomHint({ ...BASE, combinedMap: false }), false);
  assert.equal(shouldShowMapZoomHint({ ...BASE, combinedMap: false, zoom: 8, roadCount: 5 }), false);
});

test("COL2-005 확대 안내: 단지·도로 후보가 없으면 없음, 하나라도 있으면 표시", () => {
  assert.equal(shouldShowMapZoomHint({ ...BASE, buildingCount: 0, roadCount: 0 }), false);
  assert.equal(shouldShowMapZoomHint({ ...BASE, buildingCount: 0, roadCount: 2 }), true);
  assert.equal(shouldShowMapZoomHint({ ...BASE, buildingCount: 1, roadCount: 0 }), true);
});

test("COL2-005 확대 안내: 확대 값을 아직 모르면 없음", () => {
  assert.equal(shouldShowMapZoomHint({ ...BASE, zoom: null }), false);
  assert.equal(shouldShowMapZoomHint({ ...BASE, zoom: undefined }), false);
  assert.equal(shouldShowMapZoomHint({ ...BASE, zoom: Number.NaN }), false);
});

test("COL2-005 문구·오류 유지 시간", () => {
  assert.equal(MAP_ZOOM_HINT_TEXT, "확대하면 단지·도로가 보입니다");
  assert.ok(!MAP_ZOOM_HINT_TEXT.includes("모두"));
  assert.equal(MAP_ERROR_CLEAR_MS, 5000);
});
