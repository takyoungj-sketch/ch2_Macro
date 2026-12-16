import { test } from "node:test";
import assert from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
import RentTxCountHelp, { RENT_TX_COUNT_EXPLAIN } from "../../src/components/RentTxCountHelp";
import { RENT_HELP_COPY, RENT_TX_COUNT_NOTICE } from "../../src/utils/rentHelpPresentation";

const TEXT = "동일 조건의 복수 계약이 하나의 거래로 집계되거나, 원천자료에서 삭제·정정된 일부 거래가 남아 있을 수 있습니다. 거래건수 및 가격 통계는 참고자료로 활용하시기 바랍니다.";

test("IMP-030 거래건수 안내: 목록 전세보증금·월세에서 접히지 않는 자리에만 원문 그대로", () => {
  assert.equal(RENT_TX_COUNT_NOTICE, TEXT);
  const withNotice = Object.keys(RENT_HELP_COPY).filter((id) => JSON.stringify(RENT_HELP_COPY[id]).includes(TEXT));
  assert.deepEqual(withNotice, ["jeonse_deposit", "monthly_rent_mean"]);
  for (const id of withNotice) {
    // 도움말은 interpretation 앞 3개, limitations 앞 2개까지만 펼치지 않고 보여 준다.
    assert.equal(RENT_HELP_COPY[id].interpretation.length, 3);
    assert.ok(RENT_HELP_COPY[id].interpretation.slice(0, 3).includes(TEXT));
    assert.equal(RENT_HELP_COPY[id].limitations.length, 2);
    assert.ok(!RENT_HELP_COPY[id].limitations.includes(TEXT));
  }
  assert.ok(!JSON.stringify(RENT_HELP_COPY.sale_unit_mean).includes(TEXT));
});

test("IMP-030 거래건수 안내: 상세창 도움말은 같은 상수를 쓰고 버튼 클릭이 켜져 있다", () => {
  assert.equal(RENT_TX_COUNT_EXPLAIN.title, "거래건수 안내");
  assert.equal(RENT_TX_COUNT_EXPLAIN.summary, RENT_TX_COUNT_NOTICE);
  const html = renderToStaticMarkup(<RentTxCountHelp />);
  assert.ok(html.includes('aria-label="거래건수 안내"'));
  assert.ok(html.includes("pointer-events-auto"));
});
