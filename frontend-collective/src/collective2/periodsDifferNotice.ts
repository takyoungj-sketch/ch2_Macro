import { COMMERCIAL_KIND_LABELS, type CommercialAssetKind } from "../utils/commercialAssetTypes";

/** 주거와 켜 둔 비주거 유형의 집계기간이 다를 때 보여 줄 문장. */
export function periodsDifferNotice(commercialKinds: CommercialAssetKind[]): string {
  const names = commercialKinds.map((kind) => COMMERCIAL_KIND_LABELS[kind]).join("·");
  return `주거와 ${names}의 실제 집계기간이 다릅니다. 각각의 상세에서 기간을 확인하세요.`;
}
