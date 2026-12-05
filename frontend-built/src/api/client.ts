import axios from "axios";
import { filenameFromContentDisposition, saveBlobAsFile } from "../utils/downloadBlob";
import type {
  Addr3Option,
  BuiltFilterMeta,
  BuiltTransactionListResponse,
  ProfileTwinNeighborsResponse,
  RegionOption,
  RegionStructure,
  RegressionRunRequest,
  RegressionRunResponse,
  RegressionCoverageResponse,
  RegressionPredictRequest,
  RegressionPredictResponse,
  RegressionSelectionRequest,
  RegressionSuggestResponse,
  RegressionCompareResponse,
  RegressionScopeResponse,
  RegressionRecommendResponse,
  SimilarityRequest,
  SimilarityResponse,
  ScopeSampleFilterResponse,
} from "../types";
import { attachApiScreenHeader } from "@ch2/macro-shell/apiScreen";
import { conflictDetail } from "../utils/regressionConflict";

const _API_TOKEN = (import.meta.env.VITE_API_TOKEN ?? "").trim();
const api = axios.create({
  baseURL: "/api/built",
  headers: _API_TOKEN ? { "X-Api-Token": _API_TOKEN } : undefined,
});
attachApiScreenHeader(api, "built", "main");
api.interceptors.response.use(undefined, (error: unknown) => {
  const detail = conflictDetail(error);
  if (detail && error instanceof Error) error.message = detail;
  return Promise.reject(error);
});
// Regional Profile은 복합(built)과 별도 도메인 API — /api/built가 아니라 /api 루트.
const profileApi = axios.create({
  baseURL: "/api",
  headers: _API_TOKEN ? { "X-Api-Token": _API_TOKEN } : undefined,
});
attachApiScreenHeader(profileApi, "built", "main");

export interface TransactionQueryParams {
  asset_type?: string;
  addr1?: string;
  addr2?: string;
  addr3_list?: string[];
  addr4_list?: string[];
  ri_pick?: string[];
  region_codes?: string[];
  region_code_level?: "eupmyeondong" | "beopjungri";
  region_addrs?: string[];
  zone_types?: string[];
  building_uses?: string[];
  road_width_labels?: string[];
  gross_area_min?: number;
  gross_area_max?: number;
  land_area_min?: number;
  land_area_max?: number;
  building_age_min?: number;
  building_age_max?: number;
  road_code_min?: number;
  road_code_max?: number;
  contract_year_from?: number;
  contract_year_to?: number;
  as_of_month?: string;
  window_years?: number;
  page?: number;
  page_size?: number;
}

function toSearchParams(params: TransactionQueryParams): string {
  const sp = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value == null || value === "") return;
    if (
      (key === "addr3_list" ||
        key === "addr4_list" ||
        key === "ri_pick" ||
        key === "region_codes" ||
        key === "region_addrs" ||
        key === "zone_types" ||
        key === "building_uses" ||
        key === "road_width_labels") &&
      Array.isArray(value)
    ) {
      value.forEach((v) => sp.append(key, v));
      return;
    }
    sp.append(key, String(value));
  });
  return sp.toString();
}

export async function fetchFilterMeta(): Promise<BuiltFilterMeta> {
  const { data } = await api.get<BuiltFilterMeta>("/meta/filters");
  return data;
}

export async function fetchRegionStructure(
  addr1: string,
  addr2: string,
  assetType?: string,
): Promise<RegionStructure> {
  const { data } = await api.get<RegionStructure>("/regions/structure", {
    params: { addr1, addr2, asset_type: assetType },
  });
  return data;
}

export async function fetchAddr2(addr1: string, assetType?: string): Promise<string[]> {
  const { data } = await api.get<string[]>("/regions/addr2", {
    params: { addr1, asset_type: assetType },
  });
  return data;
}

export type RegionChipScopeParams = Omit<
  TransactionQueryParams,
  "page" | "page_size" | "addr1" | "addr2" | "addr3_list" | "addr4_list" | "ri_pick"
>;

export async function fetchAddr3WithCounts(
  addr1: string,
  addr2: string,
  assetType?: string,
  scope?: RegionChipScopeParams,
  namesOnly = false,
): Promise<Addr3Option[]> {
  const qs = toSearchParams({
    ...(namesOnly ? {} : scope),
    addr1,
    addr2,
    asset_type: assetType,
  });
  const extra = namesOnly ? "names_only=true" : "with_counts=true";
  const { data } = await api.get<Addr3Option[]>(`/regions/addr3?${qs}&${extra}`);
  return data;
}

export async function fetchLeafRegions(
  addr1: string,
  addr2: string,
  guList: string[],
  assetType?: string,
  scope?: RegionChipScopeParams,
  namesOnly = false,
): Promise<RegionOption[]> {
  const sp = new URLSearchParams(
    toSearchParams({
      ...(namesOnly ? {} : scope),
      addr1,
      addr2,
      asset_type: assetType,
    }),
  );
  guList.forEach((g) => sp.append("addr3_list", g));
  if (namesOnly) sp.set("names_only", "true");
  const { data } = await api.get<RegionOption[]>(`/regions/leaf?${sp.toString()}`);
  return data;
}

export async function fetchRiRegions(
  addr1: string,
  addr2: string,
  opts: {
    leafLevel: string;
    addr3List?: string[];
    addr4List?: string[];
    assetType?: string;
    scope?: RegionChipScopeParams;
  },
): Promise<RegionOption[]> {
  const sp = new URLSearchParams(
    toSearchParams({
      ...opts.scope,
      addr1,
      addr2,
      asset_type: opts.assetType,
    }),
  );
  sp.set("leaf_level", opts.leafLevel);
  (opts.addr3List ?? []).forEach((v) => sp.append("addr3_list", v));
  (opts.addr4List ?? []).forEach((v) => sp.append("addr4_list", v));
  const { data } = await api.get<RegionOption[]>(`/regions/ri?${sp.toString()}`);
  return data;
}

export async function lookupBuiltRegionCode(opts: {
  assetType?: string;
  addr1?: string;
  addr2?: string;
  leaf?: string;
  code?: string;
  level?: "eupmyeondong" | "beopjungri";
  eup?: string;
}): Promise<{
  code: string | null;
  level: string;
  addr1?: string | null;
  addr2?: string | null;
  leaf?: string | null;
}> {
  const params: Record<string, string> = {};
  if (opts.addr1) params.addr1 = opts.addr1;
  if (opts.addr2) params.addr2 = opts.addr2;
  if (opts.leaf) params.leaf = opts.leaf;
  if (opts.code) params.code = opts.code;
  if (opts.assetType) params.asset_type = opts.assetType;
  if (opts.level) params.level = opts.level;
  if (opts.eup) params.eup = opts.eup;
  const { data } = await api.get<{
    code: string | null;
    level: string;
    addr1?: string | null;
    addr2?: string | null;
    leaf?: string | null;
  }>("/regions/lookup-code", { params });
  return data;
}

export async function fetchScopeSampleFilters(params: {
  asset_type?: string;
  addr1?: string;
  addr2?: string;
  addr3_list?: string[];
  addr4_list?: string[];
  ri_pick?: string[];
  region_codes?: string[];
  region_code_level?: "eupmyeondong" | "beopjungri";
  region_addrs?: string[];
  contract_year_from?: number;
  contract_year_to?: number;
  as_of_month?: string;
  window_years?: number;
}): Promise<ScopeSampleFilterResponse> {
  const sp = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value == null || value === "") return;
    if (
      (key === "addr3_list" ||
        key === "addr4_list" ||
        key === "ri_pick" ||
        key === "region_codes" ||
        key === "region_addrs") &&
      Array.isArray(value)
    ) {
      value.forEach((v) => sp.append(key, v));
      return;
    }
    sp.append(key, String(value));
  });
  const { data } = await api.get<ScopeSampleFilterResponse>(`/filters/scope?${sp.toString()}`);
  return data;
}

export async function fetchTransactions(params: TransactionQueryParams) {
  const qs = toSearchParams(params);
  const { data } = await api.get<BuiltTransactionListResponse>(`/transactions?${qs}`);
  return data;
}

const BUILT_TX_FETCH_PAGE = 500;
const BUILT_TX_LOAD_CAP = 5000;

/** 거래목록 모달: 필터·정렬용 전체 로드 (API page_size 상한 500). */
export async function fetchAllBuiltTransactions(
  params: Omit<TransactionQueryParams, "page" | "page_size">,
): Promise<BuiltTransactionListResponse & { truncated?: boolean }> {
  const first = await fetchTransactions({ ...params, page: 1, page_size: BUILT_TX_FETCH_PAGE });
  if (first.total <= first.items.length || first.items.length >= BUILT_TX_LOAD_CAP) {
    return { ...first, truncated: first.total > first.items.length };
  }
  const all = [...first.items];
  let page = 2;
  while (all.length < first.total && all.length < BUILT_TX_LOAD_CAP) {
    const next = await fetchTransactions({ ...params, page, page_size: BUILT_TX_FETCH_PAGE });
    all.push(...next.items);
    if (next.items.length === 0) break;
    page += 1;
  }
  return {
    ...first,
    items: all,
    page: 1,
    page_size: all.length,
    truncated: all.length < first.total,
  };
}

/** 거래목록 CSV(UTF-8 BOM) — 목록 API와 동일 필터·전체 건 */
export async function downloadBuiltTransactionsCsv(
  params: Omit<TransactionQueryParams, "page" | "page_size">,
): Promise<void> {
  const qs = toSearchParams(params);
  const response = await api.get<Blob>(`/transactions/export?${qs}`, { responseType: "blob" });
  const filename = filenameFromContentDisposition(
    response.headers["content-disposition"],
    "built_transactions.csv",
  );
  saveBlobAsFile(response.data, filename);
}

export async function rankSimilarity(
  body: SimilarityRequest,
  signal?: AbortSignal,
): Promise<SimilarityResponse> {
  const { data } = await api.post<SimilarityResponse>("/similarity/rank", body, { signal });
  return data;
}

export async function runRegression(body: RegressionRunRequest) {
  const { data } = await api.post<RegressionRunResponse>("/regression/run", body);
  return data;
}

export async function fetchRegressionCoverage(
  body: RegressionRunRequest,
  signal?: AbortSignal,
) {
  const { data } = await api.post<RegressionCoverageResponse>(
    "/regression/coverage",
    body,
    { signal },
  );
  return data;
}

/** analysis_scope SSOT — 기본 통계·모형 추천 공통 scope (R0). */
export async function resolveRegressionScope(body: RegressionRunRequest) {
  const { data } = await api.post<RegressionScopeResponse>("/regression/scope", body);
  return data;
}

export async function recommendRegression(
  body: RegressionSelectionRequest,
  signal?: AbortSignal,
) {
  const { data } = await api.post<RegressionRecommendResponse>(
    "/regression/recommend",
    body,
    { signal },
  );
  return data;
}

export async function suggestRegression(body: RegressionSelectionRequest) {
  const { data } = await api.post<RegressionSuggestResponse>("/regression/suggest", body);
  return data;
}

export async function compareRegression(body: RegressionSelectionRequest) {
  const { data } = await api.post<RegressionCompareResponse>("/regression/compare", body);
  return data;
}

export async function predictRegression(body: RegressionPredictRequest) {
  const { data } = await api.post<RegressionPredictResponse>("/regression/predict", body);
  return data;
}

/** Regional Profile Twin(algo 21) 이웃 — 모형추천 Twin 후보용. */
export async function fetchProfileTwinNeighbors(
  level: "eupmyeondong" | "beopjungri",
  code: string,
  opts?: { topK?: number; twinProfile?: "general" | "built_commercial" },
): Promise<ProfileTwinNeighborsResponse> {
  const path = level === "beopjungri" ? `/regional-profile/twins-beop/${code}` : `/regional-profile/twins/${code}`;
  const preferred = opts?.twinProfile ?? "general";
  const load = async (twinProfile: "general" | "built_commercial") => {
    const { data } = await profileApi.get<ProfileTwinNeighborsResponse>(path, {
      params: {
        top_k: opts?.topK ?? 12,
        twin_profile: twinProfile,
      },
    });
    return data;
  };
  const first = await load(preferred);
  if ((first.neighbors?.length ?? 0) > 0 || preferred === "general") return first;
  return load("general");
}

export function twinProfileForBuiltAsset(assetType: string): "general" | "built_commercial" {
  const normalized = String(assetType || "").toLowerCase();
  if (normalized === "commercial" || normalized.includes("commercial")) {
    return "built_commercial";
  }
  return "general";
}
