import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import clsx from "clsx";
import CollapsibleLeftSidebar from "@ch2/macro-shell/CollapsibleLeftSidebar";
import MacroStatsHeader from "@ch2/macro-shell/MacroStatsHeader";
import BuiltAnalysisGuide from "./components/BuiltAnalysisGuide";
import { useUiColorScheme } from "@ch2/macro-shell/useUiColorScheme";
import { useUiFontScale } from "@ch2/macro-shell/useUiFontScale";
import {
  fetchAddr2,
  fetchAddr3WithCounts,
  fetchFilterMeta,
  fetchRegressionCoverage,
  fetchLeafRegions,
  fetchRegionStructure,
  fetchRiRegions,
  fetchScopeSampleFilters,
  fetchTransactions,
  lookupBuiltRegionCode,
  runRegression,
  recommendRegression,
} from "./api/client";
import {
  formatAddr2OptionLabel,
  formatScopeAddr2,
  isFlatSidoAddr2,
  resolveUnitAddr2,
} from "./utils/flatSidoRegion";
import {
  mergeRegionChipOptions,
  orderedSidoPrefetchList,
  REGION_LIST_STALE_MS,
} from "./utils/regionListCache";
import {
  analysisUnitLabel,
  analysisUnitsToHints,
  anchorRegionCode,
  MAX_BUILT_ANALYSIS_UNITS,
  unitsToRegionScope,
  type BuiltAnalysisUnit,
} from "./utils/builtAnalysisUnits";
import { useBuiltDeepLink } from "./hooks/useBuiltDeepLink";
import { profileHref, resolveBuiltProfileTarget } from "./utils/profileLink";
import {
  ASSET_KIND_LABELS,
  assetTypeLabel,
  BUILT_ASSET_KINDS,
  encodeAssetKinds,
  isOnlyDetached,
  isUnifiedAsset,
  toggleAssetKind,
  type BuiltAssetKind,
} from "./utils/assetTypes";
import { fetchBuiltMapResolveCodes } from "./api/mapClient";
import BuiltTransactionListModal from "./components/BuiltTransactionListModal";
import BuiltRegionMapHub, { type MapPanelMode } from "./components/BuiltRegionMapHub";
import { ActiveAiViewProvider, emptyAiContext, PublishAiContext } from "@ch2/ai-assistant/ActiveAiView";
import {
  CH2_AI_ACTION_EVENT,
  notifyAiEngineReady,
  type AiScreenAction,
} from "@ch2/ai-assistant/aiActions";
import AiAssistantPanel from "./components/AiAssistantPanel";
import { Ai2HeaderSlot, singleScreenRegion } from "@ch2/ai2-entry/Ai2Entry";
import RegressionScatterSection from "./components/RegressionScatterSection";
import ResidualDiagnosticsCard from "./components/ResidualDiagnosticsCard";
import { buildBuiltRegressionContext } from "./api/aiClient";
import { recordAnalysisHistory } from "@ch2/ai-assistant/aiClient";
import AnalysisHelpPanel from "./components/AnalysisHelpPanel";
import { builtSettingsHelp, BUILT_TYPE_HELP, BUILT_REGION_HELP, BUILT_RI_HELP, BUILT_MISSING_HELP, BUILT_FILTER_HELP } from "./utils/builtSettingsHelp";
import {
  BUILT_REGRESSION_HELP,
  BUILT_RESPONSE_SCALE_HELP,
  BUILT_SAMPLE_HELP,
  BUILT_VAR_SELECT_HELP,
} from "./utils/builtAnalysisHelp";
import type {
  Addr3Option,
  AssetType,
  IqrMultiplier,
  RegionOption,
  RegressionLevelResult,
  RegressionRunRequest,
  RegressionSelectionRequest,
  RegressionVariableSpec,
  ResponseScale,
  RiPick,
  SampleFilterState,
  ScopeSampleFilterResponse,
} from "./types";
import { EMPTY_SAMPLE_FILTER } from "./types";
import FocusRegressionCard from "./components/FocusRegressionCard";
import BuiltRegressionAnalysisPanel from "./components/BuiltRegressionAnalysisPanel";
import PredictPanel, { PredictDraftProvider } from "./components/PredictPanel";
import StatsWindowToggle, {
  normalizeStatsWindowYears,
  type StatsWindowYears,
} from "./components/StatsWindowToggle";
import {
  ADMIN_LABELS,
  formatCoefName,
  levelCardTitle,
} from "./utils/regressionFormat";
import { builtAnalysisScopeKey, builtRegressionRequestKey } from "./utils/builtAnalysisScopeKey";

function riKey(p: RiPick) {
  return `${p.eup}|${p.ri}`;
}

function hasYearFilter(from: number | "", to: number | ""): boolean {
  return from !== "" || to !== "";
}

function parseOptionalNum(s: string): number | undefined {
  const t = s.trim();
  if (!t) return undefined;
  const n = Number(t);
  return Number.isFinite(n) ? n : undefined;
}

function sampleFilterToApi(sf: SampleFilterState) {
  return {
    zone_types: sf.zoneTypes.length ? sf.zoneTypes : undefined,
    building_uses: sf.buildingUses.length ? sf.buildingUses : undefined,
    road_width_labels: sf.roadWidthLabels.length ? sf.roadWidthLabels : undefined,
    gross_area_min: parseOptionalNum(sf.gross_area_min),
    gross_area_max: parseOptionalNum(sf.gross_area_max),
    land_area_min: parseOptionalNum(sf.land_area_min),
    land_area_max: parseOptionalNum(sf.land_area_max),
    building_age_min: parseOptionalNum(sf.building_age_min),
    building_age_max: parseOptionalNum(sf.building_age_max),
  };
}

function isEmptySampleFilter(sample: SampleFilterState): boolean {
  return (
    sample.zoneTypes.length === 0 &&
    sample.buildingUses.length === 0 &&
    sample.roadWidthLabels.length === 0 &&
    !sample.gross_area_min.trim() &&
    !sample.gross_area_max.trim() &&
    !sample.land_area_min.trim() &&
    !sample.land_area_max.trim() &&
    !sample.building_age_min.trim() &&
    !sample.building_age_max.trim()
  );
}

function sampleFilterSummary(sample: SampleFilterState): string {
  if (isEmptySampleFilter(sample)) return "전체";
  let n = sample.zoneTypes.length + sample.buildingUses.length + sample.roadWidthLabels.length;
  for (const k of [
    "gross_area_min",
    "gross_area_max",
    "land_area_min",
    "land_area_max",
    "building_age_min",
    "building_age_max",
  ] as const) {
    if (sample[k].trim()) n += 1;
  }
  return `${n}개 조건`;
}

function SampleFilterPanel({
  assetType,
  scope,
  sample,
  onChange,
  filteredTotal,
}: {
  assetType: AssetType;
  scope?: ScopeSampleFilterResponse;
  sample: SampleFilterState;
  onChange: (next: SampleFilterState) => void;
  filteredTotal?: number;
}) {
  const [open, setOpen] = useState(false);
  const useLabel = isOnlyDetached(assetType) ? "주택유형" : "건축물용도";
  const contHint = (name: string) => scope?.continuous.find((c) => c.name === name);

  const toggle = (key: "zoneTypes" | "buildingUses" | "roadWidthLabels", name: string) => {
    const arr = sample[key];
    onChange({
      ...sample,
      [key]: arr.includes(name) ? arr.filter((x) => x !== name) : [...arr, name],
    });
  };

  const showZone = !isOnlyDetached(assetType);
  const countLabel =
    filteredTotal != null ? `n=${fmtNum(filteredTotal)}` : scope ? `n=${fmtNum(scope.total)}` : "…";

  const filterBody = (
    <>
      <div className="grid grid-cols-1 gap-2 text-sm">
        {(
          [
            ["gross_area", "gross_area_min", "gross_area_max"],
            ["land_area", "land_area_min", "land_area_max"],
            ["building_age", "building_age_min", "building_age_max"],
          ] as const
        ).map(([col, minKey, maxKey]) => {
          const hint = contHint(col);
          return (
            <div key={col} className="space-y-1">
              <div className="text-slate-600 dark:text-slate-300 font-medium">
                {formatCoefName(col, assetType)}
                {hint && (
                  <span className="text-slate-400 font-normal">
                    {" "}
                    ({fmtNum(hint.min, 0)}~{fmtNum(hint.max, 0)})
                  </span>
                )}
              </div>
              <div className="flex gap-1 items-center">
                <input
                  className="input py-1"
                  type="number"
                  placeholder="min"
                  value={sample[minKey]}
                  onChange={(e) => onChange({ ...sample, [minKey]: e.target.value })}
                />
                <span className="text-slate-400">~</span>
                <input
                  className="input py-1"
                  type="number"
                  placeholder="max"
                  value={sample[maxKey]}
                  onChange={(e) => onChange({ ...sample, [maxKey]: e.target.value })}
                />
              </div>
            </div>
          );
        })}
      </div>

      {(showZone && (scope?.zone_types?.length ?? 0) > 0) ||
      (scope?.building_uses?.length ?? 0) > 0 ||
      (scope?.road_width_labels?.length ?? 0) > 0 ? (
        <div className="space-y-2 pt-1">
          <p className="text-sm font-medium text-slate-600">범주 필터</p>
          {showZone && (scope?.zone_types?.length ?? 0) > 0 && (
            <RegionChipPanel
              compact
              collapsible
              title="용도지역"
              hint="선택한 용도지역 거래만 포함"
              selected={sample.zoneTypes}
              options={scope!.zone_types}
              onToggle={(n) => toggle("zoneTypes", n)}
              onSelectAll={() => onChange({ ...sample, zoneTypes: scope!.zone_types.map((z) => z.name) })}
              onClear={() => onChange({ ...sample, zoneTypes: [] })}
            />
          )}

          {(scope?.building_uses?.length ?? 0) > 0 && (
            <RegionChipPanel
              compact
              collapsible
              title={useLabel}
              hint={`선택한 ${useLabel}만 포함`}
              selected={sample.buildingUses}
              options={scope!.building_uses}
              onToggle={(n) => toggle("buildingUses", n)}
              onSelectAll={() => onChange({ ...sample, buildingUses: scope!.building_uses.map((u) => u.name) })}
              onClear={() => onChange({ ...sample, buildingUses: [] })}
            />
          )}

          {(scope?.road_width_labels?.length ?? 0) > 0 && (
            <RegionChipPanel
              compact
              collapsible
              title="도로조건"
              hint="선택한 도로조건 거래만 포함"
              selected={sample.roadWidthLabels}
              options={scope!.road_width_labels}
              onToggle={(n) => toggle("roadWidthLabels", n)}
              onSelectAll={() =>
                onChange({ ...sample, roadWidthLabels: scope!.road_width_labels.map((u) => u.name) })
              }
              onClear={() => onChange({ ...sample, roadWidthLabels: [] })}
            />
          )}
        </div>
      ) : null}

      <button
        type="button"
        className="btn btn-ghost text-xs"
        onClick={() => onChange({ ...EMPTY_SAMPLE_FILTER })}
      >
        표본 필터 초기화
      </button>
    </>
  );

  return (
    <div className="border border-slate-200 rounded-lg overflow-hidden">
      <div className="flex items-center gap-1 bg-slate-50 pr-2 dark:bg-slate-800">
      <button
        type="button"
        className="flex-1 flex items-center justify-between gap-2 px-3 py-2 text-left text-sm bg-slate-50 hover:bg-slate-100 transition-colors dark:bg-slate-800"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <span className="font-medium text-slate-800 dark:text-slate-100">표본 필터</span>
        <span className="text-slate-500 shrink-0 text-right">
          {sampleFilterSummary(sample)} · {countLabel}
          <span className="ml-1.5 inline-block w-3 text-center">{open ? "▾" : "▸"}</span>
        </span>
      </button>
      <AnalysisHelpPanel explain={BUILT_FILTER_HELP} title="표본 필터 설명" />
      </div>
      {open && <div className="p-3 space-y-3 border-t border-slate-200 bg-white dark:border-slate-600 dark:bg-slate-900">{filterBody}</div>}
    </div>
  );
}

/** 백엔드 회귀 게이트 — n<10 빈 식. 식을 주면 서버가 30건·계수당 5건으로 참고용을 가른다. */
const MIN_REGRESSION_N_FIT = 10;
const MIN_REGRESSION_N_RECOMMENDED = 30;

const DEFAULT_VARS_BY_KIND: Record<BuiltAssetKind, RegressionVariableSpec> = {
  commercial: {
    gross_area: true,
    land_area: true,
    building_age: true,
    road_width_dummy: true,
    zone_type_dummy: true,
    building_use_dummy: true,
    structure_dummy: false,
    assessed_land_price: false,
    asset_type_dummy: false,
    region_leaf_dummy: false,
  },
  factory: {
    gross_area: true,
    land_area: true,
    building_age: true,
    road_width_dummy: true,
    zone_type_dummy: true,
    building_use_dummy: true,
    structure_dummy: false,
    assessed_land_price: false,
    asset_type_dummy: false,
    region_leaf_dummy: false,
  },
  detached: {
    gross_area: true,
    land_area: true,
    building_age: true,
    road_width_dummy: true,
    zone_type_dummy: true,
    building_use_dummy: true,
  structure_dummy: false,
    assessed_land_price: false,
    asset_type_dummy: false,
    region_leaf_dummy: false,
  },
};

const DEFAULT_VARS_MULTI: RegressionVariableSpec = {
  gross_area: true,
  land_area: true,
  building_age: true,
  road_width_dummy: true,
  zone_type_dummy: true,
  building_use_dummy: true,
  structure_dummy: false,
    assessed_land_price: false,
    asset_type_dummy: true,
    region_leaf_dummy: false,
};

function defaultVarsForKinds(kinds: BuiltAssetKind[]): RegressionVariableSpec {
  if (kinds.length >= 2) {
    return { ...DEFAULT_VARS_MULTI };
  }
  return { ...DEFAULT_VARS_BY_KIND[kinds[0] ?? "commercial"] };
}

function fmtNum(n?: number | null, digits = 0) {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toLocaleString("ko-KR", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatDistribution(values: Record<string, number>, empty = "없음"): string {
  const entries = Object.entries(values).filter(([, count]) => count > 0);
  return entries.length
    ? entries.map(([label, count]) => `${label} ${fmtNum(count)}건`).join(" · ")
    : empty;
}

function objectParticle(label: string): string {
  const last = label.charCodeAt(label.length - 1);
  const hasBatchim = last >= 0xac00 && last <= 0xd7a3 && (last - 0xac00) % 28 !== 0;
  return `${label}${hasBatchim ? "을" : "를"}`;
}

const COVERAGE_LABELS: Record<string, string> = {
  gross_area: "연면적",
  land_area: "대지면적",
  building_age: "연식",
  approve_year: "사용승인연도",
  road_code: "도로코드",
  road_width_dummy: "도로조건",
  zone_type_dummy: "용도지역",
  building_use_dummy: "건축물용도",
  structure_dummy: "구조",
  assessed_land_price: "개별공시지가",
  asset_type_dummy: "유형",
};

/** 왼쪽 지역(구·읍면동·리) 칩 복수 UI. false면 「전체 선택」숨김 — 복수는 지도 인접 추가. */
const LEFT_REGION_MULTI_SELECT = false;

function toggleChipSingle(prev: string[], name: string): string[] {
  if (prev.length === 1 && prev[0] === name) return [];
  return [name];
}

function toggleChipMulti(prev: string[], name: string): string[] {
  return prev.includes(name) ? prev.filter((x) => x !== name) : [...prev, name];
}

function RegionChipPanel({
  title,
  hint,
  selected,
  options,
  formatLabel,
  onToggle,
  onSelectAll,
  onClear,
  compact = false,
  collapsible = false,
  multiSelect = true,
  countsReady = true,
}: {
  title: string;
  hint: string;
  selected: string[];
  options: { id?: string; name: string; count: number }[];
  formatLabel?: (o: { name: string; count: number }) => string;
  onToggle: (name: string) => void;
  onSelectAll: () => void;
  onClear: () => void;
  compact?: boolean;
  collapsible?: boolean;
  /** false: 「전체 선택」숨김. 용도지역 등 필터 칩은 true 유지. */
  multiSelect?: boolean;
  countsReady?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const label = formatLabel ?? ((o) => o.name);
  const summary =
    selected.length > 0
      ? `${selected.length}개 선택`
      : options.length
        ? `전체 · ${options.length}종`
        : "항목 없음";

  const chipArea = (
    <div className={clsx("flex flex-wrap gap-2 overflow-y-auto border border-slate-100 rounded p-2", compact ? "max-h-36" : "max-h-44")}>
      {options.map((o) => (
        <label
          key={o.id ?? o.name}
          className={clsx(
            "flex items-center gap-1.5 text-sm px-2 py-1 rounded border cursor-pointer",
            selected.includes(o.name)
              ? "bg-slate-800 text-white border-slate-800"
              : "bg-white text-slate-700 border-slate-200 hover:border-slate-400 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-600",
          )}
        >
          <input
            type="checkbox"
            className="sr-only"
            checked={selected.includes(o.name)}
            onChange={() => onToggle(o.name)}
          />
          {label(o)}
          {countsReady && (
            <span className={clsx("opacity-70", selected.includes(o.name) && "text-slate-300")}>
              ({fmtNum(o.count)})
            </span>
          )}
        </label>
      ))}
      {options.length === 0 && <span className="text-xs text-slate-400">항목 없음</span>}
    </div>
  );

  if (collapsible) {
    return (
      <div className="border border-slate-200 rounded-lg overflow-hidden">
        <button
          type="button"
          className="w-full flex items-center justify-between gap-2 px-3 py-2 text-left text-sm bg-slate-50 hover:bg-slate-100 transition-colors dark:bg-slate-800 dark:hover:bg-slate-700"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
        >
          <span className="font-medium text-slate-800 dark:text-slate-100">{title}</span>
          <span className="text-slate-500 shrink-0">
            {summary}
            <span className="ml-1.5 inline-block w-3 text-center">{open ? "▾" : "▸"}</span>
          </span>
        </button>
        {open && (
          <div className="p-2 space-y-2 border-t border-slate-200 bg-white dark:border-slate-600 dark:bg-slate-900">
            <div className="flex items-center gap-1 text-sm text-slate-500">선택 기준 <AnalysisHelpPanel explain={builtSettingsHelp(`chip_${title}`, title, hint)} title={`${title} 선택 설명`} /></div>
            <div className="flex gap-2">
              {multiSelect && (
                <button type="button" className="btn btn-ghost text-xs" onClick={onSelectAll} disabled={!options.length}>
                  전체 선택
                </button>
              )}
              <button type="button" className="btn btn-ghost text-xs" onClick={onClear} disabled={!selected.length}>
                선택 해제
              </button>
            </div>
            {chipArea}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className={compact ? "space-y-2" : "card space-y-2"}>
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <h2 className="font-semibold text-sm inline-flex items-center gap-1">
          {title}{" "}
          <span className="text-slate-500 font-normal">({selected.length}개 선택)</span>
          <AnalysisHelpPanel explain={builtSettingsHelp(`region_${title}`, title, hint, BUILT_REGION_HELP.interpretation)} title={`${title} 설명`} />
        </h2>
        <div className="flex gap-2">
          {multiSelect && (
            <button type="button" className="btn btn-ghost" onClick={onSelectAll} disabled={!options.length}>
              전체 선택
            </button>
          )}
          <button type="button" className="btn btn-ghost" onClick={onClear} disabled={!selected.length}>
            선택 해제
          </button>
        </div>
      </div>
      {chipArea}
    </div>
  );
}

function levelCardTitleFromResult(result: RegressionLevelResult): string {
  return levelCardTitle(result.scope_label, result.admin_level);
}

export default function App() {
  const qc = useQueryClient();
  const [assetKinds, setAssetKinds] = useState<BuiltAssetKind[]>(["commercial"]);
  const assetType = useMemo(() => encodeAssetKinds(assetKinds), [assetKinds]);
  const [addr1, setAddr1] = useState("");
  const [addr2, setAddr2] = useState("");
  const [guList, setGuList] = useState<string[]>([]);
  const [leafList, setLeafList] = useState<string[]>([]);
  const [riList, setRiList] = useState<RiPick[]>([]);
  /** 분석 scope (교차 시군구 인접 포함). 왼쪽 앵커 교체 시 리셋. */
  const [analysisUnits, setAnalysisUnits] = useState<BuiltAnalysisUnit[]>([]);
  const [yearFrom] = useState<number | "">("");
  const [yearTo] = useState<number | "">("");
  const [txModalOpen, setTxModalOpen] = useState(false);
  const [vars, setVars] = useState<RegressionVariableSpec>(() => defaultVarsForKinds(["commercial"]));
  const [excludeOutliers, setExcludeOutliers] = useState(false);
  const [includePartial, setIncludePartial] = useState(false);
  const [excludeDirect, setExcludeDirect] = useState(false);
  const [categoricalMissing, setCategoricalMissing] = useState<"keep_unknown" | "drop">("keep_unknown");
  const [iqrMultiplier, setIqrMultiplier] = useState<IqrMultiplier>(3);
  const [sampleFilter, setSampleFilter] = useState<SampleFilterState>(EMPTY_SAMPLE_FILTER);
  const [windowYears, setWindowYears] = useState<StatsWindowYears>(5);
  const [responseScale, setResponseScale] = useState<ResponseScale>("linear");
  /** 마지막 「통계분석」에 실제 쓰인 요청 — 선택만으로 결과 표시가 바뀌지 않게 */
  const [appliedBody, setAppliedBody] = useState<RegressionRunRequest | null>(null);
  const canLogLog = vars.gross_area || vars.land_area;
  const [loglogReverted, setLoglogReverted] = useState(false);

  useEffect(() => {
    if (responseScale === "loglog" && !canLogLog) {
      setResponseScale("linear");
      setLoglogReverted(true);
    }
  }, [canLogLog, responseScale]);

  useEffect(() => {
    if (canLogLog) setLoglogReverted(false);
  }, [canLogLog]);
  const [mapPanelMode, setMapPanelMode] = useState<MapPanelMode>("normal");

  const { contentZoom, fontPct, fontStepMin, fontStepMax, bumpUiFontScale } = useUiFontScale();
  const { isDark, toggleUiColorScheme } = useUiColorScheme();

  const metaQ = useQuery({
    queryKey: ["built-meta"],
    queryFn: fetchFilterMeta,
    retry: 2,
    staleTime: 60_000,
  });
  const asOfMonth = metaQ.data?.as_of_month ?? undefined;
  // B-09: 서버 meta 기본 롤링 기간으로 한 번만 초기화한다. 사용자가 고른 값은 덮지 않는다.
  const windowTouched = useRef(false);
  const metaDefaultWindow = metaQ.data?.default_window_years;
  useEffect(() => {
    if (windowTouched.current || metaDefaultWindow == null) return;
    setWindowYears(normalizeStatsWindowYears(metaDefaultWindow));
  }, [metaDefaultWindow]);
  const yearFilterActive = hasYearFilter(yearFrom, yearTo);

  useEffect(() => {
    setVars(defaultVarsForKinds(assetKinds));
    setSampleFilter(EMPTY_SAMPLE_FILTER);
  }, [assetType]);

  useEffect(() => {
    setSampleFilter(EMPTY_SAMPLE_FILTER);
  }, [addr1, addr2, guList, leafList, riList, yearFrom, yearTo]);

  useEffect(() => {
    if (leafList.length < 2 && riList.length < 2) {
      setVars((v) => (v.region_leaf_dummy ? { ...v, region_leaf_dummy: false } : v));
    }
  }, [leafList.length, riList.length]);

  const rollingParams = useMemo(
    () =>
      !yearFilterActive && asOfMonth
        ? { as_of_month: asOfMonth, window_years: windowYears }
        : {},
    [yearFilterActive, asOfMonth, windowYears],
  );
  const sampleApiParams = useMemo(() => sampleFilterToApi(sampleFilter), [sampleFilter]);
  const regionChipCountParams = useMemo(
    () => ({
      contract_year_from: yearFrom === "" ? undefined : yearFrom,
      contract_year_to: yearTo === "" ? undefined : yearTo,
      ...rollingParams,
    }),
    [yearFrom, yearTo, rollingParams],
  );
  const addr2Q = useQuery({
    queryKey: ["addr2", addr1, assetType],
    queryFn: () => fetchAddr2(addr1, assetType),
    enabled: !!addr1,
    staleTime: REGION_LIST_STALE_MS,
  });

  useEffect(() => {
    const sidos = metaQ.data?.addr1_list ?? [];
    if (!sidos.length) return;
    let cancelled = false;
    (async () => {
      for (const sido of orderedSidoPrefetchList(sidos)) {
        if (cancelled) return;
        await qc.prefetchQuery({
          queryKey: ["addr2", sido, assetType],
          queryFn: () => fetchAddr2(sido, assetType),
          staleTime: REGION_LIST_STALE_MS,
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [qc, assetType, metaQ.data?.addr1_list]);

  useEffect(() => {
    if (!addr1 || addr2) return;
    const opts = addr2Q.data ?? [];
    if (opts.length === 1 && isFlatSidoAddr2(opts[0])) {
      setAddr2(opts[0]!);
    }
  }, [addr1, addr2, addr2Q.data]);
  const structureQ = useQuery({
    queryKey: ["region-structure", addr1, addr2, assetType],
    queryFn: () => fetchRegionStructure(addr1, addr2, assetType),
    enabled: !!addr1 && !!addr2,
    staleTime: REGION_LIST_STALE_MS,
  });
  const hasIntermediate = structureQ.data?.has_intermediate ?? false;
  const intermediateLabel = structureQ.data?.intermediate_label ?? "구";
  const leafLevel = structureQ.data?.leaf_level ?? "addr3";
  const useAddr4Leaf = leafLevel === "addr4";
  const chipsReady = !!addr1 && !!addr2 && structureQ.isSuccess;

  const guNamesQ = useQuery({
    queryKey: ["gu-names", addr1, addr2, assetType],
    queryFn: () => fetchAddr3WithCounts(addr1, addr2, assetType, undefined, true),
    enabled: chipsReady && useAddr4Leaf,
    staleTime: REGION_LIST_STALE_MS,
  });
  const guCountsQ = useQuery({
    queryKey: ["gu", addr1, addr2, assetType, regionChipCountParams],
    queryFn: () => fetchAddr3WithCounts(addr1, addr2, assetType, regionChipCountParams),
    enabled: chipsReady && useAddr4Leaf,
    staleTime: REGION_LIST_STALE_MS,
  });
  const guOptions = useMemo(
    () => mergeRegionChipOptions(guNamesQ.data, guCountsQ.data),
    [guNamesQ.data, guCountsQ.data],
  );

  const flatLeafNamesQ = useQuery({
    queryKey: ["flat-leaf-names", addr1, addr2, assetType],
    queryFn: () => fetchAddr3WithCounts(addr1, addr2, assetType, undefined, true),
    enabled: chipsReady && !useAddr4Leaf,
    staleTime: REGION_LIST_STALE_MS,
  });
  const flatLeafCountsQ = useQuery({
    queryKey: ["flat-leaf", addr1, addr2, assetType, regionChipCountParams],
    queryFn: () => fetchAddr3WithCounts(addr1, addr2, assetType, regionChipCountParams),
    enabled: chipsReady && !useAddr4Leaf,
    staleTime: REGION_LIST_STALE_MS,
  });

  const leafNamesQ = useQuery({
    queryKey: ["leaf-names", addr1, addr2, assetType, guList],
    queryFn: () => fetchLeafRegions(addr1, addr2, guList, assetType, undefined, true),
    enabled: chipsReady && useAddr4Leaf,
    staleTime: REGION_LIST_STALE_MS,
  });
  const leafCountsQ = useQuery({
    queryKey: ["leaf", addr1, addr2, assetType, guList, regionChipCountParams],
    queryFn: () => fetchLeafRegions(addr1, addr2, guList, assetType, regionChipCountParams),
    enabled: chipsReady && useAddr4Leaf,
    staleTime: REGION_LIST_STALE_MS,
  });

  const visibleLeafOptions = useMemo(() => {
    if (!useAddr4Leaf) {
      return mergeRegionChipOptions(flatLeafNamesQ.data, flatLeafCountsQ.data).map((o: Addr3Option) => ({
        ...o,
        id: o.name,
        parent: null,
      }));
    }
    const opts = mergeRegionChipOptions(leafNamesQ.data, leafCountsQ.data);
    const filtered = !guList.length ? opts : opts.filter((o) => o.parent && guList.includes(o.parent));
    return filtered.map((o) => ({ ...o, id: `${o.parent ?? ""}|${o.name}` }));
  }, [
    useAddr4Leaf,
    flatLeafNamesQ.data,
    flatLeafCountsQ.data,
    leafNamesQ.data,
    leafCountsQ.data,
    guList,
  ]);

  const leafCountsReady = useAddr4Leaf ? leafCountsQ.isSuccess : flatLeafCountsQ.isSuccess;

  useEffect(() => {
    if (!useAddr4Leaf) return;
    const allowed = new Set(visibleLeafOptions.map((o) => o.name));
    setLeafList((prev) => prev.filter((n) => allowed.has(n)));
  }, [useAddr4Leaf, visibleLeafOptions]);

  useBuiltDeepLink({
    assetType,
    setAddr1,
    setAddr2,
    setLeafList,
    setGuList,
    leafOptions: visibleLeafOptions,
  });

  useEffect(() => {
    if (!leafList.length) setRiList([]);
  }, [leafList]);

  const toggleGu = (name: string) => {
    if (LEFT_REGION_MULTI_SELECT) {
      setGuList((prev) => toggleChipMulti(prev, name));
      return;
    }
    setGuList((prev) => toggleChipSingle(prev, name));
    setLeafList([]);
    setRiList([]);
    setAnalysisUnits([]);
  };

  const toggleLeaf = (name: string) => {
    setAnalysisUnits([]);
    if (LEFT_REGION_MULTI_SELECT) {
      setLeafList((prev) => toggleChipMulti(prev, name));
      return;
    }
    setLeafList((prev) => toggleChipSingle(prev, name));
    setRiList([]);
  };

  const toggleRi = (pick: RiPick) => {
    setAnalysisUnits([]);
    const key = riKey(pick);
    if (LEFT_REGION_MULTI_SELECT) {
      setRiList((prev) =>
        prev.some((p) => riKey(p) === key) ? prev.filter((p) => riKey(p) !== key) : [...prev, pick],
      );
      return;
    }
    setRiList((prev) =>
      prev.length === 1 && riKey(prev[0]) === key ? [] : [pick],
    );
  };

  const inferredGuList = useMemo(() => {
    const fromParent = visibleLeafOptions
      .filter((o) => leafList.includes(o.name) && o.parent)
      .map((o) => o.parent as string);
    return [...new Set([...guList, ...fromParent])];
  }, [guList, leafList, visibleLeafOptions]);

  const riQ = useQuery({
    queryKey: ["ri", addr1, addr2, assetType, leafLevel, guList, inferredGuList, leafList, regionChipCountParams],
    queryFn: () =>
      fetchRiRegions(addr1, addr2, {
        leafLevel,
        addr3List: useAddr4Leaf
          ? (inferredGuList.length ? inferredGuList : guList.length ? guList : undefined)
          : leafList,
        addr4List: useAddr4Leaf ? leafList : undefined,
        assetType,
        scope: regionChipCountParams,
      }),
    enabled: !!addr1 && !!addr2 && leafList.length > 0 && structureQ.isSuccess,
  });

  useEffect(() => {
    const allowed = new Set(
      (riQ.data ?? [])
        .filter((o) => o.parent)
        .map((o) => `${o.parent}|${o.name}`),
    );
    setRiList((prev) => prev.filter((p) => allowed.has(riKey(p))));
  }, [riQ.data]);

  const regressionMode = useMemo(() => {
    if (riList.length > 0) return "three_way" as const;
    if (leafList.length > 0) return "two_way" as const;
    if ((useAddr4Leaf || inferredGuList.length > 0) && inferredGuList.length > 0) {
      return "gu_only" as const;
    }
    return "sigungu_only" as const;
  }, [riList.length, leafList.length, useAddr4Leaf, inferredGuList.length]);

  const regionFilterParams = useMemo(() => {
    const addr4Mode = useAddr4Leaf || inferredGuList.length > 0;
    if (addr4Mode) {
      return {
        leaf_level: "addr4" as const,
        addr3_list: inferredGuList.length ? inferredGuList : undefined,
        addr4_list: leafList.length ? leafList : undefined,
      };
    }
    return {
      leaf_level: "addr3" as const,
      addr3_list: leafList.length ? leafList : undefined,
    };
  }, [useAddr4Leaf, inferredGuList, leafList]);

  const resolveUnitsQ = useQuery({
    queryKey: [
      "built-analysis-resolve",
      assetType,
      addr1,
      addr2,
      guList.join(","),
      leafList.join(","),
      riList.map(riKey).join(","),
    ],
    queryFn: () =>
      fetchBuiltMapResolveCodes({
        assetType,
        addr1,
        addr2,
        gu: guList,
        leaf: leafList,
        riPick: riList.map(riKey),
      }),
    enabled: !!addr1 && !!addr2 && (leafList.length > 0 || riList.length > 0),
    staleTime: 30_000,
  });

  useEffect(() => {
    const data = resolveUnitsQ.data;
    if (!data?.selected_codes?.length) {
      if (!leafList.length && !riList.length) {
        setAnalysisUnits((prev) => prev.filter((u) => u.crossParent));
      }
      return;
    }
    const level = data.level === "beopjungri" ? "beopjungri" : "eupmyeondong";
    const addr2Label = formatScopeAddr2(addr2, addr1) || addr2;
    const local: BuiltAnalysisUnit[] = data.selected_codes.map((code, idx) => {
      const label = (data.labels?.[code] || "").trim();
      const parts = label.split(/\s+/).filter(Boolean);
      let name = parts[parts.length - 1] || "";
      if (!name || /^\d{8,10}$/.test(name)) {
        name =
          (leafList.length === data.selected_codes.length
            ? leafList[idx]
            : leafList.length === 1
              ? leafList[0]
              : "") ||
          name ||
          code;
      }
      const eup = level === "beopjungri" && parts.length >= 2 ? parts[parts.length - 2] : undefined;
      return { code, level, name, addr1, addr2: addr2Label, eup, crossParent: false };
    });
    setAnalysisUnits((prev) => {
      const localCodes = new Set(local.map((u) => u.code));
      const localKeys = new Set(
        local.map((u) => `${u.addr2}|${u.name}`.toLowerCase()),
      );
      const anchorSig = (local[0]?.code || "").replace(/\D/g, "").slice(0, 5);
      const foreign = prev.filter((u) => {
        if (localCodes.has(u.code)) return false;
        if (localKeys.has(`${u.addr2}|${u.name}`.toLowerCase())) return false;
        if (u.crossParent) return true;
        if (u.addr1 && addr1 && u.addr1.trim() !== addr1.trim()) return true;
        if (u.addr2 && addr2Label && u.addr2 !== addr2Label && u.addr2 !== addr2) return true;
        const sig = u.code.replace(/\D/g, "").slice(0, 5);
        return Boolean(anchorSig && sig && sig !== anchorSig);
      });
      return [...local, ...foreign].slice(0, MAX_BUILT_ANALYSIS_UNITS);
    });
  }, [resolveUnitsQ.data, leafList, riList.length, addr1, addr2]);

  const regionCodeScope = useMemo(() => unitsToRegionScope(analysisUnits), [analysisUnits]);
  const profileTarget = useMemo(() => resolveBuiltProfileTarget(analysisUnits), [analysisUnits]);

  const removeAnalysisUnit = (code: string) => {
    setAnalysisUnits((prev) => {
      const target = prev.find((u) => u.code === code);
      const next = prev.filter((u) => u.code !== code);
      if (target) {
        if (target.level === "eupmyeondong") {
          setLeafList((leaves) => leaves.filter((n) => n !== target.name));
        } else if (target.eup) {
          setRiList((ris) => ris.filter((p) => !(p.eup === target.eup && p.ri === target.name)));
        }
      }
      return next;
    });
  };

  const scopeBaseParams = useMemo(() => {
    return {
      asset_type: assetType,
      addr1: addr1 || undefined,
      addr2: addr2 || undefined,
      // leaf 텍스트 + 행정코드/주소 단위를 함께 보냄
      // (회귀 focus 판별은 addr3_list, 교차 시군구는 region_* 가 담당)
      ...regionFilterParams,
      ri_pick: riList.length ? riList.map(riKey) : undefined,
      ...regionCodeScope,
      contract_year_from: yearFrom === "" ? undefined : yearFrom,
      contract_year_to: yearTo === "" ? undefined : yearTo,
      ...rollingParams,
    };
  }, [
    assetType,
    addr1,
    addr2,
    regionFilterParams,
    riList,
    regionCodeScope,
    yearFrom,
    yearTo,
    rollingParams,
  ]);

  const scopeFilterQ = useQuery({
    queryKey: ["scope-filters", scopeBaseParams],
    queryFn: () =>
      fetchScopeSampleFilters({
        asset_type: scopeBaseParams.asset_type,
        addr1: scopeBaseParams.addr1,
        addr2: scopeBaseParams.addr2,
        addr3_list: scopeBaseParams.addr3_list,
        addr4_list: scopeBaseParams.addr4_list,
        ri_pick: scopeBaseParams.ri_pick,
        region_codes: scopeBaseParams.region_codes,
        region_code_level: scopeBaseParams.region_code_level,
        region_addrs: scopeBaseParams.region_addrs,
        contract_year_from: scopeBaseParams.contract_year_from,
        contract_year_to: scopeBaseParams.contract_year_to,
        as_of_month: scopeBaseParams.as_of_month,
        window_years: scopeBaseParams.window_years,
      }),
  });

  // scope 옵션이 바뀌면 더 이상 없는 범주 선택은 제거 (0건 고착 방지)
  useEffect(() => {
    const data = scopeFilterQ.data;
    if (!data) return;
    const zones = new Set(data.zone_types.map((z) => z.name));
    const uses = new Set(data.building_uses.map((u) => u.name));
    const roads = new Set(data.road_width_labels.map((r) => r.name));
    setSampleFilter((prev) => {
      const zoneTypes = prev.zoneTypes.filter((n) => zones.has(n));
      const buildingUses = prev.buildingUses.filter((n) => uses.has(n));
      const roadWidthLabels = prev.roadWidthLabels.filter((n) => roads.has(n));
      if (
        zoneTypes.length === prev.zoneTypes.length &&
        buildingUses.length === prev.buildingUses.length &&
        roadWidthLabels.length === prev.roadWidthLabels.length
      ) {
        return prev;
      }
      return { ...prev, zoneTypes, buildingUses, roadWidthLabels };
    });
  }, [scopeFilterQ.data]);

  const txExportParams = useMemo(
    () => ({
      ...scopeBaseParams,
      ...sampleApiParams,
    }),
    [scopeBaseParams, sampleApiParams],
  );

  const txCountQ = useQuery({
    queryKey: ["built-tx-count", txExportParams],
    queryFn: () => fetchTransactions({ ...txExportParams, page: 1, page_size: 1 }),
  });

  const regBody: RegressionRunRequest = useMemo(() => {
    const scopeHints = analysisUnits.length ? analysisUnitsToHints(analysisUnits) : undefined;
    const anchorCode = analysisUnits.length ? anchorRegionCode(analysisUnits) : undefined;
    return {
      asset_type: assetType,
      addr1: addr1 || undefined,
      addr2: addr2 || undefined,
      ...regionFilterParams,
      ri_list: riList.length ? riList : undefined,
      ...regionCodeScope,
      ...(anchorCode ? { anchor_region_code: anchorCode } : {}),
      ...(scopeHints?.length ? { region_unit_hints: scopeHints } : {}),
      contract_year_from: yearFrom === "" ? undefined : yearFrom,
      contract_year_to: yearTo === "" ? undefined : yearTo,
      ...rollingParams,
      ...sampleApiParams,
      variables: vars,
      response_scale: responseScale,
      categorical_missing: categoricalMissing,
      exclude_outliers_iqr: excludeOutliers,
      outlier_iqr_multiplier: iqrMultiplier,
      include_partial: includePartial,
      exclude_direct_trades: excludeDirect,
    };
  }, [
    assetType,
    addr1,
    addr2,
    regionFilterParams,
    riList,
    regionCodeScope,
    analysisUnits,
    yearFrom,
    yearTo,
    rollingParams,
    sampleApiParams,
    vars,
    responseScale,
    categoricalMissing,
    excludeOutliers,
    iqrMultiplier,
    includePartial,
    excludeDirect,
  ]);

  const [coverageBody, setCoverageBody] = useState(regBody);
  useEffect(() => {
    const timer = window.setTimeout(() => setCoverageBody(regBody), 300);
    return () => window.clearTimeout(timer);
  }, [regBody]);
  const coverageQ = useQuery({
    queryKey: ["built-regression-coverage", coverageBody],
    queryFn: ({ signal }) => fetchRegressionCoverage(coverageBody, signal),
    placeholderData: (previous) => previous,
    staleTime: 15_000,
  });

  const regM = useMutation({
    mutationFn: runRegression,
    onSuccess: (_data, sent) => {
      setAppliedBody(sent);
    },
  });
  /** Macro 탐색은 수십 초 걸릴 수 있어, 창을 닫거나 다시 돌릴 때 앞 요청을 끊는다. */
  const recommendAbort = useRef<AbortController | null>(null);
  const recommendM = useMutation({
    mutationFn: (body: RegressionSelectionRequest) => {
      recommendAbort.current?.abort();
      const controller = new AbortController();
      recommendAbort.current = controller;
      return recommendRegression(body, controller.signal);
    },
  });
  const cancelRecommend = useCallback(() => {
    recommendAbort.current?.abort();
    recommendAbort.current = null;
  }, []);

  /** 예측·상위지역·산점도는 화면에 뜬 결과와 같은 조건을 써야 한다 */
  const resultRegBody = appliedBody ?? regBody;
  const appliedResponseScale = resultRegBody.response_scale ?? "linear";
  const appliedVars = resultRegBody.variables ?? vars;

  /** 결과를 받은 뒤 선택이 바뀌었는가 — 바뀌면 화면 숫자는 예전 조건이다 */
  const regressionStale = useMemo(
    () =>
      Boolean(
        regM.data &&
          appliedBody &&
          builtRegressionRequestKey(appliedBody) !== builtRegressionRequestKey(regBody),
      ),
    [regM.data, appliedBody, regBody],
  );

  const scopeTxTotal = txCountQ.data?.total ?? null;
  const sampleGateNote = useMemo(() => {
    if (scopeTxTotal == null) return null;
    if (scopeTxTotal < MIN_REGRESSION_N_FIT) {
      return `거래 ${fmtNum(scopeTxTotal)}건 — ${MIN_REGRESSION_N_FIT}건 미만이면 회귀식이 나오지 않습니다. 통계 창을 3·5·7년으로 넓혀 보세요.`;
    }
    if (scopeTxTotal < MIN_REGRESSION_N_RECOMMENDED) {
      return `거래 ${fmtNum(scopeTxTotal)}건 — 권장 ${MIN_REGRESSION_N_RECOMMENDED}건 미만입니다. 결측을 뺀 적합 표본은 더 줄 수 있습니다.`;
    }
    return null;
  }, [scopeTxTotal]);

  const selectionDisabled =
    regM.isPending || recommendM.isPending ||
    (!!addr2 && leafList.length > 0 && !structureQ.isSuccess);

  const aiRegionLabel = useMemo(() => {
    if (regM.data?.primary?.scope_label) return regM.data.primary.scope_label;
    const parts = [addr1, formatScopeAddr2(addr2, addr1), ...guList, ...leafList].filter(Boolean);
    return parts.join(" ") || "선택 지역";
  }, [regM.data, addr1, addr2, guList, leafList]);

  const aiRegressionContext = useMemo(() => {
    if (!regM.data) return null;
    return buildBuiltRegressionContext(regM.data, {
      regionLabel: aiRegionLabel,
      assetType,
    });
  }, [regM.data, aiRegionLabel, assetType]);

  useEffect(() => {
    if (!aiRegressionContext) return;
    notifyAiEngineReady(recordAnalysisHistory(aiRegressionContext));
  }, [aiRegressionContext]);

  useEffect(() => {
    const on = (e: Event) => {
      const a = (e as CustomEvent<AiScreenAction>).detail;
      if (!a) return;
      if (a.ui === "built_regression" || a.kind === "run_engine") {
        document.getElementById("built-step-regression")?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      if (a.kind === "run_engine") {
        regM.mutate(regBody);
      }
    };
    window.addEventListener(CH2_AI_ACTION_EVENT, on);
    return () => window.removeEventListener(CH2_AI_ACTION_EVENT, on);
  }, [regBody]);

  const addr2ScopeLabel = formatScopeAddr2(addr2, addr1) || addr1;

  const regressionSummaryText = useMemo(() => {
    const focusLabel =
      regM.data?.focus_scope_label ??
      (regM.data?.primary ? levelCardTitleFromResult(regM.data.primary) : null);

    if (regressionMode === "sigungu_only") {
      return focusLabel ? `${focusLabel} 시군구 회귀` : "시군구 회귀";
    }
    if (regressionMode === "gu_only") {
      return focusLabel ? `${focusLabel} ${intermediateLabel} 회귀` : `${intermediateLabel} 회귀`;
    }
    if (regressionMode === "two_way") {
      const layer = ADMIN_LABELS[regM.data?.focus_admin_level ?? "eupmyeondong"] ?? "읍면동";
      return focusLabel ? `${focusLabel} (${layer}) 회귀` : `선택 읍·면·동 ${leafList.length}개 회귀`;
    }
    if (regressionMode === "three_way") {
      const layer = ADMIN_LABELS[regM.data?.focus_admin_level ?? "beopjungri"] ?? "법정리";
      return focusLabel ? `${focusLabel} (${layer}) 회귀` : `리 ${riList.length}개 회귀`;
    }
    return "";
  }, [
    regressionMode,
    intermediateLabel,
    leafList.length,
    riList.length,
    regM.data,
  ]);

  const txModalSummary = useMemo(() => {
    const parts = [assetTypeLabel(assetType)];
    if (addr1) parts.push(addr1);
    if (addr2) parts.push(formatScopeAddr2(addr2, addr1));
    if (!yearFilterActive && asOfMonth) parts.push(`롤링 ${windowYears}년 · ${asOfMonth}`);
    return parts.join(" · ");
  }, [assetType, addr1, addr2, yearFilterActive, asOfMonth, windowYears]);

  return (
    <ActiveAiViewProvider fallback={emptyAiContext("built", "RegressionCard")}>
    <div className="h-screen flex flex-col overflow-hidden bg-slate-100 dark:bg-slate-900">
      <MacroStatsHeader
        currentApp="built"
        title="복합부동산 통계"
        titleAction={<BuiltAnalysisGuide />}
        badge={<span>beta</span>}
        fontPct={fontPct}
        fontStepMin={fontStepMin}
        fontStepMax={fontStepMax}
        onBumpFont={bumpUiFontScale}
        isDark={isDark}
        onToggleTheme={toggleUiColorScheme}
        rightSlot={
          <Ai2HeaderSlot
            domain="built"
            screenRegion={singleScreenRegion({
              leaf: leafList,
              gu: guList,
              sigungu: formatScopeAddr2(addr2, addr1),
            })}
          >
            <AiAssistantPanel />
          </Ai2HeaderSlot>
        }
      />

      <div className="flex flex-1 min-h-0 flex flex-col overflow-hidden" style={{ zoom: contentZoom }}>
      <main className="flex flex-1 min-h-0 overflow-hidden">
        {/* 왼쪽: 유형·지역·표본 필터 */}
        <CollapsibleLeftSidebar
          storageKey="built"
          className="layout-sidebar p-4 space-y-4"
        >
          <div>
            <h2 className="text-sm font-semibold text-slate-800 dark:text-slate-100 mb-3">유형 · 지역</h2>
            {metaQ.isError && (
              <div className="mb-3 rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
                <p>지역·연도 목록을 불러오지 못했습니다. 새로고침(Ctrl+Shift+R) 후 다시 시도해 주세요.</p>
                <button
                  type="button"
                  className="mt-1 underline"
                  onClick={() => metaQ.refetch()}
                >
                  다시 불러오기
                </button>
              </div>
            )}
            {metaQ.isLoading && !metaQ.data && (
              <p className="mb-3 text-xs text-slate-500">지역 목록 불러오는 중…</p>
            )}
            <div className="space-y-3">
            <div className="space-y-1">
              <span className="text-sm text-slate-500 inline-flex items-center gap-1">유형 <AnalysisHelpPanel explain={BUILT_TYPE_HELP} title="유형 선택 설명" /></span>
              <div className="flex flex-wrap gap-1.5">
                {BUILT_ASSET_KINDS.map((kind) => {
                  const on = assetKinds.includes(kind);
                  return (
                    <button
                      key={kind}
                      type="button"
                      className={clsx(
                        "rounded-md border px-2.5 py-1.5 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 focus-visible:ring-offset-1 dark:focus-visible:ring-offset-slate-900",
                        on
                          ? "border-indigo-500 bg-indigo-600 text-white shadow-sm dark:border-indigo-300 dark:bg-indigo-500 dark:text-white"
                          : "border-slate-300 bg-white text-slate-700 hover:border-indigo-400 hover:bg-indigo-50 dark:border-slate-500 dark:bg-slate-800 dark:text-slate-100 dark:hover:border-indigo-400 dark:hover:bg-slate-700",
                      )}
                      onClick={() => setAssetKinds((prev) => toggleAssetKind(prev, kind))}
                      aria-pressed={on}
                    >
                      {ASSET_KIND_LABELS[kind]}
                    </button>
                  );
                })}
              </div>
            </div>
              <StatsWindowToggle
                value={windowYears}
                onChange={(y) => {
                  windowTouched.current = true;
                  setWindowYears(normalizeStatsWindowYears(y));
                }}
                disabled={yearFilterActive}
              />
              {!yearFilterActive && windowYears === 7 && (
                <p className="text-sm text-slate-600 dark:text-slate-300 leading-snug" data-window-seven-note>
                  기간이 길수록 시점 차이가 계수에 섞일 수 있습니다. 잔차 진단의 계약연도별 오차를 확인하세요.
                </p>
              )}
              {yearFilterActive && (
                <p className="text-sm text-amber-700 dark:text-amber-400 leading-snug">
                  연도가 선택되어 롤링 구간은 적용되지 않습니다.
                </p>
              )}
              {/* 연도(from/to) UI 숨김 — 상태는 "" 유지 → 롤링 창만 사용. 복구 시 아래 블록 복원 */}
              <p className="inline-flex items-center gap-1 text-sm font-semibold text-slate-700 dark:text-slate-200">지역 선택 <AnalysisHelpPanel explain={BUILT_REGION_HELP} title="지역 선택 설명" /></p>
              <label className="text-sm space-y-1 block">
                <span className="text-slate-500">시도</span>
                <select
                  className="input"
                  value={addr1}
                  disabled={metaQ.isLoading && !metaQ.data}
                  onChange={(e) => {
                    setAddr1(e.target.value);
                    setAddr2("");
                    setGuList([]);
                    setLeafList([]);
                    setRiList([]);
                  }}
                >
                  <option value="">전국</option>
                  {(metaQ.data?.addr1_list ?? []).map((a: string) => (
                    <option key={a} value={a}>
                      {a}
                    </option>
                  ))}
                </select>
                {metaQ.isLoading && !metaQ.data && (
                  <span className="text-slate-400 text-sm">시도 목록 불러오는 중…</span>
                )}
                {metaQ.isSuccess && !(metaQ.data?.addr1_list?.length) && (
                  <span className="text-amber-700 text-sm">시도 목록이 비어 있습니다.</span>
                )}
              </label>
              <label className="text-sm space-y-1 block">
                <span className="text-slate-500">시군구</span>
                <select
                  className="input"
                  value={addr2}
                  disabled={!addr1}
                  onChange={(e) => {
                    setAddr2(e.target.value);
                    setGuList([]);
                    setLeafList([]);
                    setRiList([]);
                    setAnalysisUnits([]);
                  }}
                >
                  <option value="">전체</option>
                  {(addr2Q.data ?? []).map((a) => (
                    <option key={a} value={a}>
                      {formatAddr2OptionLabel(a)}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          </div>

          {addr2 && hasIntermediate && (
            <RegionChipPanel
              compact
              multiSelect={LEFT_REGION_MULTI_SELECT}
              title={`${intermediateLabel} 선택`}
              hint={`선택하지 않으면 ${addr2ScopeLabel} 전체를 분석합니다.`}
              selected={guList}
              options={guOptions}
              countsReady={guCountsQ.isSuccess}
              onToggle={toggleGu}
              onSelectAll={() => {
                setGuList(guOptions.map((o) => o.name));
              }}
              onClear={() => {
                setGuList([]);
                setLeafList([]);
                setRiList([]);
                setAnalysisUnits([]);
              }}
            />
          )}

          {addr2 && (
            <RegionChipPanel
              compact
              multiSelect={LEFT_REGION_MULTI_SELECT}
              title="읍면동 선택"
              hint={
                structureQ.isLoading
                  ? "지역 구조 확인 중…"
                  : hasIntermediate
                    ? `${intermediateLabel}를 선택한 뒤 읍·면·동을 하나 고를 수 있습니다. 인접 지역은 지도에서 추가해 주세요.`
                    : `읍·면·동을 하나 선택해 주세요. 선택하지 않으면 ${addr2ScopeLabel} 전체를 분석합니다. 인접 지역은 지도에서 추가할 수 있습니다.`
              }
              selected={leafList}
              options={visibleLeafOptions}
              countsReady={leafCountsReady}
              formatLabel={(o) => {
                const parent = (o as RegionOption).parent;
                return parent ? `${parent} · ${o.name}` : o.name;
              }}
              onToggle={toggleLeaf}
              onSelectAll={() => {
                setLeafList(visibleLeafOptions.map((o) => o.name));
              }}
              onClear={() => {
                setAnalysisUnits([]);
                setLeafList([]);
                setRiList([]);
              }}
            />
          )}

          {addr2 && !structureQ.isLoading && structureQ.isError && (
            <p className="text-xs text-red-600">읍·면·동 목록을 불러오지 못했습니다.</p>
          )}

          {addr2 && (flatLeafNamesQ.isLoading || leafNamesQ.isLoading) && !visibleLeafOptions.length && (
            <p className="text-xs text-slate-400">읍·면·동 목록 불러오는 중…</p>
          )}

          {addr2 && leafList.length > 0 && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-semibold text-sm">
                  법정리 선택{" "}
                  <span className="text-slate-500 font-normal">({riList.length}개 선택)</span>
                  <AnalysisHelpPanel explain={BUILT_RI_HELP} title="법정리 선택 설명" />
                </h2>
                <div className="flex gap-2">
                  {LEFT_REGION_MULTI_SELECT && (
                    <button
                      type="button"
                      className="btn btn-ghost"
                      disabled={!(riQ.data ?? []).length}
                      onClick={() => {
                        setRiList(
                          (riQ.data ?? [])
                            .filter((o) => o.parent)
                            .map((o) => ({ eup: o.parent!, ri: o.name })),
                        );
                      }}
                    >
                      전체 선택
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={!riList.length}
                    onClick={() => {
                      setRiList([]);
                    }}
                  >
                    선택 해제
                  </button>
                </div>
              </div>
              <div className="flex flex-wrap gap-2 overflow-y-auto border border-slate-100 rounded p-2 max-h-36">
                {(riQ.data ?? []).map((o) => {
                  const pick: RiPick = { eup: o.parent ?? "", ri: o.name };
                  const selected = riList.some((p) => riKey(p) === riKey(pick));
                  return (
                    <label
                      key={riKey(pick)}
                      className={clsx(
                        "flex items-center gap-1.5 text-xs px-2 py-1 rounded border cursor-pointer",
                        selected
                          ? "bg-slate-800 text-white border-slate-800"
                          : "bg-white text-slate-700 border-slate-200 hover:border-slate-400",
                      )}
                    >
                      <input
                        type="checkbox"
                        className="sr-only"
                        checked={selected}
                        onChange={() => toggleRi(pick)}
                      />
                      {o.parent ? `${o.parent} · ${o.name}` : o.name}
                      <span className={clsx("opacity-70", selected && "text-slate-300")}>
                        ({fmtNum(o.count)})
                      </span>
                    </label>
                  );
                })}
                {riQ.isLoading && <span className="text-xs text-slate-400">불러오는 중…</span>}
                {!riQ.isLoading && !(riQ.data ?? []).length && (
                  <span className="text-xs text-slate-400">하위 리 없음</span>
                )}
              </div>
            </div>
          )}

          <div className="border-t border-slate-200 pt-4">
            <SampleFilterPanel
              assetType={assetType}
              scope={scopeFilterQ.data}
              sample={sampleFilter}
              onChange={(next) => {
                setSampleFilter(next);
              }}
              filteredTotal={txCountQ.data?.total}
            />
            {scopeFilterQ.isLoading && (
              <p className="text-xs text-slate-400 mt-2">필터 옵션 불러오는 중…</p>
            )}
          </div>

          <div className="space-y-3 border-t border-slate-200 pt-3">
            <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-2">
              <p className="text-sm font-semibold text-slate-700 dark:text-slate-200 inline-flex items-center gap-1">
                1. 변수 선택
                <AnalysisHelpPanel explain={BUILT_VAR_SELECT_HELP} title="변수 선택 설명" />
              </p>
              <details className="text-xs text-slate-500 dark:text-slate-400">
                <summary className="cursor-pointer">출처 및 연식 보강 안내</summary>
                <p className="mt-1">
                  구조·공시지가·사용승인연도와 단독·다가구 용도지역은 건축물대장과 연결된 거래에만 있습니다.
                  원장에 연식이 없는 거래는 건축물대장 사용승인연도로 채울 수 있습니다.
                </p>
              </details>
              {coverageQ.data && (
                <div className={clsx(
                  "rounded-md bg-slate-50 dark:bg-slate-800/60 px-2.5 py-2 text-xs transition-opacity",
                  coverageQ.isFetching && "opacity-60",
                )}>
                  <p>
                    기본 표본 {fmtNum(coverageQ.data.base_n)}건
                    {coverageQ.data.partial_excluded > 0 &&
                      ` (지분거래 ${fmtNum(coverageQ.data.partial_excluded)}건 분석 제외)`}
                    {" · "}
                    <span className={clsx(
                      coverageQ.data.base_n > 0 &&
                        ((coverageQ.data.base_n - coverageQ.data.analyzable_n) / coverageQ.data.base_n) >= 0.3 &&
                        "text-amber-700 dark:text-amber-300",
                    )}>
                      분석 가능 표본 {fmtNum(coverageQ.data.analyzable_n)}건
                    </span>
                    {coverageQ.data.base_n > 0 &&
                      ` (−${(((coverageQ.data.base_n - coverageQ.data.analyzable_n) / coverageQ.data.base_n) * 100).toFixed(1)}%)`}
                  </p>
                  {coverageQ.data.drop_gain.length > 0 && (
                    (() => {
                      const gains = coverageQ.data.drop_gain.filter((item) => item.gain > 0);
                      return gains.length ? (
                        <p className="mt-1 text-amber-700 dark:text-amber-300">
                          {gains
                            .map((item) => `${objectParticle(COVERAGE_LABELS[item.key] ?? item.key)} 빼면 +${fmtNum(item.gain)}건`)
                            .join(", ")}
                        </p>
                      ) : null;
                    })()
                  )}
                  {coverageQ.data.iqr_note && (
                    <p className="mt-1 text-slate-500 dark:text-slate-400">{coverageQ.data.iqr_note}</p>
                  )}
                </div>
              )}
              {coverageQ.data && (
                <div className={clsx("overflow-x-auto transition-opacity", coverageQ.isFetching && "opacity-60")}>
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="text-left text-slate-500">
                        <th className="py-1 pr-2">변수</th>
                        <th className="py-1 pr-2 text-right">유효</th>
                        <th className="py-1 pr-2 text-right">결측</th>
                        <th className="py-1 text-right">충족률</th>
                      </tr>
                    </thead>
                    <tbody>
                      {coverageQ.data.variables.map((item) => (
                        <tr key={item.key} className="border-t border-slate-200 dark:border-slate-700">
                          <td className="py-1 pr-2">
                            <span>{COVERAGE_LABELS[item.key] ?? item.key}</span>
                            {item.key === "building_age" && (item.backfilled ?? 0) > 0 && (
                              <details className="ml-1 inline-block align-middle">
                                <summary className="cursor-pointer text-slate-400" title="연식 보강 안내">ⓘ</summary>
                                <span className="ml-1 text-slate-500">
                                  원장에 연식이 없는 {fmtNum(item.backfilled)}건은 건축물대장 사용승인연도로 채웠습니다.
                                </span>
                              </details>
                            )}
                          </td>
                          <td className="py-1 pr-2 text-right">{fmtNum(item.valid)}</td>
                          <td className="py-1 pr-2 text-right">{fmtNum(item.missing)}</td>
                          <td className="py-1 text-right">{(item.fill_rate * 100).toFixed(1)}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <fieldset className="space-y-2">
                <legend className="sr-only">회귀 변수</legend>
                <div className="flex flex-wrap gap-x-3 gap-y-2 text-sm">
                  {(
                    [
                      ["gross_area", "연면적"],
                      ["land_area", "대지면적"],
                      ["building_age", "연식"],
                      ["road_width_dummy", "도로조건 더미"],
                      ["zone_type_dummy", "용도지역 더미"],
                      [
                        "building_use_dummy",
                        isOnlyDetached(assetType) ? "주택유형 더미" : "건축물용도 더미",
                      ],
                      ["structure_dummy", "구조 더미"],
                      ["assessed_land_price", "개별공시지가"],
                      ...(isUnifiedAsset(assetType) ? ([["asset_type_dummy", "유형 더미"]] as const) : []),
                      ...(leafList.length >= 2 || riList.length >= 2
                        ? ([[
                            "region_leaf_dummy",
                            riList.length >= 2 ? "법정리 더미" : "지역(읍·면·동) 더미",
                          ]] as const)
                        : []),
                    ] as const
                  ).map(([key, label]) => (
                    <label key={key} className="flex items-center gap-1">
                      <input
                        type="checkbox"
                        checked={Boolean(vars[key as keyof RegressionVariableSpec])}
                        onChange={(e) => setVars((v) => ({ ...v, [key]: e.target.checked }))}
                      />
                      {label}
                    </label>
                  ))}
                </div>
              </fieldset>
              {coverageQ.data?.sample_composition?.excluded && (
                <details className="text-xs text-slate-600 dark:text-slate-300">
                  <summary className="cursor-pointer">표본 구성 변화</summary>
                  <div className="mt-2 overflow-x-auto">
                    <table className="w-full min-w-[560px] text-[11px]">
                      <thead>
                        <tr className="text-left text-slate-500">
                          <th className="py-1 pr-2">구분</th>
                          <th className="py-1 pr-2 text-right">건수</th>
                          <th className="py-1 pr-2 text-right">거래금액 중앙값</th>
                          <th className="py-1 pr-2">계약연도 분포</th>
                          <th className="py-1">유형 구성</th>
                        </tr>
                      </thead>
                      <tbody>
                        {([
                          ["빠지는 거래", coverageQ.data.sample_composition.excluded],
                          ["남는 거래", coverageQ.data.sample_composition.retained],
                        ] as const).map(([label, group]) => (
                          <tr key={label} className="border-t border-slate-200 dark:border-slate-700">
                            <td className="py-1 pr-2 whitespace-nowrap">{label}</td>
                            <td className="py-1 pr-2 text-right tabular-nums">{fmtNum(group.n)}건</td>
                            <td className="py-1 pr-2 text-right tabular-nums">
                              {fmtNum(group.median_price)}만원
                            </td>
                            <td className="py-1 pr-2">{formatDistribution(group.contract_year_counts)}</td>
                            <td className="py-1">{formatDistribution(group.asset_type_counts)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </details>
              )}
            </section>

            <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-2">
              <p className="text-sm font-semibold text-slate-700 dark:text-slate-200 inline-flex items-center gap-1">
                2. 회귀모형 선택
                <AnalysisHelpPanel explain={BUILT_RESPONSE_SCALE_HELP} title="회귀모형 선택 설명" />
              </p>
              <div className="flex flex-col gap-1.5 text-sm">
                {(
                  [
                    ["linear", "선형"],
                    ["log", "log"],
                    ["loglog", "log-log"],
                  ] as const
                ).map(([value, label]) => {
                  const disabled = value === "loglog" && !canLogLog;
                  return (
                    <label
                      key={value}
                      title={disabled ? "연면적 또는 대지면적이 있어야 씁니다." : undefined}
                      className={clsx(
                        "flex items-center gap-2",
                        disabled && "opacity-50 cursor-not-allowed",
                      )}
                    >
                      <input
                        type="radio"
                        name="response-scale"
                        checked={responseScale === value}
                        disabled={disabled}
                        onChange={() => {
                          setResponseScale(value);
                          setLoglogReverted(false);
                        }}
                      />
                      <span className="font-medium">{label}</span>
                    </label>
                  );
                })}
              </div>
              {loglogReverted && (
                <p className="text-amber-700 dark:text-amber-400 text-sm leading-snug">
                  면적 변수가 없어 선형 모형으로 변경했습니다.
                </p>
              )}
            </section>

            <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-2">
              <p className="text-sm font-semibold text-slate-700 dark:text-slate-200 inline-flex items-center gap-1">
                3. 결측치 처리 <AnalysisHelpPanel explain={BUILT_MISSING_HELP} title="결측치 처리 설명" />
              </p>
              <div className="flex flex-col gap-1.5 text-sm">
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name="categorical-missing"
                    checked={categoricalMissing === "keep_unknown"}
                    onChange={() => setCategoricalMissing("keep_unknown")}
                  />
                  <span>미상 범주 유지 (기본값)</span>
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name="categorical-missing"
                    checked={categoricalMissing === "drop"}
                    onChange={() => setCategoricalMissing("drop")}
                  />
                  <span>결측 거래 제외</span>
                </label>
              </div>
            </section>

            <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-2">
              <p className="text-sm font-semibold text-slate-700 dark:text-slate-200 inline-flex items-center gap-1">
                4. 분석 표본
                <AnalysisHelpPanel explain={BUILT_SAMPLE_HELP} title="분석 표본 설명" />
              </p>
              <div className="flex flex-wrap gap-x-3 gap-y-2 text-sm">
                <label className="flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={includePartial}
                    onChange={(e) => {
                      if (e.target.checked) {
                        const ok = window.confirm(
                          "지분거래는 건물 및 토지의 신고면적 기준이 일반 거래와 다를 수 있습니다. 포함하면 일부 면적·단가·회귀 결과가 달라질 수 있습니다.\n\n취소하면 지금처럼 제외합니다.",
                        );
                        if (!ok) return;
                      }
                      setIncludePartial(e.target.checked);
                    }}
                  />
                  지분거래 포함
                </label>
                <label className="flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={excludeDirect}
                    onChange={(e) => setExcludeDirect(e.target.checked)}
                  />
                  직거래 제외
                </label>
              </div>
              <div className="flex flex-wrap gap-x-3 gap-y-2 text-sm">
                <label className="flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={excludeOutliers}
                    onChange={(e) => setExcludeOutliers(e.target.checked)}
                  />
                  IQR 금액 이상치 제외
                </label>
                {excludeOutliers &&
                  ([1.5, 2, 3] as const).map((k) => (
                    <label key={k} className="flex items-center gap-1">
                      <input
                        type="radio"
                        name="iqr-k"
                        checked={iqrMultiplier === k}
                        onChange={() => setIqrMultiplier(k)}
                      />
                      IQR×{k}
                    </label>
                  ))}
              </div>
            </section>
          </div>

          <div className="space-y-1.5">
            {regressionStale && (
              <p className="text-amber-700 dark:text-amber-400 text-sm leading-snug">
                분석 조건이 바뀌었습니다. 아래 결과는 이전 조건으로 계산했습니다.
              </p>
            )}
            <button
              type="button"
              className="btn btn-primary w-full"
              disabled={!addr2 || selectionDisabled}
              title={
                !!addr2 && leafList.length > 0 && !structureQ.isSuccess
                  ? "지역 구조 확인 중… 잠시 후 다시 시도하세요."
                  : undefined
              }
              onClick={() => regM.mutate(regBody)}
            >
              {regM.isPending
                ? "계산 중…"
                : scopeTxTotal != null && scopeTxTotal < MIN_REGRESSION_N_RECOMMENDED
                  ? "참고용으로 통계분석"
                  : "통계분석"}
            </button>
            {sampleGateNote && (
              <p className="text-amber-700 dark:text-amber-400 text-sm leading-snug">
                {sampleGateNote}
              </p>
            )}
          </div>
        </CollapsibleLeftSidebar>

        {/* 오른쪽: 지도 Hub + 회귀 분석 */}
        <div className="layout-main">
          <section className="px-4 pt-4 shrink-0">
            {analysisUnits.length > 0 && (
              <div className="mb-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
                <div className="flex items-center justify-between gap-2 mb-1.5">
                  <p className="text-[11px] font-semibold text-slate-600">
                    선택 지역 ({analysisUnits.length}/{MAX_BUILT_ANALYSIS_UNITS})
                  </p>
                  <div className="flex items-center gap-2">
                    {profileTarget && (
                      <a
                        href={profileHref(profileTarget)}
                        className="text-[11px] font-medium text-slate-700 hover:text-slate-900 underline"
                      >
                        지역 프로필 →
                      </a>
                    )}
                    <button
                      type="button"
                      className="text-[11px] text-slate-500 hover:text-slate-800"
                      onClick={() => {
                        setAnalysisUnits([]);
                        setLeafList([]);
                        setRiList([]);
                      }}
                    >
                      모두 지우기
                    </button>
                  </div>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {analysisUnits.map((u) => (
                    <span
                      key={u.code}
                      className="inline-flex items-center gap-1 rounded-full border border-slate-300 bg-white px-2 py-0.5 text-[11px] text-slate-700"
                    >
                      {analysisUnitLabel(u)}
                      <button
                        type="button"
                        className="text-slate-400 hover:text-red-600"
                        aria-label="제거"
                        onClick={() => removeAnalysisUnit(u.code)}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              </div>
            )}
            <BuiltRegionMapHub
              scope={{
                assetType,
                addr1,
                addr2,
                guList,
                leafList,
                riPick: riList.map(riKey),
              }}
              analysisUnits={analysisUnits}
              fillHeight={mapPanelMode === "expanded"}
              mapPanelMode={mapPanelMode}
              onExpand={() => setMapPanelMode("expanded")}
              onCollapse={() => setMapPanelMode("collapsed")}
              onNormal={() => setMapPanelMode("normal")}
              onAddUnit={(unit) => {
                void (async () => {
                  let next = { ...unit };
                  const anchorAddr2 = formatScopeAddr2(addr2, addr1) || addr2;

                  // VWorld 코드 → 원장 보정. 코드 NULL 지역(예: 음성 대소)은 addr만 확보
                  try {
                    const looked = await lookupBuiltRegionCode({
                      assetType,
                      addr1: next.addr1 || addr1 || undefined,
                      addr2: next.addr2 || undefined,
                      leaf: next.name,
                      code: next.code,
                      level: next.level,
                      eup: next.eup,
                    });
                    next = {
                      ...next,
                      code: looked.code || next.code,
                      addr1: looked.addr1 || next.addr1 || addr1,
                      addr2: looked.addr2 || next.addr2,
                      name: looked.leaf || next.name,
                    };
                  } catch {
                    /* keep map fields */
                  }

                  const anchorSig = (analysisUnits[0]?.code || "").replace(/\D/g, "").slice(0, 5);
                  const unitSig = next.code.replace(/\D/g, "").slice(0, 5);
                  const unitAddr1 = (next.addr1 || addr1 || "").trim();
                  const anchorAddr1 = (addr1 || "").trim();
                  const crossParent =
                    Boolean(unit.crossParent) ||
                    Boolean(anchorSig && unitSig && anchorSig !== unitSig) ||
                    Boolean(
                      unitAddr1 &&
                        anchorAddr1 &&
                        unitAddr1 !== anchorAddr1 &&
                        !unitAddr1.startsWith(anchorAddr1) &&
                        !anchorAddr1.startsWith(unitAddr1),
                    ) ||
                    Boolean(next.addr2 && next.addr2 !== addr2 && next.addr2 !== anchorAddr2);
                  next = {
                    ...next,
                    crossParent,
                    addr2: resolveUnitAddr2(
                      anchorAddr1,
                      addr2,
                      unitAddr1,
                      next.addr2 || "",
                      crossParent,
                    ),
                  };

                  setAnalysisUnits((prev) => {
                    if (prev.some((u) => u.code === next.code || (u.name === next.name && u.addr2 === next.addr2))) {
                      return prev.map((u) =>
                        u.code === next.code || (u.name === next.name && u.addr2 === next.addr2)
                          ? { ...u, ...next }
                          : u,
                      );
                    }
                    if (prev.length >= MAX_BUILT_ANALYSIS_UNITS) return prev;
                    return [...prev, next];
                  });

                  if (crossParent) return;
                  if (next.level === "eupmyeondong") {
                    setLeafList((prev) => (prev.includes(next.name) ? prev : [...prev, next.name]));
                  } else if (next.eup) {
                    const pick = { eup: next.eup, ri: next.name };
                    setRiList((prev) =>
                      prev.some((p) => riKey(p) === riKey(pick)) ? prev : [...prev, pick],
                    );
                  }
                })();
              }}
            />
          </section>
          <section id="built-step-regression" className="px-4 py-4 pb-8 shrink-0 scroll-mt-16">
            <div className="card space-y-2">
              <div className="flex items-start justify-between gap-3 sticky top-0 bg-white z-10 py-1 -mx-1 px-1">
                <div className="min-w-0">
                  <h2 className="font-semibold text-sm">회귀 실험 (종속: 금액 만원)</h2>
                  <p className="text-xs text-slate-500 mt-1">{regressionSummaryText}</p>
                </div>
                <div className="flex flex-wrap gap-1.5 shrink-0 items-center">
                  <AnalysisHelpPanel
                    explain={regM.data?.explain ?? BUILT_REGRESSION_HELP}
                  />
                  <PublishAiContext context={regM.data ? aiRegressionContext : null} />
                  <button
                    type="button"
                    className="btn btn-ghost shrink-0"
                    onClick={() => setTxModalOpen(true)}
                  >
                    거래목록
                    {txCountQ.data?.total != null && (
                      <span className="ml-1 text-slate-500 font-normal">
                        ({fmtNum(txCountQ.data.total)})
                      </span>
                    )}
                  </button>
                </div>
              </div>
              {regM.isError && (
                <p className="text-sm text-red-600">{(regM.error as Error).message ?? "회귀 실패"}</p>
              )}
              {regressionStale && (
                <p className="text-xs badge-warn">
                  왼쪽 선택이 바뀌었습니다. 아래 숫자는 마지막 「통계분석」 조건입니다.
                </p>
              )}
              {regM.data && (
                <div className="relative space-y-2 pt-1">
                  <FocusRegressionCard
                    result={regM.data.primary}
                    assetType={assetType}
                    responseScale={appliedResponseScale}
                    includePartial={regM.data.include_partial}
                    partialTxCount={regM.data.partial_tx_count}
                    partialNNote={regM.data.partial_n_note}
                  />
                  <RegressionScatterSection
                    data={regM.data}
                    regionLabel={aiRegionLabel}
                    assetType={assetType}
                    responseScale={appliedResponseScale}
                  />
                  {regM.data.primary.residuals && (
                    <ResidualDiagnosticsCard
                      diagnostics={regM.data.primary.residuals}
                      scopeLabel={regM.data.primary.scope_label || aiRegionLabel}
                      onOpenTransactions={() => setTxModalOpen(true)}
                    />
                  )}
                </div>
              )}
            </div>
          </section>

          {regM.data && (
            <PredictDraftProvider key={builtAnalysisScopeKey(resultRegBody)}>
              <section id="built-step-predict-basic" className="px-4 pb-4 pt-0 scroll-mt-16">
                <PredictPanel
                  basicPresentation
                  regData={regM.data}
                  regBody={resultRegBody}
                  vars={appliedVars}
                  assetType={assetType}
                  regionLabel={aiRegionLabel}
                />
              </section>

              <section className="px-4 pb-4 space-y-4">
                <BuiltRegressionAnalysisPanel
                  regBody={regBody}
                  regData={regM.data}
                  resultRegBody={resultRegBody}
                  vars={appliedVars}
                  recommendM={recommendM}
                  onCancelRecommend={cancelRecommend}
                  assetType={assetType}
                  regionLabel={aiRegionLabel}
                  profileTarget={profileTarget}
                />
              </section>
            </PredictDraftProvider>
          )}
        </div>
      </main>

      <BuiltTransactionListModal
        open={txModalOpen}
        onClose={() => setTxModalOpen(false)}
        assetType={assetType}
        exportParams={txExportParams}
        summary={txModalSummary}
      />
      </div>
    </div>
    </ActiveAiViewProvider>
  );
}
