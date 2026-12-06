import type { BuiltTransactionRow } from "../types";

export function formatBuiltTxCell(value: string | null | undefined): string {
  const t = (value ?? "").trim();
  return t || "—";
}

export function formatBuiltTxContractDate(r: BuiltTransactionRow): string {
  if (r.contract_date) return r.contract_date;
  if (r.contract_year != null && r.contract_month != null) {
    return `${r.contract_year}-${String(r.contract_month).padStart(2, "0")}`;
  }
  return r.contract_year != null ? String(r.contract_year) : (r.trade_year_label ?? "—");
}

export function builtTxContractSortKey(r: BuiltTransactionRow): number {
  if (r.contract_date) {
    const d = r.contract_date.slice(0, 10).replace(/-/g, "");
    const n = Number(d);
    if (Number.isFinite(n)) return n;
  }
  if (r.contract_year != null && r.contract_month != null) {
    return r.contract_year * 100 + r.contract_month;
  }
  return r.contract_year ?? 0;
}

/** 시도·시군구·구/읍면동·읍면동·리·지번 (구 도시: addr3=구, addr4=읍면동, addr5=리) */
export function builtTxAdminCols(r: BuiltTransactionRow) {
  const sido = r.addr1?.trim() || null;
  const sigungu = r.addr2?.trim() || null;
  const guEup = r.addr3?.trim() || null;
  let dong = r.addr4?.trim() || null;
  let ri = r.addr5?.trim() || null;
  if (guEup && dong && guEup === dong) dong = null;
  if (ri && (ri === guEup || ri === dong)) ri = null;
  return {
    sido,
    sigungu,
    gu_eup: guEup,
    dong_ri: dong,
    ri,
    lot: builtTxLotDisplay(r).text,
  };
}

/** 구조 코드의 화면 표기. 요청값·더미 이름은 RC/SRC를 유지한다. */
export function structureGroupLabel(value?: string | null): string {
  const label = value?.trim() ?? "";
  if (label === "RC") return "철콘";
  if (label === "SRC") return "철골철콘";
  return label;
}

export function formatBuiltTxStructure(value?: string | null): string {
  return structureGroupLabel(value) || "—";
}

export interface BuiltTxLotDisplay {
  text: string | null;
  recovered: boolean;
  title?: string;
}

export function builtTxLotDisplay(r: BuiltTransactionRow): BuiltTxLotDisplay {
  const recovered = r.recovered_lot?.trim();
  const original = r.lot_number?.trim() || null;
  if (recovered) {
    return {
      text: recovered,
      recovered: true,
      title: `건축물대장 결합으로 복원한 지번입니다(추정). 신고 원자료: ${original ?? "없음"}`,
    };
  }
  return { text: original, recovered: false, title: original ?? undefined };
}

export function builtTxLotMatches(r: BuiltTransactionRow, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const display = builtTxLotDisplay(r);
  return [display.text, r.lot_number?.trim() || null].some((value) => value?.toLowerCase().includes(q));
}

export function builtTxHasRecoveredLot(rows: readonly BuiltTransactionRow[]): boolean {
  return rows.some((row) => builtTxLotDisplay(row).recovered);
}

/** 실거래 신고의 건축연도. 없으면 null. 대장 사용승인연도는 넣지 않는다. */
export function builtTxBuildingYear(r: BuiltTransactionRow): number | null {
  if (r.building_year != null) return r.building_year;
  if (r.contract_year != null && r.building_age != null) {
    return r.contract_year - Math.round(r.building_age);
  }
  return null;
}

export const APPROVE_YEAR_MARK = "실거래 건축연도가 없어 건축물대장 사용승인연도로 표시합니다.";

/** 목록에 보이는 연도. 실거래 건축연도가 없으면 대장 사용승인연도로 대체한다. */
export function builtTxDisplayedYear(r: BuiltTransactionRow): { year: number | null; substituted: boolean } {
  const ledger = builtTxBuildingYear(r);
  if (ledger != null) return { year: ledger, substituted: false };
  const approve = r.approve_year;
  if (approve != null && Number.isFinite(approve) && approve >= 1900 && approve <= 2100) {
    return { year: approve, substituted: true };
  }
  return { year: null, substituted: false };
}

export type BuiltTxSortKey =
  | "asset_type"
  | "contract_date"
  | "sido"
  | "sigungu"
  | "gu_eup"
  | "dong_ri"
  | "ri"
  | "lot"
  | "share"
  | "deal_type"
  | "road_name"
  | "zone_type"
  | "building_use"
  | "structure_group"
  | "assessed_land_price"
  | "price"
  | "gross_area"
  | "land_area"
  | "building_year"
  | "road_width"
  | "alloc_cost"
  | "alloc_life"
  | "alloc_land";

export type BuiltTxSortDir = "asc" | "desc";

const ASSET_LABELS: Record<string, string> = {
  commercial: "상업",
  factory: "공장",
  detached: "단독",
};

export function builtTxSortValue(
  r: BuiltTransactionRow,
  key: BuiltTxSortKey,
): string | number | null {
  const admin = builtTxAdminCols(r);
  switch (key) {
    case "asset_type":
      return ASSET_LABELS[r.asset_type] ?? r.asset_type;
    case "contract_date":
      return builtTxContractSortKey(r);
    case "sido":
      return admin.sido ?? "";
    case "sigungu":
      return admin.sigungu ?? "";
    case "gu_eup":
      return admin.gu_eup ?? "";
    case "dong_ri":
      return admin.dong_ri ?? "";
    case "ri":
      return admin.ri ?? "";
    case "lot":
      return builtTxLotDisplay(r).text ?? "";
    case "share":
      return r.is_partial_ownership ? "지분" : "—";
    case "deal_type":
      return r.deal_type?.trim() || "—";
    case "road_name":
      return r.road_name?.trim() || "";
    case "zone_type":
      return r.zone_type?.trim() || "—";
    case "building_use":
      return r.building_use?.trim() || "—";
    case "structure_group":
      return r.structure_group?.trim() || "—";
    case "assessed_land_price":
      return r.assessed_land_price ?? null;
    case "price":
      return r.price;
    case "gross_area":
      return r.gross_area ?? null;
    case "land_area":
      return r.land_area ?? null;
    case "building_year":
      return builtTxDisplayedYear(r).year;
    case "road_width":
      return r.road_width_label?.trim() || "—";
    case "alloc_cost":
    case "alloc_life":
    case "alloc_land":
      return null;
    default:
      return null;
  }
}
