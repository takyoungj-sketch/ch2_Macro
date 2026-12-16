import { AnalysisHelpPanel, createReadableHelpContent, type AnalysisExplain } from "@ch2/analysis-help";
import { RENT_TX_COUNT_NOTICE } from "../utils/rentHelpPresentation";

const RentHelpContent = createReadableHelpContent(() => undefined);

export const RENT_TX_COUNT_EXPLAIN: AnalysisExplain = {
  spec_id: "rent.transaction_count",
  spec_version: "1",
  title: "거래건수 안내",
  summary: RENT_TX_COUNT_NOTICE,
  interpretation: [],
  limitations: [],
};

/**
 * 상세창 머리의 「거래 N건」 옆 도움말.
 * 머리 글자 영역은 클릭을 받지 않으므로 버튼만 다시 켠다. 도움말 창(포털)에서 누른 것이
 * 상세창 끌기로 이어지지 않도록 pointerdown 을 여기서 멈춘다.
 */
export default function RentTxCountHelp() {
  return (
    <span className="pointer-events-auto ml-1 inline-flex align-middle" onPointerDown={(e) => e.stopPropagation()}>
      <AnalysisHelpPanel
        explain={RENT_TX_COUNT_EXPLAIN}
        title={RENT_TX_COUNT_EXPLAIN.title}
        hideMetadata
        className="!h-4 !w-4 !text-[10px]"
        content={<RentHelpContent explain={RENT_TX_COUNT_EXPLAIN} />}
      />
    </span>
  );
}
