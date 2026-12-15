import booleanDisjoint from "@turf/boolean-disjoint";
import booleanIntersects from "@turf/boolean-intersects";
import booleanTouches from "@turf/boolean-touches";
import bbox from "@turf/bbox";
import { feature as turfFeature, polygon as turfPolygon } from "@turf/helpers";
import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import MapGL, { Layer, NavigationControl, Source, type MapLayerMouseEvent, type MapRef } from "react-map-gl/maplibre";
import "maplibre-gl/dist/maplibre-gl.css";

import {
  boundsToBboxParam,
  fetchMapBoundaries,
  fetchMapConfig,
  fetchMapNeighbors,
  vworldSatelliteTileUrl,
} from "../api/mapClient";
import { clampMapMenuPos } from "@ch2/macro-shell";
import {
  isMapSetupUnavailable,
  mapBoundaryAddability,
  shouldShowNeighborStatus,
} from "@ch2/region-picker";
import { REGIONS_CATALOG_QUERY_KEY } from "../constants/regionsCatalog";
import { MAX_PAID_LEAF_BEOPJUNGRI_PICK } from "../constants/tierPickLimits";
import { fetchRegions } from "../api/client";
import { useAppStore } from "../store";
import {
  featureAdminCode,
  resolveMapSelectionState,
} from "../utils/mapRegionScope";
import {
  NEIGHBOR_GATE_MESSAGES,
  addMenuScopeMatches,
  canonAdminCode,
  neighborAddDecision,
  neighborGateState,
} from "../utils/mapNeighborGate";
import { boundsFromGeoJson, applySelectionFitBounds } from "../utils/mapFitBounds";
import { MAP_ERROR_CLEAR_MS, mapErrorStateOf, type MapErrorState } from "../utils/mapErrorState";
import {
  bboxForScope,
  isViewportTooWide,
  viewportScopeKey,
  type MapViewport,
} from "../utils/mapViewport";
import { paidSubSigunguSelectionsCount } from "../utils/regionTier";

export type MapPanelMode = "normal" | "expanded" | "collapsed";

type Props = {
  fillHeight?: boolean;
  mapPanelMode?: MapPanelMode;
  onExpand?: () => void;
  onCollapse?: () => void;
  onNormal?: () => void;
};

const VWORLD_KEY = (import.meta.env.VITE_VWORLD_API_KEY ?? "").trim();

type ContextMenuState = {
  x: number;
  y: number;
  code: string;
  label: string;
  /** 메뉴를 연 시점의 선택 키·레벨 — 확인 때 지금과 다르면 추가하지 않는다. */
  selectionKey: string;
  level: string;
};

/** 동일 레벨 행정구역 — 경계 접촉·미세 겹침을 인접으로 인정 */
function shortRegionLabel(props: Record<string, unknown> | null | undefined): string {
  if (!props) return "";
  const candidates = [
    props.li_kor_nm,
    props.emd_kor_nm,
    props.sig_kor_nm,
    props.ctp_kor_nm,
    props.full_nm,
  ];
  for (const c of candidates) {
    if (c == null) continue;
    const s = String(c).trim();
    if (!s) continue;
    // full_nm 은 "충청북도 청주시 … 가경동" → 마지막 토큰만
    if (c === props.full_nm && s.includes(" ")) {
      const parts = s.split(/\s+/);
      return parts[parts.length - 1] ?? s;
    }
    return s;
  }
  return "";
}

function asLonLat(pt: unknown): [number, number] | null {
  if (!Array.isArray(pt) || pt.length < 2) return null;
  const lon = Number(pt[0]);
  const lat = Number(pt[1]);
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
  return [lon, lat];
}

function sanitizeRing(ring: unknown): [number, number][] | null {
  if (!Array.isArray(ring) || ring.length < 4) return null;
  const out: [number, number][] = [];
  for (const pt of ring) {
    const ll = asLonLat(pt);
    if (!ll) return null;
    out.push(ll);
  }
  return out;
}

/** MapLibre line 레이어가 MultiPolygon 을 깨뜨리는 경우가 있어 좌표를 숫자로 재구성 */
function sanitizePolygonGeometry(
  geometry: GeoJSON.Geometry | null | undefined,
): GeoJSON.Polygon | GeoJSON.MultiPolygon | null {
  if (!geometry) return null;
  if (geometry.type === "Polygon") {
    const rings: [number, number][][] = [];
    for (const ring of geometry.coordinates) {
      const s = sanitizeRing(ring);
      if (s) rings.push(s);
    }
    return rings.length ? { type: "Polygon", coordinates: rings } : null;
  }
  if (geometry.type === "MultiPolygon") {
    const polys: [number, number][][][] = [];
    for (const poly of geometry.coordinates) {
      if (!Array.isArray(poly)) continue;
      const rings: [number, number][][] = [];
      for (const ring of poly) {
        const s = sanitizeRing(ring);
        if (s) rings.push(s);
      }
      if (rings.length) polys.push(rings);
    }
    return polys.length ? { type: "MultiPolygon", coordinates: polys } : null;
  }
  return null;
}

function polygonGeometryToOutline(
  geometry: GeoJSON.Polygon | GeoJSON.MultiPolygon,
): GeoJSON.LineString | GeoJSON.MultiLineString | null {
  const lines: [number, number][][] = [];
  if (geometry.type === "Polygon") {
    for (const ring of geometry.coordinates) lines.push(ring as [number, number][]);
  } else {
    for (const poly of geometry.coordinates) {
      for (const ring of poly) lines.push(ring as [number, number][]);
    }
  }
  if (lines.length === 0) return null;
  if (lines.length === 1) return { type: "LineString", coordinates: lines[0]! };
  return { type: "MultiLineString", coordinates: lines };
}

function ringBboxCenter(ring: [number, number][]): [number, number] | null {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const [x, y] of ring) {
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
  }
  if (!Number.isFinite(minX) || !Number.isFinite(minY)) return null;
  return [(minX + maxX) / 2, (minY + maxY) / 2];
}

/** 폴리곤 라벨용 앵커 — MultiPolygon 은 가장 큰 파트 중심 */
function polygonLabelPoint(
  geometry: GeoJSON.Polygon | GeoJSON.MultiPolygon,
): [number, number] | null {
  if (geometry.type === "Polygon") {
    const ring = geometry.coordinates[0] as [number, number][] | undefined;
    return ring ? ringBboxCenter(ring) : null;
  }
  let best: [number, number] | null = null;
  let bestArea = -1;
  for (const poly of geometry.coordinates) {
    const ring = poly[0];
    if (!ring?.length) continue;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const [x, y] of ring) {
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
    }
    const area = (maxX - minX) * (maxY - minY);
    if (area > bestArea) {
      bestArea = area;
      best = [(minX + maxX) / 2, (minY + maxY) / 2];
    }
  }
  return best;
}

/** 동일 레벨 행정구역 — 경계 접촉·미세 틈(~120m)까지 인접으로 인정 */
function isAdjacentToAnySelected(
  clicked: GeoJSON.Feature,
  selectedFeatures: GeoJSON.Feature[],
  padDeg = 0.0011,
): boolean {
  if (selectedFeatures.length === 0) return true;
  if (!clicked.geometry) return false;
  try {
    const clickedFeat = turfFeature(clicked.geometry);
    const [w, s, e, n] = bbox(clickedFeat);
    const clickedPad = turfPolygon([
      [
        [w - padDeg, s - padDeg],
        [e + padDeg, s - padDeg],
        [e + padDeg, n + padDeg],
        [w - padDeg, n + padDeg],
        [w - padDeg, s - padDeg],
      ],
    ]);
    for (const sel of selectedFeatures) {
      if (!sel.geometry) continue;
      const selFeat = turfFeature(sel.geometry);
      if (booleanTouches(selFeat, clickedFeat)) return true;
      if (!booleanDisjoint(selFeat, clickedFeat)) return true;
      // 법정리 등 VWorld 경계 틈 — bbox 버퍼 교차로 보완
      if (booleanIntersects(selFeat, clickedPad)) return true;
    }
  } catch {
    return false;
  }
  return false;
}

function pickFeatureAtPoint(
  map: ReturnType<NonNullable<MapRef["getMap"]>>,
  point: { x: number; y: number },
  layerIds: string[],
  pad = 10,
): GeoJSON.Feature | null {
  const layers = layerIds.filter((id) => Boolean(map.getLayer(id)));
  if (layers.length === 0) return null;
  const box: [[number, number], [number, number]] = [
    [point.x - pad, point.y - pad],
    [point.x + pad, point.y + pad],
  ];
  const hits = map.queryRenderedFeatures(box, { layers });
  const first = hits[0];
  if (!first) return null;
  return {
    type: "Feature",
    geometry: first.geometry as GeoJSON.Geometry,
    properties: (first.properties ?? {}) as Record<string, unknown>,
  };
}

export default function RegionMapHub({
  fillHeight = false,
  mapPanelMode = "normal",
  onExpand,
  onCollapse,
  onNormal,
}: Props) {
  const mapRef = useRef<MapRef | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const viewMode = useAppStore((s) => s.viewMode);
  const tierSelection = useAppStore((s) => s.tierSelection);
  const addPickedBeopjungri = useAppStore((s) => s.addPickedBeopjungri);
  const mergePickedEupmyeondongCodes = useAppStore((s) => s.mergePickedEupmyeondongCodes);
  const mergePickedSigunguCodes = useAppStore((s) => s.mergePickedSigunguCodes);
  const mergePickedSidoCodes = useAppStore((s) => s.mergePickedSidoCodes);

  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null);
  // IMP-015: 세울 때마다 새 객체라 같은 문구도 5초를 다시 센다. 기존 지우는 곳(setMapError(null))은 그대로.
  const [mapErrorState, setMapErrorState] = useState<MapErrorState | null>(null);
  const setMapError = useCallback((text: string | null) => setMapErrorState(mapErrorStateOf(text)), []);
  const mapError = mapErrorState?.text ?? null;
  useEffect(() => {
    if (!mapErrorState) return;
    const timer = window.setTimeout(() => setMapErrorState(null), MAP_ERROR_CLEAR_MS);
    return () => window.clearTimeout(timer);
  }, [mapErrorState]);
  const [mapReady, setMapReady] = useState(false);
  /** Display SSOT — 현재 지도 viewport. 잡은 선택과 묶어 두고, 선택이 다르면 쓰지 않는다. */
  const [viewport, setViewport] = useState<MapViewport | null>(null);
  /** 사용자가 움직여 한도를 넘긴 선택 키 — 안내 한 줄용 */
  const [tooWideKey, setTooWideKey] = useState<string | null>(null);
  const viewBboxTimerRef = useRef<number | null>(null);
  const settleTimerRef = useRef<number | null>(null);
  const lastFitKeyRef = useRef("");
  /** 첫 이동이 끝난 선택 키 — 지금 선택과 같을 때만 viewport 를 넣는다. */
  const settledKeyRef = useRef<string | null>(null);
  /** 첫 이동 뒤 사용자가 직접 움직였는가(아직 viewport 판정에 쓰지 않은 것) */
  const userMovedRef = useRef(false);
  const labelLayerRef = useRef<HTMLDivElement | null>(null);
  const labelNodesRef = useRef<Map<string, { el: HTMLSpanElement; lng: number; lat: number }>>(
    new Map(),
  );

  const { data: regions = [] } = useQuery({
    queryKey: REGIONS_CATALOG_QUERY_KEY,
    queryFn: () => fetchRegions(),
    staleTime: 6 * 60 * 60 * 1000,
  });

  const mapScope = useMemo(() => resolveMapSelectionState(tierSelection, regions), [tierSelection, regions]);

  const selectionKey = mapScope.selectedCodes.join(",");

  const scopeKey = viewportScopeKey(mapScope.level, mapScope.selectedCodes);
  const viewBbox = bboxForScope(viewport, scopeKey);
  const mapCollapsed = mapPanelMode === "collapsed";
  // 타이머·지도 이벤트가 늦게 불려도 지금 선택과 접힘 상태로 판정한다.
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;
  const mapCollapsedRef = useRef(mapCollapsed);
  mapCollapsedRef.current = mapCollapsed;

  const clearViewportTimers = useCallback(() => {
    if (viewBboxTimerRef.current != null) window.clearTimeout(viewBboxTimerRef.current);
    if (settleTimerRef.current != null) window.clearTimeout(settleTimerRef.current);
    viewBboxTimerRef.current = null;
    settleTimerRef.current = null;
  }, []);

  useEffect(() => {
    // 선택 바뀌면 fit용으로 context 1회 → fit 후 viewport 로 전환
    clearViewportTimers();
    lastFitKeyRef.current = "";
    settledKeyRef.current = null;
    userMovedRef.current = false;
    setViewport(null);
    setTooWideKey(null);
    // 이전 선택에서 연 추가 메뉴는 닫는다.
    setContextMenu(null);
  }, [scopeKey, clearViewportTimers]);

  useEffect(() => clearViewportTimers, [clearViewportTimers]);

  useEffect(() => {
    // 첫 이동이 끝나기 전에 접으면 펼쳤을 때 실제 크기로 다시 이동한다.
    if (!mapCollapsed || settledKeyRef.current === scopeKeyRef.current) return;
    clearViewportTimers();
    lastFitKeyRef.current = "";
  }, [mapCollapsed, clearViewportTimers]);

  const configQ = useQuery({
    queryKey: ["map-config"],
    queryFn: fetchMapConfig,
    staleTime: 60_000,
  });

  const syncViewport = useCallback(() => {
    const map = mapRef.current?.getMap();
    const key = scopeKeyRef.current;
    if (!map || !mapScope.level || !key) return;
    // 첫 이동이 끝나기 전이거나 접혀 있으면(400×300 으로 잡힘) 화면 범위를 쓰지 않는다.
    if (settledKeyRef.current !== key || mapCollapsedRef.current) return;
    const userMoved = userMovedRef.current;
    userMovedRef.current = false;
    let bbox: string;
    try {
      bbox = boundsToBboxParam(map.getBounds());
    } catch {
      return;
    }
    if (isViewportTooWide(mapScope.level, bbox)) {
      // 새로 요청하지 않고 그려진 경계를 둔다. 안내는 사용자가 움직여 넘겼을 때만.
      if (userMoved) setTooWideKey(key);
      return;
    }
    setTooWideKey(null);
    setViewport({ key, bbox });
  }, [mapScope.level]);
  const syncViewportRef = useRef(syncViewport);
  syncViewportRef.current = syncViewport;

  const scheduleViewport = useCallback(() => {
    if (viewBboxTimerRef.current != null) window.clearTimeout(viewBboxTimerRef.current);
    viewBboxTimerRef.current = window.setTimeout(() => {
      viewBboxTimerRef.current = null;
      syncViewportRef.current();
    }, 280);
  }, []);

  const boundariesQ = useQuery({
    queryKey: [
      "map-boundaries",
      "v6-land-mix",
      mapScope.level,
      selectionKey,
      mapScope.contextSidoCode,
      mapScope.contextSigunguCode,
      viewBbox ?? "context-bootstrap",
    ],
    queryFn: () =>
      fetchMapBoundaries({
        level: mapScope.level!,
        selected: mapScope.selectedCodes,
        contextSidoCode: mapScope.contextSidoCode,
        contextSigunguCode: mapScope.contextSigunguCode,
        bbox: viewBbox,
      }),
    enabled: Boolean(mapScope.level && mapScope.hasSelection && configQ.data?.vworld_configured),
    staleTime: 0,
    placeholderData: (prev, prevQuery) => {
      if (!prev || !prevQuery?.queryKey) return prev;
      const pk = prevQuery.queryKey;
      const sameScope =
        pk[2] === mapScope.level &&
        pk[3] === selectionKey &&
        pk[4] === mapScope.contextSidoCode &&
        pk[5] === mapScope.contextSigunguCode;
      return sameScope ? prev : undefined;
    },
  });

  const neighborsQ = useQuery({
    queryKey: ["map-neighbors", "v2-land-mix", mapScope.level, selectionKey],
    queryFn: () =>
      fetchMapNeighbors({
        level: mapScope.level!,
        codes: mapScope.selectedCodes,
      }),
    enabled: Boolean(
      mapScope.hasSelection &&
        (mapScope.level === "eupmyeondong" || mapScope.level === "beopjungri") &&
        configQ.data?.vworld_configured,
    ),
    staleTime: 30_000,
  });
  const refetchNeighbors = neighborsQ.refetch;

  const neighborSelectableSet = useMemo(() => {
    const set = new Set<string>();
    for (const c of neighborsQ.data?.neighbor_codes ?? []) {
      set.add(canonAdminCode(mapScope.level, c));
      set.add(c);
    }
    return set;
  }, [neighborsQ.data?.neighbor_codes, mapScope.level]);

  // 법정동·리: 그래프만 쓴다(서버 graph_ready). 읍면동: 선택 코드에 이웃이 있을 때만 그래프, 아니면 turf.
  const isBeopjungriLevel = mapScope.level === "beopjungri";
  const gateState = neighborGateState(neighborsQ);
  const neighborGraphReady = isBeopjungriLevel
    ? gateState === "ready"
    : Boolean(
        neighborsQ.data?.graph_ready &&
          Object.values(neighborsQ.data?.neighbors_by_code ?? {}).some((arr) => (arr?.length ?? 0) > 0),
      );

  // 대기 안내는 조회가 끝나면 지운다.
  useEffect(() => {
    if (gateState === "loading") return;
    setMapErrorState((prev) => (prev?.text === NEIGHBOR_GATE_MESSAGES.loading ? null : prev));
  }, [gateState]);

  const geojson = boundariesQ.data?.feature_collection ?? null;

  const selectedSet = useMemo(() => new Set(mapScope.selectedCodes), [mapScope.selectedCodes]);
  const selectedCanonSet = useMemo(() => {
    const s = new Set<string>();
    for (const c of mapScope.selectedCodes) {
      s.add(canonAdminCode(mapScope.level, c));
      s.add(c);
    }
    return s;
  }, [mapScope.selectedCodes, mapScope.level]);

  const { fillGeoJson, outlineGeoJson, labelGeoJson } = useMemo((): {
    fillGeoJson: GeoJSON.FeatureCollection | null;
    outlineGeoJson: GeoJSON.FeatureCollection | null;
    labelGeoJson: GeoJSON.FeatureCollection | null;
  } => {
    if (!geojson || !mapScope.level) {
      return { fillGeoJson: null, outlineGeoJson: null, labelGeoJson: null };
    }

    const fillFeatures: GeoJSON.Feature[] = [];
    const outlineFeatures: GeoJSON.Feature[] = [];
    const labelFeatures: GeoJSON.Feature[] = [];

    for (const feat of geojson.features) {
      const props = (feat.properties ?? {}) as Record<string, unknown>;
      const code = featureAdminCode(props, mapScope.level!);
      const selected = Boolean(
        code &&
          (selectedSet.has(code) || selectedCanonSet.has(canonAdminCode(mapScope.level, code))),
      );
      const selectable = Boolean(
        code &&
          !selected &&
          neighborGraphReady &&
          (neighborSelectableSet.has(code) ||
            neighborSelectableSet.has(canonAdminCode(mapScope.level, code))),
      );
      const label =
        shortRegionLabel(props) ||
        (code && mapScope.labels[code]
          ? mapScope.labels[code].split(/\s+/).pop()
          : null) ||
        (code ? String(code) : "");
      const nextProps = {
        ...props,
        ch2_code: code ?? props.ch2_code ?? props.li_cd ?? null,
        ch2_selected: selected ? 1 : 0,
        ch2_selectable: props.ch2_selectable,
        ch2_neighbor_selectable: selectable ? 1 : 0,
        ch2_label: label,
      };

      const geom = sanitizePolygonGeometry(feat.geometry);
      if (!geom) continue;

      fillFeatures.push({
        type: "Feature",
        geometry: geom,
        properties: nextProps,
      });

      const outline = polygonGeometryToOutline(geom);
      if (outline) {
        outlineFeatures.push({
          type: "Feature",
          geometry: outline,
          properties: nextProps,
        });
      }

      const anchor = polygonLabelPoint(geom);
      if (anchor && label) {
        labelFeatures.push({
          type: "Feature",
          geometry: { type: "Point", coordinates: anchor },
          properties: nextProps,
        });
      }
    }

    return {
      fillGeoJson: { type: "FeatureCollection", features: fillFeatures },
      outlineGeoJson: { type: "FeatureCollection", features: outlineFeatures },
      labelGeoJson: { type: "FeatureCollection", features: labelFeatures },
    };
  }, [geojson, mapScope.level, mapScope.labels, selectedSet, selectedCanonSet, neighborGraphReady, neighborSelectableSet]);

  const hasSelectedGeom = useMemo(
    () =>
      Boolean(
        geojson?.features.some((f) => {
          const code = featureAdminCode(f.properties as Record<string, unknown>, mapScope.level!);
          if (!code) return false;
          return selectedSet.has(code) || selectedCanonSet.has(canonAdminCode(mapScope.level, code));
        }),
      ),
    [geojson, mapScope.level, selectedSet, selectedCanonSet],
  );
  // 요청이 실패했거나 응답에 선택 도형이 없어 첫 이동을 할 수 없는 상태
  const fitBlocked =
    mapScope.hasSelection && !boundariesQ.isFetching && (boundariesQ.isError || !hasSelectedGeom);

  const handleViewEnd = (evt: { originalEvent?: unknown }) => {
    if (evt.originalEvent) {
      userMovedRef.current = true;
      // 첫 이동을 할 수 없으면 사용자가 직접 움직인 화면부터 요청한다.
      if (fitBlocked) settledKeyRef.current = scopeKey;
    }
    scheduleViewport();
  };

  const fitToSelection = useCallback((): boolean => {
    const map = mapRef.current?.getMap();
    if (!map || !mapReady || !geojson || !mapScope.level) return false;

    const selectedFeats = geojson.features.filter((f) => {
      const code = featureAdminCode(f.properties as Record<string, unknown>, mapScope.level!);
      if (!code) return false;
      return selectedSet.has(code) || selectedCanonSet.has(canonAdminCode(mapScope.level, code));
    });
    const targetFc: GeoJSON.FeatureCollection = {
      type: "FeatureCollection",
      features: selectedFeats.length > 0 ? selectedFeats : geojson.features,
    };
    const bounds = boundsFromGeoJson(targetFc);
    if (!bounds) return false;

    const width = map.getContainer()?.clientWidth || containerRef.current?.clientWidth || 640;
    return applySelectionFitBounds(map, {
      bounds,
      containerWidthPx: width,
      level: mapScope.level,
      selectedCodes: mapScope.selectedCodes,
      targetCm: 20,
      duration: 650,
    });
  }, [geojson, mapReady, mapScope.level, mapScope.selectedCodes, selectedSet, selectedCanonSet]);

  // 선택은 바뀔 때만 fit. viewport 경계 재조회(dataUpdatedAt)로는 카메라를 되돌리지 않음.
  useEffect(() => {
    // 접혀 있으면 이동하지 않고, 펼치면 이 effect 가 다시 돈다.
    if (!mapReady || mapCollapsed || !scopeKey) return;
    // 선택 polygon이 아직 없으면(뷰포트 응답만) fit 보류
    if (!boundariesQ.isSuccess || !hasSelectedGeom) return;
    if (lastFitKeyRef.current === scopeKey) return;

    let frame = 0;
    const t = window.setTimeout(() => {
      frame = window.requestAnimationFrame(() => {
        // 이동하는 동안(크기 조정 이벤트 포함)에는 화면 범위를 넣지 않는다.
        settledKeyRef.current = null;
        userMovedRef.current = false;
        if (!fitToSelection()) {
          // 이동을 못 했으면 기록하지 않고, 사용자가 움직인 화면은 받을 수 있게 열어 둔다.
          settledKeyRef.current = scopeKey;
          return;
        }
        lastFitKeyRef.current = scopeKey;
        // 이동 이벤트가 없어도(이미 그 위치) 끝난 것으로 표시되게 타이머로 잰다.
        clearViewportTimers();
        settleTimerRef.current = window.setTimeout(() => {
          settleTimerRef.current = null;
          settledKeyRef.current = scopeKey;
          // 아직 움직이는 중이면 moveend 가 이어서 요청한다.
          if (!mapRef.current?.getMap().isMoving()) syncViewportRef.current();
        }, 700);
      });
    }, 80);
    return () => {
      window.clearTimeout(t);
      window.cancelAnimationFrame(frame);
    };
  }, [
    scopeKey,
    mapReady,
    mapCollapsed,
    boundariesQ.isSuccess,
    hasSelectedGeom,
    fitToSelection,
    clearViewportTimers,
  ]);

  useEffect(() => {
    if (!mapReady || mapPanelMode === "collapsed") return;
    const map = mapRef.current?.getMap();
    if (!map) return;
    const t = window.setTimeout(() => map.resize(), 80);
    return () => window.clearTimeout(t);
  }, [fillHeight, mapPanelMode, mapReady]);

  // 라벨: React setState 없이 DOM 위치만 갱신 (move 시 경계 레이어 재렌더/깜빡임 방지)
  useEffect(() => {
    if (!mapReady) return;
    const map = mapRef.current?.getMap();
    const layer = labelLayerRef.current;
    if (!map || !layer) return;

    const nodes = labelNodesRef.current;
    nodes.clear();
    layer.replaceChildren();

    const features = labelGeoJson?.features ?? [];
    for (const feat of features) {
      if (feat.geometry?.type !== "Point") continue;
      const coords = feat.geometry.coordinates;
      if (!Array.isArray(coords) || coords.length < 2) continue;
      const lng = Number(coords[0]);
      const lat = Number(coords[1]);
      if (!Number.isFinite(lng) || !Number.isFinite(lat)) continue;
      const props = (feat.properties ?? {}) as Record<string, unknown>;
      const text = String(props.ch2_label ?? "").trim();
      if (!text) continue;
      const key = String(props.ch2_code ?? `${text}-${lng.toFixed(5)}-${lat.toFixed(5)}`);
      const selected = Number(props.ch2_selected) === 1;
      const el = document.createElement("span");
      el.textContent = text;
      el.dataset.labelKey = key;
      el.className = selected
        ? "absolute left-0 top-0 whitespace-nowrap rounded bg-amber-300/95 px-1.5 py-0.5 text-[11px] font-bold leading-none text-slate-950 shadow-md ring-1 ring-amber-950/40"
        : "absolute left-0 top-0 whitespace-nowrap rounded bg-slate-950/80 px-1.5 py-0.5 text-[11px] font-bold leading-none text-white shadow-md ring-1 ring-white/70";
      el.style.textShadow = "0 1px 2px rgba(0,0,0,0.9)";
      el.style.willChange = "transform";
      layer.appendChild(el);
      nodes.set(key, { el, lng, lat });
    }

    const syncPositions = () => {
      const w = map.getCanvas().clientWidth;
      const h = map.getCanvas().clientHeight;
      for (const { el, lng, lat } of nodes.values()) {
        const p = map.project([lng, lat]);
        const visible = p.x >= -48 && p.y >= -24 && p.x <= w + 48 && p.y <= h + 24;
        el.style.display = visible ? "" : "none";
        if (!visible) continue;
        el.style.transform = `translate(${p.x}px, ${p.y}px) translate(-50%, -50%)`;
      }
    };

    syncPositions();
    map.on("move", syncPositions);
    map.on("zoom", syncPositions);
    map.on("resize", syncPositions);
    return () => {
      map.off("move", syncPositions);
      map.off("zoom", syncPositions);
      map.off("resize", syncPositions);
      nodes.clear();
      layer.replaceChildren();
    };
  }, [mapReady, labelGeoJson]);

  const tileUrl = useMemo(() => {
    if (VWORLD_KEY) return vworldSatelliteTileUrl(VWORLD_KEY);
    return undefined;
  }, []);

  const mapStyle = useMemo(
    () => ({
      version: 8 as const,
      sources: tileUrl
        ? {
            vworldSat: {
              type: "raster" as const,
              tiles: [tileUrl],
              tileSize: 256,
              attribution: "© VWorld",
            },
          }
        : {},
      layers: tileUrl
        ? [
            {
              id: "vworld-sat",
              type: "raster" as const,
              source: "vworldSat",
            },
          ]
        : [],
    }),
    [tileUrl],
  );

  const offerAddRegionAt = useCallback(
    (point: { x: number; y: number }, eventFeature?: GeoJSON.Feature | null) => {
      setContextMenu(null);

      if (!mapScope.level || !geojson) return;

      // 시·도·시군구는 복수 선택 불가 — 인접 추가 UX 차단
      if (mapScope.level === "sido" || mapScope.level === "sigungu") {
        setMapError("시군구 이상 복수지역 선택 불가.");
        return;
      }

      const map = mapRef.current?.getMap();
      const hitPad = isBeopjungriLevel ? 18 : 12;
      const rawFeat =
        eventFeature ??
        (map
          ? pickFeatureAtPoint(map, point, ["region-fill", "region-outline"], hitPad)
          : null);

      if (!rawFeat) {
        setMapError("추가할 행정구역을 지도에서 클릭·우클릭해 주세요.");
        return;
      }
      const code = featureAdminCode(rawFeat.properties as Record<string, unknown>, mapScope.level);
      if (!code) {
        setMapError("이 구역의 행정코드를 확인할 수 없습니다.");
        return;
      }
      if (selectedSet.has(code) || selectedCanonSet.has(canonAdminCode(mapScope.level, code))) {
        setMapError("이미 선택된 지역입니다.");
        return;
      }

      const polygonFeat =
        geojson.features.find((f) => {
          const c = featureAdminCode(f.properties as Record<string, unknown>, mapScope.level!);
          return c === code;
        }) ?? rawFeat;
      const addability = mapBoundaryAddability(
        polygonFeat.properties as Record<string, unknown>,
      );
      if (!addability.allowed) {
        setMapError(addability.message ?? "이 지역은 분석에 쓸 수 없는 행정코드라 추가할 수 없습니다.");
        return;
      }

      const canon = canonAdminCode(mapScope.level, code);
      const inNeighborGraph =
        neighborSelectableSet.has(code) || neighborSelectableSet.has(canon);
      if (mapScope.level === "beopjungri") {
        const decision = neighborAddDecision(gateState, inNeighborGraph);
        if (!decision.allowed) {
          // 실패 상태에서 다시 누르면 다시 조회한다.
          if (gateState === "error") void refetchNeighbors();
          setMapError(decision.message);
          return;
        }
      } else if (neighborGraphReady) {
        if (!inNeighborGraph) {
          setMapError(NEIGHBOR_GATE_MESSAGES.notNeighbor);
          return;
        }
      } else {
        // 읍면동 레벨에서 그래프가 없을 때의 turf 폴백
        const selectedFeatures = geojson.features.filter((f) => {
          const c = featureAdminCode(f.properties as Record<string, unknown>, mapScope.level!);
          if (!c) return false;
          return selectedSet.has(c) || selectedCanonSet.has(canonAdminCode(mapScope.level, c));
        });
        if (!isAdjacentToAnySelected(polygonFeat, selectedFeatures, 0.0012)) {
          setMapError(NEIGHBOR_GATE_MESSAGES.notNeighbor);
          return;
        }
      }

      const props = (polygonFeat.properties ?? rawFeat.properties) as Record<string, unknown>;
      const label =
        shortRegionLabel(props) ||
        mapScope.labels[code] ||
        String(props.full_nm ?? props.li_kor_nm ?? props.emd_kor_nm ?? code);
      setMapError(null);
      const pos = clampMapMenuPos(point.x, point.y, containerRef.current);
      setContextMenu({
        x: pos.x,
        y: pos.y,
        code,
        label,
        selectionKey,
        level: mapScope.level,
      });
    },
    [
      gateState,
      geojson,
      isBeopjungriLevel,
      mapScope.labels,
      mapScope.level,
      neighborGraphReady,
      neighborSelectableSet,
      refetchNeighbors,
      selectedCanonSet,
      selectedSet,
      selectionKey,
    ],
  );

  const handleContextMenu = useCallback(
    (evt: MapLayerMouseEvent) => {
      evt.preventDefault();
      evt.originalEvent?.preventDefault?.();
      const fromEvent = evt.features?.[0]
        ? ({
            type: "Feature" as const,
            geometry: evt.features[0].geometry as GeoJSON.Geometry,
            properties: (evt.features[0].properties ?? {}) as Record<string, unknown>,
          } satisfies GeoJSON.Feature)
        : null;
      offerAddRegionAt(evt.point, fromEvent);
    },
    [offerAddRegionAt],
  );

  const handleMapClick = useCallback(
    (evt: MapLayerMouseEvent) => {
      if (viewMode !== "paid") return;
      // 좌클릭으로도 인접 추가 (우클릭을 모르는 경우 대비)
      const fromEvent = evt.features?.[0]
        ? ({
            type: "Feature" as const,
            geometry: evt.features[0].geometry as GeoJSON.Geometry,
            properties: (evt.features[0].properties ?? {}) as Record<string, unknown>,
          } satisfies GeoJSON.Feature)
        : null;
      offerAddRegionAt(evt.point, fromEvent);
    },
    [offerAddRegionAt, viewMode],
  );

  const confirmAddRegion = useCallback(() => {
    if (!contextMenu || !mapScope.level) return;
    const { code } = contextMenu;
    setContextMenu(null);

    // 메뉴를 연 뒤 선택·레벨이 바뀌었으면 추가하지 않고 닫기만 한다.
    if (!addMenuScopeMatches(contextMenu, { selectionKey, level: mapScope.level })) return;

    if (mapScope.level === "beopjungri") {
      // 확인 시점의 이웃 상태로 다시 판정한다.
      const inNeighborGraph =
        neighborSelectableSet.has(code) ||
        neighborSelectableSet.has(canonAdminCode(mapScope.level, code));
      const decision = neighborAddDecision(gateState, inNeighborGraph);
      if (!decision.allowed) {
        setMapError(decision.message);
        return;
      }
      const subCount = paidSubSigunguSelectionsCount(tierSelection);
      if (subCount >= MAX_PAID_LEAF_BEOPJUNGRI_PICK) {
        setMapError(`시군구 미만 선택은 최대 ${MAX_PAID_LEAF_BEOPJUNGRI_PICK}곳까지입니다.`);
        return;
      }
      addPickedBeopjungri(code);
      return;
    }
    if (mapScope.level === "eupmyeondong") {
      const subCount = paidSubSigunguSelectionsCount(tierSelection);
      if (subCount >= MAX_PAID_LEAF_BEOPJUNGRI_PICK) {
        setMapError(`시군구 미만 선택은 최대 ${MAX_PAID_LEAF_BEOPJUNGRI_PICK}곳까지입니다.`);
        return;
      }
      mergePickedEupmyeondongCodes([code], regions);
      return;
    }
    if (mapScope.level === "sigungu") {
      const ok = mergePickedSigunguCodes([code], regions);
      if (!ok) setMapError("시·군·구는 한 번에 하나만 선택할 수 있습니다.");
      return;
    }
    if (mapScope.level === "sido") {
      const ok = mergePickedSidoCodes([code], regions);
      if (!ok) setMapError("추가하지 못했습니다. 시·도 칩 정책을 확인해 주세요.");
    }
  }, [
    addPickedBeopjungri,
    contextMenu,
    gateState,
    mapScope.level,
    mergePickedEupmyeondongCodes,
    mergePickedSigunguCodes,
    mergePickedSidoCodes,
    neighborSelectableSet,
    regions,
    selectionKey,
    tierSelection,
  ]);

  const showSetupHint = isMapSetupUnavailable(
    VWORLD_KEY,
    configQ.data?.vworld_configured,
    configQ.isError,
  );
  // 법정동·리는 응답의 이웃 수(리+동), 읍면동은 기존 비교 집합 크기.
  const neighborCandidateCount = isBeopjungriLevel
    ? (neighborsQ.data?.neighbor_codes.length ?? 0)
    : neighborSelectableSet.size;
  const showNeighborStatus = shouldShowNeighborStatus({
    hasSelection: viewMode === "paid" && mapScope.hasSelection,
    upperOnly: mapScope.level === "sido" || mapScope.level === "sigungu",
    neighborGraphReady,
    candidateCount: neighborCandidateCount,
    withinSelectionLimit:
      paidSubSigunguSelectionsCount(tierSelection) < MAX_PAID_LEAF_BEOPJUNGRI_PICK,
  });
  useEffect(() => {
    if (showSetupHint) {
      console.warn("VWorld map configuration is unavailable.");
    }
  }, [showSetupHint]);
  useEffect(() => {
    if (boundariesQ.isError) {
      console.warn("Map boundaries request failed.", boundariesQ.error);
    }
  }, [boundariesQ.error, boundariesQ.isError]);

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2 shrink-0">
        <p className="text-xs font-semibold text-slate-600 dark:text-slate-300">지도</p>
        <div className="flex items-center gap-2">
          {mapPanelMode === "collapsed" ? (
            <button
              type="button"
              onClick={onNormal}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700"
              aria-label="지도 펼치기"
            >
              <span aria-hidden>🗺</span>
              지도 펼치기
            </button>
          ) : (
            <>
              {mapPanelMode === "normal" ? (
                <button
                  type="button"
                  onClick={onExpand}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700"
                  aria-label="지도 확대"
                >
                  <span aria-hidden>⛶</span>
                  지도 확대
                </button>
              ) : (
                <button
                  type="button"
                  onClick={onNormal}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700"
                  aria-label="지도 기본 크기"
                >
                  기본 크기
                </button>
              )}
              <button
                type="button"
                onClick={onCollapse}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-800 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700"
                aria-label="지도 접기"
              >
                <span aria-hidden>⊟</span>
                지도 접기
              </button>
            </>
          )}
        </div>
      </div>

      <div
        ref={containerRef}
        className={`relative rounded-xl overflow-hidden border border-slate-200 dark:border-slate-700 bg-slate-200 dark:bg-slate-950 ${
          mapPanelMode === "collapsed" ? "hidden" : ""
        }`}
        style={
          mapPanelMode === "collapsed"
            ? undefined
            : fillHeight
              ? { height: "min(82vh, 52rem)" }
              : { height: "min(52vh, 28rem)" }
        }
      >
        {showSetupHint ? (
          <div className="absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-slate-600 dark:text-slate-300 bg-slate-100 dark:bg-slate-900 z-10">
            <div className="space-y-2 max-w-md">
              <p className="font-semibold">지도를 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.</p>
            </div>
          </div>
        ) : (
          <MapGL
            ref={mapRef}
            initialViewState={{ longitude: 127.8, latitude: 36.2, zoom: 6.8, pitch: 0, bearing: 0 }}
            style={{ width: "100%", height: "100%" }}
            mapStyle={mapStyle as never}
            dragPan
            dragRotate={false}
            touchPitch={false}
            pitchWithRotate={false}
            scrollZoom
            doubleClickZoom
            cooperativeGestures={false}
            maxPitch={0}
            onLoad={() => {
              const map = mapRef.current?.getMap();
              map?.dragRotate.disable();
              map?.touchPitch.disable();
              setMapReady(true);
            }}
            onMoveEnd={handleViewEnd}
            onZoomEnd={handleViewEnd}
            onContextMenu={handleContextMenu}
            onClick={handleMapClick}
            interactiveLayerIds={fillGeoJson ? ["region-fill", "region-outline"] : []}
          >
            <NavigationControl position="top-right" showCompass={false} />
            {fillGeoJson ? (
              <Source id="regions-fill" type="geojson" data={fillGeoJson}>
                <Layer
                  id="region-fill"
                  type="fill"
                  paint={{
                    // 선택은 면 채움이 아니라 노란 외곽선으로 강조 (클릭 hit 용 연한 면만)
                    "fill-color": "#64748b",
                    "fill-opacity": [
                      "case",
                      ["==", ["get", "ch2_selected"], 1],
                      isBeopjungriLevel ? 0.06 : 0.04,
                      isBeopjungriLevel ? 0.08 : 0.05,
                    ],
                    "fill-antialias": true,
                  }}
                />
              </Source>
            ) : null}
            {outlineGeoJson ? (
              <Source id="regions-outline" type="geojson" data={outlineGeoJson}>
                <Layer
                  id="region-outline-halo"
                  type="line"
                  filter={["==", ["get", "ch2_selected"], 1]}
                  layout={{ "line-cap": "round", "line-join": "round" }}
                  paint={{
                    "line-color": "#422006",
                    "line-opacity": 0.9,
                    "line-width": isBeopjungriLevel ? 8 : 7,
                  }}
                />
                <Layer
                  id="region-outline"
                  type="line"
                  layout={{ "line-cap": "round", "line-join": "round" }}
                  paint={{
                    "line-color": [
                      "case",
                      ["==", ["get", "ch2_selected"], 1],
                      "#facc15",
                      ["==", ["get", "ch2_neighbor_selectable"], 1],
                      "#f97316",
                      "#ea580c",
                    ],
                    "line-width": [
                      "case",
                      ["==", ["get", "ch2_selected"], 1],
                      isBeopjungriLevel ? 4.5 : 4,
                      ["==", ["get", "ch2_neighbor_selectable"], 1],
                      isBeopjungriLevel ? 2.4 : 2,
                      isBeopjungriLevel ? 1.8 : 1.35,
                    ],
                    "line-opacity": [
                      "case",
                      ["==", ["get", "ch2_selected"], 1],
                      1,
                      ["==", ["get", "ch2_neighbor_selectable"], 1],
                      0.95,
                      0.55,
                    ],
                  }}
                />
              </Source>
            ) : null}
          </MapGL>
        )}

        <div
          ref={labelLayerRef}
          className="pointer-events-none absolute inset-0 z-[5] overflow-hidden"
          aria-hidden
        />

        {contextMenu ? (
          <div
            className="absolute z-20 rounded-lg border border-slate-200 bg-white shadow-lg p-2 text-sm dark:bg-slate-800 dark:border-slate-600"
            style={{ left: contextMenu.x, top: contextMenu.y, maxWidth: "16rem" }}
          >
            <p className="text-xs text-slate-600 dark:text-slate-300 mb-2 leading-snug">
              분석 지역을 추가할까요?
            </p>
            <p className="text-[11px] font-medium text-slate-800 dark:text-slate-100 mb-2 truncate">
              {contextMenu.label}
            </p>
            <div className="flex gap-2 justify-end">
              <button
                type="button"
                className="text-xs px-2 py-1 rounded border border-slate-200 dark:border-slate-600"
                onClick={() => setContextMenu(null)}
              >
                취소
              </button>
              <button
                type="button"
                className="text-xs px-2 py-1 rounded bg-blue-600 text-white font-semibold"
                onClick={confirmAddRegion}
              >
                추가
              </button>
            </div>
          </div>
        ) : null}

        {boundariesQ.isFetching ? (
          <div className="absolute top-2 left-2 z-10 rounded bg-white px-2 py-1 text-[11px] text-slate-700 shadow">
            경계 불러오는 중…
          </div>
        ) : tooWideKey && tooWideKey === scopeKey ? (
          <div className="absolute top-2 left-2 z-10 rounded bg-white px-2 py-1 text-[11px] text-slate-700 shadow">
            지도를 확대하면 주변 경계가 표시됩니다.
          </div>
        ) : null}
        {!boundariesQ.isFetching && showNeighborStatus ? (
          <div className="absolute bottom-2 left-2 z-10 rounded bg-white px-2 py-1 text-[11px] text-slate-700 shadow">
            추가할 수 있는 인접 지역 {neighborCandidateCount}곳
          </div>
        ) : null}
      </div>

        {mapPanelMode !== "collapsed" && mapError ? (
        <p className="text-xs text-red-600 dark:text-red-400" role="alert">
          {mapError}
        </p>
      ) : null}
      {mapPanelMode !== "collapsed" && viewMode === "paid" && mapScope.hasSelection ? (
        mapScope.level === "sido" || mapScope.level === "sigungu" ? (
          <p className="text-[11px] text-slate-500 dark:text-slate-400">
            시군구 이상 복수지역 선택 불가.
          </p>
        ) : (
          <p className="text-[11px] text-slate-500 dark:text-slate-400">
            인접 구역 추가: 지도에서{" "}
            <strong className="font-semibold text-slate-700 dark:text-slate-200">클릭</strong> 또는{" "}
            <strong className="font-semibold text-slate-700 dark:text-slate-200">우클릭</strong> → 확인
          </p>
        )
      ) : null}
      {mapPanelMode !== "collapsed" && boundariesQ.isError ? (
        <p className="text-xs text-red-600 dark:text-red-400">
          지도를 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.
        </p>
      ) : null}
    </div>
  );
}
