import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import ShareNotice from "../../src/components/ShareNotice";
import { COLLECTIVE_SHARE_NOTICE } from "../../src/constants/shareNotice";

const ORIGINAL =
  "집합상가·집합공장 통계에는 지분 거래가 포함되어 있고, 도로명이 없는 일부 거래는 빠져 있습니다. 숙박시설 지분 거래가 많은 지역은 ㎡당 단가가 일반 거래와 크게 다를 수 있습니다. 개선 작업을 준비하고 있습니다.";

test("지분 거래 안내 문구는 원문과 글자까지 같다", () => {
  assert.equal(COLLECTIVE_SHARE_NOTICE, ORIGINAL);
  assert.ok(renderToStaticMarkup(<ShareNotice />).includes(ORIGINAL));
});

test("집합 앱과 프로필 앱의 상수가 같다", () => {
  // 묶인 결과 파일은 frontend-collective/.component-tests-tmp 에 있다
  const read = (app: string) =>
    readFileSync(resolve(import.meta.dirname, "..", "..", app, "src", "constants", "shareNotice.ts"), "utf8").replace(/\r\n/g, "\n");
  assert.equal(read("frontend-profile"), read("frontend-collective"));
  assert.ok(read("frontend-profile").includes(ORIGINAL));
});

test("어두운 화면 글자색을 함께 적고, 휴대폰은 기존 글 모양을 쓴다", () => {
  const html = renderToStaticMarkup(<ShareNotice />);
  assert.ok(html.includes("dark:text-amber-300"));
  assert.ok(!html.includes("bg-white/"));
  assert.ok(renderToStaticMarkup(<ShareNotice mobile />).includes('class="ch2-field-note"'));
});
