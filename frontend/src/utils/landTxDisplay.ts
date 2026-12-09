import type { MatrixCellTransactionItem } from "../types";

export function formatLandTxContractDate(r: MatrixCellTransactionItem): string {
  const cd = r.contract_date?.slice(0, 10);
  if (cd) return cd;
  return `${r.contract_year}.${String(r.contract_month).padStart(2, "0")}`;
}

export function formatLandTxCell(value: string | null | undefined): string {
  const t = (value ?? "").trim();
  return t || "—";
}

/** 시군구·읍면동·동·리 — beopjungri가 eupmyeondong과 같으면 ri는 null(중복 표시 방지). */
export function landTxAdminCols(
  r: Pick<MatrixCellTransactionItem, "sigungu_name" | "eupmyeondong_name" | "beopjungri_name">,
): { sigungu: string | null; eupmyeondong: string | null; ri: string | null } {
  const sigungu = r.sigungu_name?.trim() || null;
  const eup = r.eupmyeondong_name?.trim() || null;
  const beop = r.beopjungri_name?.trim() || null;
  const ri =
    beop && eup && beop.localeCompare(eup, "ko", { sensitivity: "base" }) === 0 ? null : beop;
  return { sigungu, eupmyeondong: eup, ri };
}

/** regionDisplay.formatRegionHierarchyLabel 과 동일 dedupe — 한 줄 주소용 */
export function landTxAddressLine(
  r: Pick<MatrixCellTransactionItem, "sigungu_name" | "eupmyeondong_name" | "beopjungri_name">,
): string {
  const raw = [r.sigungu_name, r.eupmyeondong_name, r.beopjungri_name].map((s) =>
    String(s ?? "").trim(),
  );
  const seen = new Set<string>();
  const parts: string[] = [];
  for (const x of raw) {
    if (!x) continue;
    const k = x.toLowerCase();
    if (seen.has(k)) continue;
    seen.add(k);
    parts.push(x);
  }
  return parts.join(" ") || "—";
}

export function landTxContractSortKey(r: MatrixCellTransactionItem): number {
  if (r.contract_date) {
    const d = r.contract_date.slice(0, 10).replace(/-/g, "");
    const n = Number(d);
    if (Number.isFinite(n)) return n;
  }
  return r.contract_year * 100 + r.contract_month;
}

export type LandTxSortKey =
  | "contract_date"
  | "sigungu"
  | "eupmyeondong"
  | "ri"
  | "lot"
  | "zone_type"
  | "land_category"
  | "area"
  | "price"
  | "unit_price"
  | "road"
  | "partial"
  | "deal_type"
  | "trait_status"
  | "official_price"
  | "trait_asof";

export type LandTxSortDir = "asc" | "desc";

export function landTxSortValue(r: MatrixCellTransactionItem, key: LandTxSortKey): string | number | null {
  const admin = landTxAdminCols(r);
  switch (key) {
    case "contract_date":
      return landTxContractSortKey(r);
    case "sigungu":
      return admin.sigungu ?? "";
    case "eupmyeondong":
      return admin.eupmyeondong ?? "";
    case "ri":
      return admin.ri ?? "";
    case "lot":
      return r.lot_display?.trim() ?? "";
    case "zone_type":
      return r.zone_type?.trim() ?? "";
    case "land_category":
      return r.land_category?.trim() ?? "";
    case "area":
      return r.area_sqm ?? null;
    case "price":
      return r.total_price_10k;
    case "unit_price":
      return r.unit_price_per_sqm ?? null;
    case "road":
      return r.road_condition?.trim() ?? "";
    case "partial":
      return r.partial_ownership_label?.trim() ?? "";
    case "deal_type":
      return r.deal_type?.trim() ?? "";
    case "trait_status":
      return formatTraitStatus(r);
    case "official_price":
      return r.official_price_won ?? null;
    case "trait_asof":
      return r.trait_asof?.slice(0, 10) ?? "";
    default:
      return null;
  }
}

function formatWon(value: number): string {
  const digits = Number.isInteger(value) ? 0 : 1;
  return value.toLocaleString("ko-KR", { maximumFractionDigits: digits });
}

/** 보강을 켠 연결 행은 대장 지번을 호버로 보여 준다. 칸의 공개 번지는 그대로다. */
export function landTxLotHoverTitle(
  r: MatrixCellTransactionItem,
  enrich: boolean,
): string | undefined {
  const recovered = enrich ? r.recovered_lot?.trim() : "";
  if (recovered) {
    return r.trait_unverified ? `${recovered} · 검증 전` : recovered;
  }
  return r.lot_display?.trim() || undefined;
}

/** 보강 열. 행이 없으면 아직 계산 전이다. */
export function formatTraitStatus(r: MatrixCellTransactionItem): string {
  if (!r.trait_link_status) return "미계산";
  return r.trait_link_label?.trim() || r.trait_link_status;
}

export function formatTraitOfficialPrice(r: MatrixCellTransactionItem): string {
  if (!hasTraitOfficialPrice(r)) return "—";
  return formatWon(r.official_price_won!);
}

function hasTraitOfficialPrice(r: MatrixCellTransactionItem): boolean {
  return (r.trait_link_status === "exact" || r.trait_link_status === "label_normalized") &&
    (r.trait_price_status === "same_year" || r.trait_price_status === "previous_year") &&
    r.official_price_won != null && Number.isFinite(r.official_price_won) &&
    r.official_price_year != null && Number.isInteger(r.official_price_year);
}

export function formatTraitOfficialPriceYear(r: MatrixCellTransactionItem): string | null {
  return hasTraitOfficialPrice(r) ? `${r.official_price_year}년` : null;
}

export function formatTraitAsof(r: MatrixCellTransactionItem): string {
  return r.trait_asof?.slice(0, 10) || "—";
}

export function landTxFilterText(r: MatrixCellTransactionItem, key: LandTxSortKey): string {
  const v = landTxSortValue(r, key);
  if (v == null || v === "") return "";
  if (key === "contract_date") return formatLandTxContractDate(r);
  if (typeof v === "number") return String(v);
  return String(v);
}
