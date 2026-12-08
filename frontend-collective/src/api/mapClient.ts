import axios from "axios";

import type { MapAdminLevel } from "../utils/mapRegionScope";
import { attachApiScreenHeader } from "@ch2/macro-shell/apiScreen";

const _API_TOKEN = (import.meta.env.VITE_API_TOKEN ?? "").trim();

/** /api/map — collective client 와 base 분리 */
const mapApi = axios.create({
  baseURL: "/api",
  headers: _API_TOKEN ? { "X-Api-Token": _API_TOKEN } : undefined,
});
attachApiScreenHeader(mapApi, "collective", "map");

const collectiveApi = axios.create({
  baseURL: "/api/collective",
  headers: _API_TOKEN ? { "X-Api-Token": _API_TOKEN } : undefined,
});
attachApiScreenHeader(collectiveApi, "collective", "map");

const commercialApi = axios.create({
  baseURL: "/api/collective/commercial",
  headers: _API_TOKEN ? { "X-Api-Token": _API_TOKEN } : undefined,
});
attachApiScreenHeader(commercialApi, "collective", "map");

export type MapConfigResponse = {
  vworld_configured: boolean;
  tile_base: string;
  neighbor_graph_ready?: boolean;
  neighbor_edge_count?: number;
};

export type MapNeighborsResponse = {
  level: string;
  codes: string[];
  neighbors_by_code: Record<string, string[]>;
  neighbor_codes: string[];
  graph_ready: boolean;
  edge_count: number;
};

export type MapBoundariesResponse = {
  level: MapAdminLevel;
  selected: string[];
  feature_collection: GeoJSON.FeatureCollection;
};

export type CollectiveMapResolveCodesResponse = {
  level: MapAdminLevel | null;
  selected_codes: string[];
  context_sido_code: string | null;
  context_sigungu_code: string | null;
  labels: Record<string, string>;
  has_selection: boolean;
};

export async function fetchMapConfig(): Promise<MapConfigResponse> {
  const { data } = await mapApi.get<MapConfigResponse>("/map/config");
  return data;
}

export async function fetchMapNeighbors(opts: {
  level: MapAdminLevel;
  codes: string[];
}): Promise<MapNeighborsResponse> {
  const params = new URLSearchParams();
  params.set("level", opts.level === "beopjungri" ? "beopjungri" : "eupmyeondong");
  for (const code of opts.codes) {
    const c = String(code ?? "").trim();
    if (c) params.append("codes", c);
  }
  const { data } = await mapApi.get<MapNeighborsResponse>("/map/neighbors", { params });
  return data;
}

export async function fetchMapBoundaries(opts: {
  level: MapAdminLevel;
  selected: string[];
  contextSidoCode?: string | null;
  contextSigunguCode?: string | null;
}): Promise<MapBoundariesResponse> {
  const params = new URLSearchParams();
  params.set("level", opts.level);
  for (const code of opts.selected) {
    const c = String(code ?? "").trim();
    if (c) params.append("selected", c);
  }
  if (opts.contextSidoCode) params.set("context_sido_code", opts.contextSidoCode);
  if (opts.contextSigunguCode) params.set("context_sigungu_code", opts.contextSigunguCode);
  const { data } = await mapApi.get<MapBoundariesResponse>("/map/boundaries", { params });
  return data;
}

// COL2-004: 주거 화면은 같은 인자를 App·지도·분석단위 훅이 각각 요청한다. 한 번만 보내고
// 결과를 함께 쓴다. 보관 시간은 호출처 react-query staleTime(30초)과 같고, 실패는 남기지 않는다.
// 비주거(commercial) 요청은 그대로 둔다.
const RESOLVE_REUSE_MS = 30_000;
const resolveShared = new Map<string, { until: number; request: Promise<CollectiveMapResolveCodesResponse> }>();

function shareResolveRequest(
  key: string,
  send: () => Promise<CollectiveMapResolveCodesResponse>,
): Promise<CollectiveMapResolveCodesResponse> {
  const now = Date.now();
  for (const [k, v] of resolveShared) {
    if (v.until <= now) resolveShared.delete(k);
  }
  const hit = resolveShared.get(key);
  if (hit) return hit.request;
  const entry = { until: Number.POSITIVE_INFINITY, request: send() };
  resolveShared.set(key, entry);
  entry.request.then(
    () => { entry.until = Date.now() + RESOLVE_REUSE_MS; },
    () => { resolveShared.delete(key); },
  );
  return entry.request;
}

export async function fetchCollectiveMapResolveCodes(opts: {
  assetType?: string;
  addr1?: string;
  addr2?: string;
  gu?: string[];
  leaf?: string[];
  riPick?: string[];
  /** 집합상가·공장 — /api/collective/commercial/regions/resolve-codes */
  commercial?: boolean;
}): Promise<CollectiveMapResolveCodesResponse> {
  const params = new URLSearchParams();
  if (opts.assetType) params.set("asset_type", opts.assetType);
  if (opts.addr1) params.set("addr1", opts.addr1);
  if (opts.addr2) params.set("addr2", opts.addr2);
  for (const g of opts.gu ?? []) {
    if (g.trim()) params.append("gu", g.trim());
  }
  for (const l of opts.leaf ?? []) {
    if (l.trim()) params.append("leaf", l.trim());
  }
  for (const r of opts.riPick ?? []) {
    if (r.trim()) params.append("ri_pick", r.trim());
  }
  const api = opts.commercial ? commercialApi : collectiveApi;
  const url = `/regions/resolve-codes?${params.toString()}`;
  const send = async () => (await api.get<CollectiveMapResolveCodesResponse>(url)).data;
  return opts.commercial ? send() : shareResolveRequest(url, send);
}

export async function lookupCollectiveRegionCode(opts: {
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
  if (opts.level) params.level = opts.level;
  if (opts.eup) params.eup = opts.eup;
  const { data } = await collectiveApi.get("/regions/lookup-code", { params });
  return data;
}

export function vworldSatelliteTileUrl(apiKey: string): string {
  return `https://api.vworld.kr/req/wmts/1.0.0/${encodeURIComponent(apiKey)}/Satellite/{z}/{y}/{x}.jpeg`;
}

export type CommercialRoadGeocodeRequest = {
  addr1: string;
  addr2: string;
  road_name: string;
  addr3?: string | null;
  addr4?: string | null;
  cluster_key?: string | null;
  label?: string | null;
};

export type CommercialRoadGeocodeResponse = {
  ok: boolean;
  query: string;
  longitude: number | null;
  latitude: number | null;
  matched_name: string | null;
  category: string | null;
  label: string | null;
  cluster_key: string | null;
  error: string | null;
};

export async function geocodeCommercialRoad(
  body: CommercialRoadGeocodeRequest,
): Promise<CommercialRoadGeocodeResponse> {
  const { data } = await commercialApi.post<CommercialRoadGeocodeResponse>(
    "/roads/geocode",
    {
      addr1: body.addr1,
      addr2: body.addr2,
      road_name: body.road_name,
      addr3: body.addr3 || undefined,
      addr4: body.addr4 || undefined,
      cluster_key: body.cluster_key || undefined,
      label: body.label || undefined,
    },
  );
  return data;
}

export type CommercialRoadMapPointInput = {
  cluster_key: string;
  label: string;
  addr1: string;
  addr2: string;
  road_name: string;
  addr3?: string | null;
  addr4?: string | null;
};

export type CommercialRoadMapPointsResponse = {
  points: Array<{
    cluster_key: string;
    label: string;
    longitude: number;
    latitude: number;
  }>;
  unresolved: string[];
};

export type CommercialRoadLineRequest = CommercialRoadGeocodeRequest & {
  longitude?: number | null;
  latitude?: number | null;
  west?: number | null;
  south?: number | null;
  east?: number | null;
  north?: number | null;
  admin_level?: "sigungu" | "eupmyeondong";
  admin_code?: string;
};

export type CommercialRoadLineResponse = {
  ok: boolean;
  road_name: string;
  layer: string;
  feature_collection: GeoJSON.FeatureCollection;
  matched_count: number;
  error: string | null;
  label_point?: [number, number] | null;
};

export async function fetchCommercialRoadLine(
  body: CommercialRoadLineRequest,
): Promise<CommercialRoadLineResponse> {
  const { data } = await commercialApi.post<CommercialRoadLineResponse>(
    "/roads/line",
    {
      addr1: body.addr1,
      addr2: body.addr2,
      road_name: body.road_name,
      addr3: body.addr3 || undefined,
      addr4: body.addr4 || undefined,
      cluster_key: body.cluster_key || undefined,
      label: body.label || undefined,
      longitude: body.longitude ?? undefined,
      latitude: body.latitude ?? undefined,
      west: body.west ?? undefined,
      south: body.south ?? undefined,
      east: body.east ?? undefined,
      north: body.north ?? undefined,
      admin_level: body.admin_level,
      admin_code: body.admin_code,
    },
  );
  return data;
}

export type RoadViewport = [number, number, number, number];
export type CommercialViewportRoads = {
  lines: Array<{ cluster_key: string; geometry: GeoJSON.FeatureCollection; label_point: [number, number] | null }>;
  truncated: boolean;
  unavailable: number;
};

export async function fetchCommercialViewportRoads(
  clusterKeys: string[], bounds: RoadViewport, signal?: AbortSignal,
): Promise<CommercialViewportRoads> {
  const { data } = await commercialApi.post<CommercialViewportRoads>(
    "/roads/viewport-lines", { cluster_keys: clusterKeys, bounds }, { signal },
  );
  return data;
}

export async function fetchCommercialRoadMapPoints(
  roads: CommercialRoadMapPointInput[],
  cachedOnly = false,
): Promise<CommercialRoadMapPointsResponse> {
  const { data } = await commercialApi.post<CommercialRoadMapPointsResponse>(
    "/roads/map-points",
    { roads: roads.slice(0, 100) },
    cachedOnly ? { params: { cached_only: true } } : undefined,
  );
  return data;
}

export type CollectiveBuildingGeocodeRequest = {
  addr1: string;
  addr2: string;
  jibun_address?: string | null;
  road_address?: string | null;
  building_key?: string | null;
  label?: string | null;
};

export type CollectiveBuildingGeocodeResponse = {
  ok: boolean;
  query: string;
  longitude: number | null;
  latitude: number | null;
  matched_name: string | null;
  category: string | null;
  label: string | null;
  building_key: string | null;
  error: string | null;
};

export type CollectiveBuildingMapPointInput = {
  building_key: string;
  label: string;
  addr1: string;
  addr2: string;
  jibun_address?: string | null;
  road_address?: string | null;
};

export type CollectiveBuildingMapPointsResponse = {
  points: Array<{
    building_key: string;
    label: string;
    longitude: number;
    latitude: number;
  }>;
  unresolved: string[];
};

export async function fetchCollectiveBuildingMapPoints(
  buildings: CollectiveBuildingMapPointInput[],
  cachedOnly = false,
): Promise<CollectiveBuildingMapPointsResponse> {
  const { data } = await collectiveApi.post<CollectiveBuildingMapPointsResponse>(
    "/buildings/map-points",
    { buildings: buildings.slice(0, 100) },
    cachedOnly ? { params: { cached_only: true } } : undefined,
  );
  return data;
}

export async function geocodeCollectiveBuilding(
  body: CollectiveBuildingGeocodeRequest,
): Promise<CollectiveBuildingGeocodeResponse> {
  const { data } = await collectiveApi.post<CollectiveBuildingGeocodeResponse>(
    "/buildings/geocode",
    {
      addr1: body.addr1,
      addr2: body.addr2,
      jibun_address: body.jibun_address || undefined,
      road_address: body.road_address || undefined,
      building_key: body.building_key || undefined,
      label: body.label || undefined,
    },
  );
  return data;
}
