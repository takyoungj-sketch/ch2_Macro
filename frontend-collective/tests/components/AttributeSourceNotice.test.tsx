import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ATTRIBUTE_SOURCE_NOTICE } from "../../src/components/BuildingDetailModal";

test("IMP-030 속성 출처: 새 문구 원문 그대로, 옛 문구는 없음", () => {
  assert.equal(
    ATTRIBUTE_SOURCE_NOTICE,
    "단지 속성은 K-apt 및 인터넷 검색 자료 등을 기반으로 일부 자동 보강되었습니다. 실제 현황과 다르거나 동일 시공사의 명칭이 다르게 표시될 수 있으므로 중요한 판단 시 별도 확인하시기 바랍니다.",
  );
  // 시험은 앱 폴더에서 실행한다(npm run test:components)
  const source = readFileSync("src/components/BuildingDetailModal.tsx", "utf8");
  assert.ok(source.includes("summary: ATTRIBUTE_SOURCE_NOTICE"));
  assert.ok(!source.includes("없는 값은 인터넷에서 구했습니다"));
  assert.ok(!source.includes("인터넷 값의 정확성은 보장하지 못합니다"));
});
