import { useCallback, useEffect, useMemo, useState } from "react";
import { contentSignature } from "../../../shared/regression-ui/signature";
import {
  fetchLongTermTrend,
  fetchMatrixCellHistogram,
  fetchAllMatrixCellTransactions,
  downloadMatrixCellTransactionsCsv,
  fetchLandRegression,
  fetchLandRegressionSuggestion,
} from "../api/client";
import { simpleTableHeadClass } from "../constants/displayUi";
import type {
  LandRegressionRequest,
  LandRegressionResponse,
  LandRegressionSuggestResponse,
  LandRegressionVariables,
  LongTermTrendPoint,
  LongTermTrendResponse,
  MatrixCellHistogramRequest,
  MatrixCellHistogramResponse,
  MatrixCellTransactionsResponse,
  MatrixYearlyRequest,
  MatrixYearlyStat,
  StatsResult,
} from "../types";
import { parseApiError, parseApiErrorAsync } from "../utils/apiError";
import { PublishAiContext } from "@ch2/ai-assistant/ActiveAiView";
import {
  buildLandLongTermContext,
  buildLandMatrixTrendContext,
  buildLandRegressionContext,
  landFiltersFromRequest,
  landPeriodFromRequest,
} from "../api/aiContext";
import { formatMatrixBucketAxisLabel } from "../utils/matrixYearlyLabels";
import { resolveLongTermTargetsForFetch } from "../utils/longTermTargets";
import { useProductAccess } from "@ch2/macro-shell/productAccess";
import { PrivateFeatureBadge, useFeature } from "@ch2/macro-shell/features";
import { useAppStore } from "../store";
import MatrixCellHistogramChart from "./MatrixCellHistogramChart";
import LandTraitConsentModal from "./LandTraitConsentModal";
import LandMatrixTabsGuide from "./LandMatrixTabsGuide";
import { formatZoneComposition } from "./MatrixStatsTable";
import MatrixCellTransactionTable from "./MatrixCellTransactionTable";
import MatrixCellTransactionAggregate from "./MatrixCellTransactionAggregate";
import MatrixYearlyTrendChart from "./MatrixYearlyTrendChart";
import LandRegressionResults from "./LandRegressionResults";
import {
  availableCategoryFlags,
  CATEGORY_FLAG_LABEL,
  DEFAULT_CATEGORY_CHOICE,
  withCategoryFlags,
  type CategoryChoice,
} from "./LandRegressionCategory";
import LandRegressionScatterSection from "./LandRegressionScatterSection";
import LandPredictPanel from "./LandPredictPanel";
import ZoneCaution from "./ZoneCaution";
import MultiRegionTrendChart from "./MultiRegionTrendChart";
import AnalysisHelpPanel from "./AnalysisHelpPanel";
import DraggableModalShell from "./DraggableModalShell";
import { buildLongTermTrendExplain } from "../constants/longTermTrendExplain";
import { buildWeightedMeanCombinedSeries, longTermSeriesToTrendSeries } from "../utils/longTermCombinedTrend";
import {
  buildHistogramExplain,
  buildMatrixCellTrendExplain,
  buildTransactionAggregateExplain,
  buildTransactionListExplain,
} from "../constants/landStatsExplain";
import type { LandTxDrillDownFilters } from "../utils/landTxAggregate";
import type { LandTxSortKey } from "../utils/landTxDisplay";

function defaultPaidMatrixModalSize(): { width: number; height: number } {
  if (typeof window === "undefined") return { width: 1152, height: 640 };
  return {
    width: Math.min(1152, window.innerWidth - 32),
    height: Math.min(Math.round(window.innerHeight * 0.88), Math.max(520, window.innerHeight - 48)),
  };
}

function sortMatrixRows(rows: MatrixYearlyStat[]): MatrixYearlyStat[] {
  return [...rows].sort((a, b) => {
    const ka =
      a.bucket_index != null && Number.isFinite(Number(a.bucket_index))
        ? Number(a.bucket_index)
        : a.year ?? 0;
    const kb =
      b.bucket_index != null && Number.isFinite(Number(b.bucket_index))
        ? Number(b.bucket_index)
        : b.year ?? 0;
    return ka - kb;
  });
}

function detectRollingBucketRows(rows: MatrixYearlyStat[]): boolean {
  return rows.some(
    (r) => r.bucket_index != null && Number.isFinite(Number(r.bucket_index)),
  );
}

function formatIsoDateBrief(d: string | null | undefined): string {
  if (!d || typeof d !== "string") return "";
  const t = d.slice(0, 10);
  return t || d;
}

function rowStableKey(r: MatrixYearlyStat, idx: number): string {
  if (r.bucket_index != null && Number.isFinite(Number(r.bucket_index))) {
    return `b:${r.bucket_index}`;
  }
  if (r.year != null) return `y:${r.year}`;
  return `i:${idx}`;
}

interface Props {
  open: boolean;
  onClose: () => void;
  loading: boolean;
  error: string | null;
  zoneType: string;
  landCategory: string;
  /** category=지목, group=지목군 — 헤더 표시용 */
  matrixMode?: "category" | "group";
  /** 행 축: zone=용도지역(기본), zone_group=용도군 — 장기 탭 숨김·용도지역 열 표시 */
  rowAxis?: "zone" | "zone_group";
  /** 용도군 칸의 구성 용도지역 건수 (매트릭스 칸 값) */
  zoneComposition?: Record<string, number> | null;
  rows: MatrixYearlyStat[];
  /** matrix-yearly 호출과 동일한 필터 본문 (분포·원데이터 API 재사용) */
  filterRequest: MatrixYearlyRequest | null;
  /** 적용 범위 안내(기본: 필터 분석 기준 문구) */
  scopeNote?: string;
  /** AI 문맥 지역명 (예: "충청북도 단양군 영춘면") */
  aiRegionLabel?: string;
  /** 기준월(YYYY-MM-01). 만년력 추이에서 기준월이 속한 해를 부분 연도로 표시한다. */
  aiAsOfMonth?: string | null;
  /** 이 칸의 분석 기간 전체 통계(매트릭스 칸 값) — AI 계산 기준 */
  aiCellStats?: StatsResult | null;
}

type PanelMode = "trend" | "longTerm" | "histogram" | "transactions" | "regression";
type LtPriceMetric = "mean" | "median";
type TxSubView = "list" | "aggregate";

function fmtLtPrice(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return Number(v).toLocaleString("ko-KR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
}

function rollingRowsForChart(
  rows: MatrixYearlyStat[],
  metric: LtPriceMetric,
  quartiles: boolean,
): MatrixYearlyStat[] {
  return rows.map((r) => ({
    ...r,
    mean_unit_price_per_sqm:
      metric === "median" ? (r.median_unit_price_per_sqm ?? null) : r.mean_unit_price_per_sqm,
    band_low: metric === "median" && quartiles ? (r.p25_unit_price_per_sqm ?? null) : null,
    band_high: metric === "median" && quartiles ? (r.p75_unit_price_per_sqm ?? null) : null,
  }));
}

function ltPointsToChartRows(
  points: LongTermTrendPoint[],
  metric: LtPriceMetric,
): MatrixYearlyStat[] {
  return [...points]
    .sort((a, b) => a.year - b.year)
    .map((p) => ({
      year: p.year,
      bucket_index: null,
      period_start: null,
      period_end: null,
      chart_label: null,
      count: p.count,
      mean_unit_price_per_sqm:
        metric === "median" ? (p.median ?? null) : (p.mean ?? null),
      band_low: metric === "median" ? (p.p25 ?? null) : null,
      band_high: metric === "median" ? (p.p75 ?? null) : null,
    }));
}

/** 매트릭스 칸당 건수는 보통 수백 — fetchAllMatrixCellTransactions 로 최대 1만 건 일괄 로드 */

/** 유료 매트릭스 칸: 연도별 추이 + 단가 분포 + 원거래 목록 */
export default function PaidMatrixYearlyModal({
  open,
  onClose,
  loading,
  error,
  zoneType,
  landCategory,
  matrixMode = "category",
  rowAxis = "zone",
  zoneComposition = null,
  rows,
  filterRequest,
  scopeNote,
  aiRegionLabel,
  aiAsOfMonth,
  aiCellStats,
}: Props) {
  const { entitled, narrow, requestPaid } = useProductAccess();
  const [panel, setPanel] = useState<PanelMode>("trend");
  useEffect(() => {
    if (narrow) setPanel("trend");
  }, [narrow]);
  const [histScope, setHistScope] = useState<"all" | "single">("all");
  /** calendar year 또는 롤링 bucket_index (histogram single 대상 키) */
  const [histSliceKey, setHistSliceKey] = useState<number | null>(null);
  const [histLoading, setHistLoading] = useState(false);
  const [histError, setHistError] = useState<string | null>(null);
  const [histData, setHistData] = useState<MatrixCellHistogramResponse | null>(null);

  const [txLoading, setTxLoading] = useState(false);
  const [txError, setTxError] = useState<string | null>(null);
  const [txData, setTxData] = useState<MatrixCellTransactionsResponse | null>(null);
  const [txSubView, setTxSubView] = useState<TxSubView>("list");
  const [txExternalFilters, setTxExternalFilters] = useState<
    Partial<Record<LandTxSortKey, Set<string>>>
  >({});
  const [txExternalFilterToken, setTxExternalFilterToken] = useState(0);

  const [regVars, setRegVars] = useState<LandRegressionVariables>({
    area_sqm: true,
    log_area: true,
    road_condition: true,
    deal_type: true,
    partial_ownership: false,
    year_trend: true,
    beopjungri_fe: false,
    assessed_land_price: false,
  });
  const [categoryChoice, setCategoryChoice] = useState<CategoryChoice>(DEFAULT_CATEGORY_CHOICE);
  const [regModelType, setRegModelType] = useState<"log" | "linear">("log");
  const [categoricalMissing, setCategoricalMissing] = useState<"keep_unknown" | "drop">("keep_unknown");
  const [regExcludeOutlier, setRegExcludeOutlier] = useState(false);
  const [regLoading, setRegLoading] = useState(false);
  const [regError, setRegError] = useState<string | null>(null);
  const [regResult, setRegResult] = useState<LandRegressionResponse | null>(null);
  const [regSuggestion, setRegSuggestion] = useState<LandRegressionSuggestResponse | null>(null);
  const [regBody, setRegBody] = useState<LandRegressionRequest | null>(null);
  const [regSuggestionBody, setRegSuggestionBody] = useState<LandRegressionRequest | null>(null);

  const [txExportLoading, setTxExportLoading] = useState(false);
  const [txExportError, setTxExportError] = useState<string | null>(null);
  const [traitEnrich, setTraitEnrich] = useState(false);
  const [traitConsentOpen, setTraitConsentOpen] = useState(false);
  // D-085: 비공개 기능은 그리지 않는다. 대장 연결이 꺼져 있으면 공시지가 요청도 보내지 않는다.
  const landRegressionOn = useFeature("land_regression");
  const ledgerOn = useFeature("land_ledger_link");
  const traitEnrichOn = traitEnrich && ledgerOn;
  useEffect(() => {
    if (!landRegressionOn && panel === "regression") setPanel("trend");
  }, [landRegressionOn, panel]);
  const zoneGroupRows = rowAxis === "zone_group";
  useEffect(() => {
    // 장기 추세는 연간 마트(용도지역)만 있어 용도군 칸에서는 쓰지 않는다.
    if (zoneGroupRows && panel === "longTerm") setPanel("trend");
  }, [zoneGroupRows, panel]);
  useEffect(() => {
    if (ledgerOn) return;
    setTraitEnrich(false);
    setTraitConsentOpen(false);
    setRegVars((v) => (v.assessed_land_price ? { ...v, assessed_land_price: false } : v));
  }, [ledgerOn]);

  const [ltLoading, setLtLoading] = useState(false);
  const [ltError, setLtError] = useState<string | null>(null);
  const [ltData, setLtData] = useState<LongTermTrendResponse | null>(null);
  const [ltMetric, setLtMetric] = useState<LtPriceMetric>("mean");
  const [showQuartiles, setShowQuartiles] = useState(false);
  const [rollMetric, setRollMetric] = useState<LtPriceMetric>("mean");
  const [rollQuartiles, setRollQuartiles] = useState(false);
  const [defaultSize] = useState(defaultPaidMatrixModalSize);

  useEffect(() => {
    if (open) {
      setPanel("trend");
      setHistScope("all");
      setHistSliceKey(null);
      setHistData(null);
      setHistError(null);
      setTxData(null);
      setTxError(null);
      setTxSubView("list");
      setTxExternalFilters({});
      setTxExternalFilterToken(0);
      setLtData(null);
      setLtError(null);
      setLtMetric("mean");
      setShowQuartiles(false);
      setRollMetric("mean");
      setRollQuartiles(false);
      setRegResult(null);
      setRegSuggestion(null);
      setRegError(null);
      setRegBody(null);
    }
  }, [open, zoneType, landCategory]);

  useEffect(() => {
    // 앞 칸에서 끈 선택이 다음 칸·모드에 남지 않게 한다.
    setCategoryChoice(DEFAULT_CATEGORY_CHOICE);
  }, [open, zoneType, landCategory, matrixMode, rowAxis]);
  const categoryFlags = useMemo(
    () => availableCategoryFlags({ rowAxis, matrixMode, landCategory, zoneComposition }),
    [rowAxis, matrixMode, landCategory, zoneComposition],
  );

  const currentRegRequest = useMemo<LandRegressionRequest | null>(() => filterRequest ? ({
    ...filterRequest,
    variables: withCategoryFlags(regVars, categoryFlags, categoryChoice),
    model_type: regModelType,
    categorical_missing: categoricalMissing,
    exclude_outliers_iqr: !filterRequest.exclude_outlier && regExcludeOutlier,
    min_n: 15,
  }) : null, [filterRequest, regVars, categoryFlags, categoryChoice, regModelType, categoricalMissing, regExcludeOutlier]);
  const analysisPeriod = filterRequest?.rolling_matrix_period_start && filterRequest.rolling_matrix_period_end
    ? `${filterRequest.rolling_matrix_period_start} ~ ${filterRequest.rolling_matrix_period_end}`
    : filterRequest?.years?.length
      ? `${filterRequest.years.join(", ")}년`
      : filterRequest?.year_from != null || filterRequest?.year_to != null
        ? `${filterRequest.year_from ?? "최초"} ~ ${filterRequest.year_to ?? "최근"}`
        : "전체 계약연도";
  const regControlsStale = Boolean(regResult && regBody && contentSignature(regBody) !== contentSignature(currentRegRequest));
  const suggestionIsCurrent = contentSignature(regSuggestionBody) === contentSignature(currentRegRequest);

  const sortedRows = useMemo(() => sortMatrixRows(rows), [rows]);

  const isRolling = useMemo(
    () =>
      Boolean(
        (filterRequest?.rolling_matrix_period_end &&
          filterRequest?.rolling_bucket_count != null &&
          filterRequest.rolling_bucket_count > 0) ||
          detectRollingBucketRows(rows),
      ),
    [filterRequest, rows],
  );

  /** AI 문맥 라벨: 지역명 · 칸(또는 범위 안내). 지역명이 없으면 칸만 보인다. */
  const aiScopeLabel = [aiRegionLabel?.trim(), scopeNote?.trim() || `${zoneType} × ${landCategory}`]
    .filter(Boolean)
    .join(" · ");
  const aiRegressionContext = useMemo(() => {
    if (!regResult) return null;
    return buildLandRegressionContext(regResult, {
      regionLabel: aiScopeLabel,
      zoneType,
      landCategory,
      modelType: regModelType,
      controlsChanged: regControlsStale,
      request: regBody,
    });
  }, [regResult, aiScopeLabel, zoneType, landCategory, regModelType, regControlsStale, regBody]);

  const aiPanelContext = useMemo(() => {
    if (panel === "regression" && aiRegressionContext) return aiRegressionContext;
    if (panel === "trend" && sortedRows.length > 0) {
      return buildLandMatrixTrendContext(sortedRows, {
        regionLabel: aiScopeLabel,
        zoneType,
        landCategory,
        metric: isRolling ? rollMetric : "mean",
        isRolling,
        asOfMonth: aiAsOfMonth ?? null,
        cellStats: aiCellStats ?? null,
        scope: {
          regionLabel: aiScopeLabel,
          regionCodes: filterRequest?.region_codes ?? filterRequest?.region_selections?.map((unit) => unit.code) ?? null,
          period: landPeriodFromRequest(filterRequest),
          filters: landFiltersFromRequest(filterRequest),
          asOfMonth: aiAsOfMonth ?? null,
          statsReferenceDate: filterRequest?.rolling_stats_reference_date ?? null,
        },
      });
    }
    if (panel === "longTerm" && ltData && ltData.series.length > 0) {
      return buildLandLongTermContext(ltData, { regionLabel: aiScopeLabel });
    }
    return null;
  }, [panel, aiRegressionContext, sortedRows, ltData, aiScopeLabel, zoneType, landCategory, isRolling, rollMetric, aiAsOfMonth, aiCellStats, filterRequest]);

  useEffect(() => {
    if (sortedRows.length === 0) return;
    const keys = sortedRows
      .map((r) => (isRolling ? r.bucket_index : r.year))
      .filter((k): k is number => typeof k === "number" && Number.isFinite(k));
    if (keys.length === 0) return;
    setHistSliceKey((prev) => {
      if (prev != null && keys.includes(prev)) return prev;
      return keys[0]!;
    });
  }, [sortedRows, isRolling]);

  const tierSelection = useAppStore((s) => s.tierSelection);

  useEffect(() => {
    if (!open || panel !== "longTerm" || !filterRequest) return;
    const targets = resolveLongTermTargetsForFetch(
      tierSelection,
      filterRequest.region_codes ?? [],
    );
    if (targets.length === 0) {
      setLtError("장기 추세는 지역 코드가 필요합니다.");
      setLtData(null);
      return;
    }
    let cancelled = false;
    setLtLoading(true);
    setLtError(null);
    setLtData(null);
    (async () => {
      try {
        const data = await fetchLongTermTrend({
          region_targets: targets,
          zone_type: zoneType,
          land_category: landCategory,
          matrix_mode: matrixMode,
        });
        if (!cancelled) setLtData(data);
      } catch (e) {
        if (!cancelled) {
          setLtData(null);
          setLtError(parseApiError(e).message);
        }
      } finally {
        if (!cancelled) setLtLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, panel, filterRequest, zoneType, landCategory, tierSelection, matrixMode]);

  useEffect(() => {
    if (!open || panel !== "histogram" || !filterRequest) return;
    const sliceKeyForReq =
      histScope === "single"
        ? isRolling
          ? histSliceKey ?? sortedRows[0]?.bucket_index ?? null
          : histSliceKey ?? sortedRows[0]?.year ?? null
        : null;
    if (histScope === "single" && sliceKeyForReq == null) return;

    let cancelled = false;
    (async () => {
      setHistLoading(true);
      setHistError(null);
      try {
        const body: MatrixCellHistogramRequest = {
          ...filterRequest,
          histogram_scope: histScope,
          bin_count: 20,
        };
        if (histScope === "all") {
          body.histogram_year = null;
          body.histogram_bucket_index = null;
        } else if (isRolling) {
          body.histogram_bucket_index = sliceKeyForReq;
          body.histogram_year = null;
        } else {
          body.histogram_year = sliceKeyForReq;
          body.histogram_bucket_index = null;
        }
        const data = await fetchMatrixCellHistogram(body);
        if (!cancelled) setHistData(data);
      } catch (e) {
        if (!cancelled) {
          setHistData(null);
          setHistError(parseApiError(e).message);
        }
      } finally {
        if (!cancelled) setHistLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, panel, filterRequest, histScope, histSliceKey, isRolling, sortedRows]);

  useEffect(() => {
    if (!open || panel !== "transactions") return;
    setTxSubView("list");
    setTxExternalFilters({});
    setTxExternalFilterToken(0);
  }, [open, panel, filterRequest]);

  useEffect(() => {
    if (!open || panel !== "transactions" || !filterRequest) return;
    let cancelled = false;
    (async () => {
      setTxLoading(true);
      setTxError(null);
      try {
        const data = await fetchAllMatrixCellTransactions({
          ...filterRequest,
          trait_enrich: traitEnrichOn,
        });
        if (!cancelled) setTxData(data);
      } catch (e) {
        if (!cancelled) {
          setTxData(null);
          setTxError(parseApiError(e).message);
        }
      } finally {
        if (!cancelled) setTxLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, panel, filterRequest, traitEnrichOn]);

  useEffect(() => {
    if (panel !== "transactions") return;
    setTxExportError(null);
  }, [panel, filterRequest]);

  const handleTxExport = useCallback(async () => {
    if (!filterRequest) return;
    setTxExportLoading(true);
    setTxExportError(null);
    try {
      await downloadMatrixCellTransactionsCsv({
        ...filterRequest,
        trait_enrich: traitEnrichOn,
      });
    } catch (e) {
      const parsed = await parseApiErrorAsync(e);
      setTxExportError(parsed.message);
    } finally {
      setTxExportLoading(false);
    }
  }, [filterRequest, traitEnrichOn]);

  const handleAggregateDrillDown = useCallback((filters: LandTxDrillDownFilters) => {
    setTxExternalFilters(
      Object.fromEntries(
        Object.entries(filters).map(([k, v]) => [k, new Set(v)]),
      ),
    );
    setTxExternalFilterToken((t) => t + 1);
    setTxSubView("list");
  }, []);

  const canDetail = Boolean(filterRequest) && !loading && !error && rows.length > 0;

  const detailTabs = useMemo(() => {
    const tabs: { id: PanelMode; label: string }[] = [
      { id: "trend", label: isRolling ? "롤링 구간" : "선택 연도" },
      { id: "histogram", label: "단가 분포" },
      { id: "transactions", label: "거래 목록" },
      { id: "regression", label: "회귀 분석" },
      { id: "longTerm", label: "장기 추세" },
    ];
    const visible = zoneGroupRows ? tabs.filter((t) => t.id !== "longTerm") : tabs;
    return landRegressionOn ? visible : visible.filter((t) => t.id !== "regression");
  }, [isRolling, landRegressionOn, zoneGroupRows]);

  const ltPriceLabel = ltMetric === "median" ? "중앙값" : "평균";
  const rollPriceLabel = rollMetric === "median" ? "중앙값" : "평균";
  const rollChartRows = useMemo(
    () => (isRolling ? rollingRowsForChart(sortedRows, rollMetric, rollQuartiles) : sortedRows),
    [isRolling, sortedRows, rollMetric, rollQuartiles],
  );

  const ltCombinedSeries = useMemo(() => {
    if (ltMetric !== "mean" || !ltData || ltData.series.length < 2) return null;
    return buildWeightedMeanCombinedSeries(ltData.series);
  }, [ltData, ltMetric]);

  const ltExplain = useMemo(() => {
    if (!filterRequest) return null;
    const targets = resolveLongTermTargetsForFetch(
      tierSelection,
      filterRequest.region_codes ?? [],
    );
    let referenceOnlyYears = 0;
    if (ltData) {
      const refYears = new Set<number>();
      for (const s of ltData.series) {
        for (const p of s.points) {
          if (p.reference_only) refYears.add(p.year);
        }
      }
      referenceOnlyYears = refYears.size;
    }
    return buildLongTermTrendExplain({
      zoneType,
      landCategory,
      metric: ltMetric,
      targets,
      yearFrom: ltData?.year_from,
      yearTo: ltData?.year_to,
      seriesCount: ltData?.series.length ?? targets.length,
      referenceOnlyYears,
    });
  }, [
    filterRequest,
    tierSelection,
    zoneType,
    landCategory,
    ltMetric,
    ltData,
  ]);

  const histogramRollingBucketLabel =
    histData?.histogram_bucket_index != null
      ? (() => {
          const bi = histData.histogram_bucket_index;
          const rm = sortedRows.find(
            (r) => r.bucket_index != null && r.bucket_index === bi,
          );
          return rm ? formatMatrixBucketAxisLabel(rm) : `버킷 ${bi}`;
        })()
      : null;

  const trendExplain = useMemo(
    () => buildMatrixCellTrendExplain(isRolling),
    [isRolling],
  );
  const histogramExplain = useMemo(() => buildHistogramExplain(), []);
  const txExplain = useMemo(() => {
    if (!filterRequest) return null;
    const base = {
      zoneType,
      landCategory,
      total: txData?.total,
      loadedCount: txData?.items.length,
      excludeOutlier: filterRequest.exclude_outlier,
      outlierMultiplier: filterRequest.outlier_iqr_multiplier,
    };
    if (txSubView === "aggregate") {
      return buildTransactionAggregateExplain(base);
    }
    return buildTransactionListExplain(base);
  }, [
    filterRequest,
    zoneType,
    landCategory,
    txData?.total,
    txData?.items.length,
    txSubView,
  ]);

  if (!open) return null;

  return (
    <>
    <DraggableModalShell
      open={open}
      onClose={onClose}
      initialFullscreen={narrow && isRolling}
      titleId="paid-matrix-yearly-title"
      title={isRolling ? "롤링 구간별 평균 변동" : "연도별 평균 변동"}
      headerActions={!narrow && canDetail ? <LandMatrixTabsGuide /> : null}
      subtitle={
        <>
          {zoneGroupRows ? "용도군" : "용도"}{" "}
          <span className="font-semibold text-slate-700">{zoneType}</span> ·{" "}
          {matrixMode === "group" ? "지목군" : "지목"}{" "}
          <span className="font-semibold text-slate-700">{landCategory}</span>
          {filterRequest && (
            <span className="block text-xs mt-1 text-slate-600">
              {panel === "longTerm"
                ? "장기 추세 · 별도 기간 기준"
                : `분석 기준: ${analysisPeriod} · ${filterRequest.exclude_outlier ? `IQR ${filterRequest.outlier_iqr_multiplier}` : "IQR 미적용"}`}
            </span>
          )}
          {matrixMode === "group" && !zoneGroupRows ? (
            <span className="block text-xs mt-1 text-slate-400">
              용도 × 지목군 모드 — 구성 지목 거래를 원장에서 재집계합니다.
            </span>
          ) : null}
          {zoneGroupRows ? (
            <span className="block text-xs mt-1 text-slate-400" data-testid="zone-group-modal-note">
              용도군 모드 — 구성 용도지역
              {matrixMode === "group" ? "·지목" : ""} 거래를 원장에서 재집계합니다.
              {formatZoneComposition(zoneComposition) ? (
                <span className="block text-slate-600">
                  구성: {formatZoneComposition(zoneComposition)}
                </span>
              ) : null}
            </span>
          ) : null}
          {scopeNote ? (
            <span className="block text-xs mt-1 text-slate-400">{scopeNote}</span>
          ) : null}
        </>
      }
      headerExtra={
        !narrow && canDetail ? (
          <div
            className="inline-flex flex-wrap rounded-md border border-slate-200 bg-slate-50 p-0.5 gap-0.5"
            role="tablist"
            aria-label="보기 형식"
          >
            {detailTabs.map(({ id, label }) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={panel === id}
                className={`px-3 py-1.5 text-sm font-medium rounded transition-colors ${
                  panel === id
                    ? "bg-white text-slate-800 shadow-sm border border-slate-100"
                    : "text-slate-500 hover:text-slate-700"
                }`}
                onClick={() => {
                  if (!entitled && id !== "trend") {
                    requestPaid();
                    return;
                  }
                  if (!entitled && !isRolling) {
                    requestPaid();
                    return;
                  }
                  setPanel(id);
                }}
              >
                {label}
                {id === "regression" && <PrivateFeatureBadge feature="land_regression" />}
              </button>
            ))}
          </div>
        ) : null
      }
      usePortal
      escapeCapture
      resizable
      zClassName="z-[130]"
      backdropClassName="bg-black/35"
      defaultWidth={defaultSize.width}
      defaultHeight={defaultSize.height}
      minWidth={480}
      minHeight={360}
      maxWidthClass="max-w-6xl"
      bodyClassName="flex-1 min-h-0 overflow-auto px-4 py-3 space-y-4 flex flex-col"
    >
          <PublishAiContext context={aiPanelContext} />
          {loading && (
            <p className="text-xs text-slate-400 text-center py-6">
              {isRolling ? "구간별 집계 중…" : "연도별 집계 중…"}
            </p>
          )}
          {error && (
            <p className="text-xs text-red-500 text-center py-6">{error}</p>
          )}
          {!loading && !error && rows.length === 0 && (
            <p className="text-xs text-slate-400 text-center py-6">
              {isRolling ? "표시할 구간별 데이터가 없습니다." : "표시할 연도별 데이터가 없습니다."}
            </p>
          )}

          {canDetail && panel === "longTerm" && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <p className="text-sm text-amber-900 bg-amber-50 border border-amber-200 rounded-md px-2 py-1.5 leading-relaxed flex-1 min-w-[12rem]">
                  {ltData?.disclaimer ??
                    (matrixMode === "group"
                      ? `장기 추세: 만년력 연도·용도×지목군 기준${isRolling ? " · 롤링 창과 기간 축이 다름" : ""} · 도로·면적·이상치·지분 필터 미적용 · 평균 모드에서 복수지역 가중 통합선(아래 별도 칸)`
                      : `장기 추세: 만년력 연도·용도×지목 기준${isRolling ? " · 롤링 창과 기간 축이 다름" : ""} · 도로·면적·이상치·지분 필터 미적용 · 평균 모드에서 복수지역 가중 통합선(아래 별도 칸)`)}
                </p>
                <div className="flex items-center gap-2 shrink-0">
                  <AnalysisHelpPanel explain={ltExplain} />
                  <div
                    className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-0.5"
                    role="group"
                    aria-label="추세선 기준"
                  >
                  {(
                    [
                      ["mean", "평균"],
                      ["median", "중앙값"],
                    ] as const
                  ).map(([id, label]) => (
                    <button
                      key={id}
                      type="button"
                      aria-pressed={ltMetric === id}
                      className={`px-3 py-1.5 text-sm font-medium rounded transition-colors ${
                        ltMetric === id
                          ? "bg-white text-slate-800 shadow-sm border border-slate-100"
                          : "text-slate-500 hover:text-slate-700"
                      }`}
                      onClick={() => {
                        setLtMetric(id);
                        if (id !== "median") setShowQuartiles(false);
                      }}
                    >
                      {label}
                    </button>
                  ))}
                  <button
                    type="button"
                    aria-pressed={ltMetric === "median" && showQuartiles}
                    disabled={ltMetric !== "median"}
                    className={`px-3 py-1.5 text-sm font-medium rounded transition-colors ${
                      ltMetric !== "median"
                        ? "text-slate-300 cursor-not-allowed"
                        : showQuartiles
                          ? "bg-white text-slate-800 shadow-sm border border-slate-100"
                          : "text-slate-500 hover:text-slate-700"
                    }`}
                    onClick={() => setShowQuartiles((v) => !v)}
                  >
                    25·75
                  </button>
                  </div>
                </div>
              </div>
              {ltLoading && (
                <p className="text-xs text-slate-400 text-center py-6">장기 추세 불러오는 중…</p>
              )}
              {ltError && (
                <p className="text-xs text-red-500 text-center py-6">{ltError}</p>
              )}
              {!ltLoading && !ltError && ltData && ltData.series.length === 0 && (
                <p className="text-xs text-slate-400 text-center py-6">
                  표시할 장기 추세 데이터가 없습니다.
                </p>
              )}
              {!ltLoading &&
                !ltError &&
                ltData &&
                ltData.series.length >= 2 && (
                  <div className="space-y-3">
                    <p className="text-xs text-indigo-700 bg-indigo-50 border border-indigo-100 rounded px-2 py-1">
                      {ltData.series.length}개 지역 비교 · {ltData.year_from}–{ltData.year_to} ·{" "}
                      {ltPriceLabel}
                      {ltMetric === "mean"
                        ? " · 통합(가중평균)은 아래 별도 칸"
                        : showQuartiles
                          ? " · 지역별 중앙값 · 25·75는 아래 표 · 통합선 없음"
                          : " · 지역별 중앙값 · 통합선 없음"}
                    </p>
                    <div className="rounded-lg border border-slate-100 bg-slate-50/60 px-2 py-3 overflow-x-auto">
                      <p className="text-xs font-semibold text-slate-600 px-1 mb-2">
                        지역별 연도 추이 (꺾은선)
                      </p>
                      <MultiRegionTrendChart
                        series={longTermSeriesToTrendSeries(ltData.series, ltMetric)}
                        metricLabel={`${ltPriceLabel}(만원/㎡)`}
                        showQuartiles={showQuartiles}
                      />
                    </div>
                    {showQuartiles &&
                      ltData.series.map((s) => (
                        <div key={`${s.region_level}:${s.region_code}`} className="rounded-lg border border-slate-100 bg-white overflow-hidden">
                          <p className="text-xs font-semibold text-slate-700 px-3 pt-3 pb-1">{s.region_name}</p>
                          <table className="w-full text-xs border-collapse">
                            <thead>
                              <tr className={simpleTableHeadClass("neutral")}>
                                <th className="border border-slate-200 px-2 py-1.5 text-left font-medium">연도</th>
                                <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">건수</th>
                                <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">25%</th>
                                <th className="border border-slate-200 px-2 py-1.5 text-right font-bold text-blue-700">중앙값</th>
                                <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">75%</th>
                              </tr>
                            </thead>
                            <tbody className="text-slate-800">
                              {[...s.points]
                                .sort((a, b) => a.year - b.year)
                                .map((p) => (
                                  <tr key={`${s.region_code}-${p.year}`} className={p.reference_only ? "opacity-60" : undefined}>
                                    <td className="border border-slate-200 px-2 py-1 tabular-nums">
                                      {p.year}
                                      {p.reference_only ? <span className="ml-1 text-[10px] text-amber-700">참고</span> : null}
                                    </td>
                                    <td className="border border-slate-200 px-2 py-1 text-right tabular-nums">{p.count.toLocaleString("ko-KR")}</td>
                                    <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-slate-600">{fmtLtPrice(p.p25)}</td>
                                    <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-blue-600 font-bold">{fmtLtPrice(p.median)}</td>
                                    <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-slate-600">{fmtLtPrice(p.p75)}</td>
                                  </tr>
                                ))}
                            </tbody>
                          </table>
                        </div>
                      ))}
                    {ltCombinedSeries && (
                      <div className="rounded-lg border border-slate-200 bg-white px-2 py-3 overflow-x-auto">
                        <p className="text-xs font-semibold text-slate-700 px-1 mb-0.5">
                          통합(거래수 가중평균)
                        </p>
                        <p className="text-[10px] text-slate-500 px-1 mb-2">
                          Σ(n·지역평균) / Σn · 지역별 선과 축·스케일은 독립
                        </p>
                        <MultiRegionTrendChart
                          series={[ltCombinedSeries]}
                          metricLabel="통합 평균(만원/㎡)"
                        />
                      </div>
                    )}
                  </div>
                )}
              {!ltLoading &&
                !ltError &&
                ltData?.series.length === 1 &&
                ltData.series.map((s) => {
                  const chartRows = ltPointsToChartRows(s.points, ltMetric);
                  if (chartRows.length === 0) return null;
                  return (
                    <div key={`${s.region_level}:${s.region_code}`} className="space-y-2">
                      <p className="text-[11px] font-semibold text-slate-700">
                        {s.region_name}{" "}
                        <span className="font-normal text-slate-400">
                          ({ltData.year_from}–{ltData.year_to} · {ltPriceLabel})
                        </span>
                      </p>
                      <div className="rounded-lg border border-slate-100 bg-slate-50/60 px-2 py-3 overflow-x-auto">
                        <MatrixYearlyTrendChart
                          rows={chartRows}
                          xSpacingScale={1.5}
                          priceLabel={`${ltPriceLabel}(만원/㎡)`}
                          showQuartiles={showQuartiles}
                        />
                      </div>
                      <div className="rounded-lg border border-slate-100 bg-white overflow-hidden">
                        <table className="w-full text-xs border-collapse">
                          <thead>
                            <tr className={simpleTableHeadClass("neutral")}>
                              <th className="border border-slate-200 px-2 py-1.5 text-left font-medium">
                                연도
                              </th>
                              <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">
                                건수
                              </th>
                              {showQuartiles && (
                                <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">
                                  25%
                                </th>
                              )}
                              <th className="border border-slate-200 px-2 py-1.5 text-right font-bold text-blue-700">
                                {ltPriceLabel}(만원/㎡)
                              </th>
                              {showQuartiles && (
                                <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">
                                  75%
                                </th>
                              )}
                            </tr>
                          </thead>
                          <tbody className="text-slate-800">
                            {chartRows.map((r) => (
                              <tr
                                key={`${s.region_code}-${r.year}`}
                                className={
                                  s.points.find((p) => p.year === r.year)?.reference_only
                                    ? "opacity-60"
                                    : undefined
                                }
                              >
                                <td className="border border-slate-200 px-2 py-1 tabular-nums">
                                  {r.year}
                                  {s.points.find((p) => p.year === r.year)?.reference_only ? (
                                    <span className="ml-1 text-[10px] text-amber-700">참고</span>
                                  ) : null}
                                </td>
                                <td className="border border-slate-200 px-2 py-1 text-right tabular-nums">
                                  {r.count.toLocaleString("ko-KR")}
                                </td>
                                {showQuartiles && (
                                  <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-slate-600">
                                    {fmtLtPrice(r.band_low)}
                                  </td>
                                )}
                                <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-blue-600 font-bold">
                                  {r.mean_unit_price_per_sqm != null
                                    ? Number(r.mean_unit_price_per_sqm).toLocaleString("ko-KR", {
                                        minimumFractionDigits: 1,
                                        maximumFractionDigits: 1,
                                      })
                                    : "—"}
                                </td>
                                {showQuartiles && (
                                  <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-slate-600">
                                    {fmtLtPrice(r.band_high)}
                                  </td>
                                )}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  );
                })}
            </div>
          )}

          {canDetail && panel === "trend" && (
            <>
              <div className="rounded-lg border border-slate-100 bg-slate-50/60 px-2 py-3">
                <div className="flex flex-wrap items-center justify-between gap-2 px-1 mb-2">
                  <div className="flex items-center gap-1">
                    <p className="text-xs font-semibold text-slate-600">추이 (꺾은선)</p>
                    <AnalysisHelpPanel explain={trendExplain} />
                  </div>
                  {isRolling && (
                    <div
                      className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-0.5"
                      role="group"
                      aria-label="롤링 구간 단가 기준"
                    >
                      {(
                        [
                          ["mean", "평균"],
                          ["median", "중앙값"],
                        ] as const
                      ).map(([id, label]) => (
                        <button
                          key={id}
                          type="button"
                          aria-pressed={rollMetric === id}
                          className={`px-2.5 py-1 text-xs font-medium rounded transition-colors ${
                            rollMetric === id
                              ? "bg-white text-slate-800 shadow-sm border border-slate-100"
                              : "text-slate-500 hover:text-slate-700"
                          }`}
                          onClick={() => {
                            setRollMetric(id);
                            if (id !== "median") setRollQuartiles(false);
                          }}
                        >
                          {label}
                        </button>
                      ))}
                      <button
                        type="button"
                        aria-pressed={rollMetric === "median" && rollQuartiles}
                        disabled={rollMetric !== "median"}
                        className={`px-2.5 py-1 text-xs font-medium rounded transition-colors ${
                          rollMetric !== "median"
                            ? "text-slate-300 cursor-not-allowed"
                            : rollQuartiles
                              ? "bg-white text-slate-800 shadow-sm border border-slate-100"
                              : "text-slate-500 hover:text-slate-700"
                        }`}
                        onClick={() => setRollQuartiles((v) => !v)}
                      >
                        25·75
                      </button>
                    </div>
                  )}
                </div>
                {isRolling && rollMetric === "median" && (
                  <p className="text-[11px] text-slate-500 px-1 mb-2">
                    {narrow
                      ? "이 구간의 중앙값입니다. 25·75도 같은 목록입니다."
                      : "이 구간에 적용한 필터와 이상치 제외 뒤 거래의 중앙값입니다. 25·75도 같은 목록입니다. 장기 추세 탭의 만년력 연도 값과 다릅니다."}
                  </p>
                )}
                <MatrixYearlyTrendChart
                  rows={rollChartRows}
                  priceLabel={`${rollPriceLabel}(만원/㎡)`}
                  showQuartiles={isRolling && rollMetric === "median" && rollQuartiles}
                />
              </div>
              <div className="rounded-lg border border-slate-100 bg-white overflow-hidden">
                <p className="text-xs font-semibold text-slate-600 px-3 pt-3 pb-1">
                  {isRolling
                    ? "구간별 수치 (같은 조건 요약 집계)"
                    : "연도별 수치 (같은 조건 요약 집계)"}
                </p>
                <table className="w-full text-xs border-collapse">
                  <thead>
                    <tr className={simpleTableHeadClass("neutral")}>
                      <th className="border border-slate-200 px-2 py-1.5 text-left font-medium">
                        {isRolling ? "구간" : "연도"}
                      </th>
                      <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">
                        건수
                      </th>
                      {isRolling && rollMetric === "median" && rollQuartiles && (
                        <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">
                          25%
                        </th>
                      )}
                      <th className="border border-slate-200 px-2 py-1.5 text-right font-bold text-blue-700">
                        {isRolling ? `${rollPriceLabel}(만원/㎡)` : "평균(만원/㎡)"}
                      </th>
                      {isRolling && rollMetric === "median" && rollQuartiles && (
                        <th className="border border-slate-200 px-2 py-1.5 text-right font-medium">
                          75%
                        </th>
                      )}
                    </tr>
                  </thead>
                  <tbody className="text-slate-800">
                    {(isRolling ? rollChartRows : sortedRows).map((r, ri) => (
                      <tr key={rowStableKey(r, ri)}>
                        <td className="border border-slate-200 px-2 py-1 tabular-nums">
                          {formatMatrixBucketAxisLabel(r)}
                        </td>
                        <td className="border border-slate-200 px-2 py-1 text-right tabular-nums">
                          {r.count.toLocaleString("ko-KR")}
                        </td>
                        {isRolling && rollMetric === "median" && rollQuartiles && (
                          <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-slate-600">
                            {fmtLtPrice(r.p25_unit_price_per_sqm)}
                          </td>
                        )}
                        <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-blue-600 font-bold">
                          {r.mean_unit_price_per_sqm != null
                            ? Number(r.mean_unit_price_per_sqm).toLocaleString("ko-KR", {
                                minimumFractionDigits: 1,
                                maximumFractionDigits: 1,
                              })
                            : "—"}
                        </td>
                        {isRolling && rollMetric === "median" && rollQuartiles && (
                          <td className="border border-slate-200 px-2 py-1 text-right tabular-nums text-slate-600">
                            {fmtLtPrice(r.p75_unit_price_per_sqm)}
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {canDetail && panel === "histogram" && filterRequest && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <span className="text-slate-500">표본 범위</span>
                <select
                  value={histScope}
                  onChange={(e) =>
                    setHistScope(e.target.value === "single" ? "single" : "all")
                  }
                  className="border border-slate-200 rounded px-2 py-1 bg-white text-slate-800"
                >
                  <option value="all">{isRolling ? "필터 구간 전체" : "필터 연도 전체"}</option>
                  <option value="single">{isRolling ? "특정 구간만" : "특정 연도만"}</option>
                </select>
                {histScope === "single" && (
                  <select
                    value={histSliceKey ?? ""}
                    onChange={(e) => setHistSliceKey(Number(e.target.value))}
                    className="border border-slate-200 rounded px-2 py-1 bg-white text-slate-800"
                  >
                    {sortedRows.map((r, ri) => {
                      const optVal = isRolling ? r.bucket_index : r.year;
                      if (optVal == null) return null;
                      return (
                        <option key={rowStableKey(r, ri)} value={optVal}>
                          {formatMatrixBucketAxisLabel(r)} ({r.count.toLocaleString("ko-KR")}건)
                        </option>
                      );
                    })}
                  </select>
                )}
                <AnalysisHelpPanel explain={histogramExplain} className="ml-auto" />
              </div>
              {histLoading && (
                <p className="text-xs text-slate-400 text-center py-4">분포 계산 중…</p>
              )}
              {histError && (
                <p className="text-xs text-red-500 text-center py-4">{histError}</p>
              )}
              {!histLoading && !histError && histData && (
                <>
                  <p className="text-xs text-slate-500 leading-relaxed">
                    표본 수 <strong className="text-slate-700">{histData.n.toLocaleString("ko-KR")}</strong>
                    건 · 이상치 제외{" "}
                    <strong className="text-slate-700">{histData.exclude_outlier ? "적용" : "안 함"}</strong>
                    {histData.exclude_outlier ? (
                      <span>
                        {" "}
                        (IQR×{histData.outlier_iqr_multiplier})
                      </span>
                    ) : null}
                    {histData.histogram_scope === "single" ? (
                      isRolling && histogramRollingBucketLabel ? (
                        <span>
                          {" "}
                          · 대상 구간{" "}
                          <strong className="text-slate-700">
                            {histogramRollingBucketLabel}
                          </strong>
                          {histData.histogram_period_start &&
                          histData.histogram_period_end ? (
                            <span className="text-slate-500">
                              {" "}
                              ({formatIsoDateBrief(histData.histogram_period_start)}{" "}
                              ~ {formatIsoDateBrief(histData.histogram_period_end)})
                            </span>
                          ) : null}
                        </span>
                      ) : histData.histogram_year != null ? (
                        <span>
                          {" "}
                          · 대상 연도{" "}
                          <strong className="text-slate-700">{histData.histogram_year}</strong>
                        </span>
                      ) : null
                    ) : null}
                  </p>
                  <p className="text-[11px] text-slate-500 leading-relaxed">
                    최소 {fmtLtPrice(histData.min_unit_price_per_sqm)} · 25%{" "}
                    {fmtLtPrice(histData.p25_unit_price_per_sqm)} · 중앙값{" "}
                    {fmtLtPrice(histData.median_unit_price_per_sqm)} · 75%{" "}
                    {fmtLtPrice(histData.p75_unit_price_per_sqm)} · 최대{" "}
                    {fmtLtPrice(histData.max_unit_price_per_sqm)}
                    <span> (만원/㎡, 막대와 같은 표본)</span>
                  </p>
                  <div className="rounded-lg border border-slate-100 bg-slate-50/60 px-2 py-2">
                    <MatrixCellHistogramChart data={histData} />
                  </div>
                </>
              )}
            </div>
          )}

          {canDetail && panel === "transactions" && filterRequest && (
            <div className="space-y-2 flex flex-col flex-1 min-h-0">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 flex-1 space-y-1">
                  {txLoading && (
                    <p className="text-xs text-slate-400">목록 불러오는 중…</p>
                  )}
                  {txError && (
                    <p className="text-xs text-red-500">{txError}</p>
                  )}
                  {!txLoading && !txError && txData && (
                    <p className="text-[10px] text-slate-500">
                      전체{" "}
                      <strong className="text-slate-700">
                        {txData.total.toLocaleString("ko-KR")}
                      </strong>
                      건 · 이상치 제외{" "}
                      <strong className="text-slate-700">
                        {txData.exclude_outlier ? "적용" : "안 함"}
                      </strong>
                      {txData.exclude_outlier ? (
                        <span> (IQR×{txData.outlier_iqr_multiplier})</span>
                      ) : null}
                    </p>
                  )}
                  {txExportError && (
                    <p className="text-[10px] text-red-500">{txExportError}</p>
                  )}
                  {traitEnrichOn && !txLoading && !txError && txData && !txData.trait_enrich_applied && (
                    <p className="text-[10px] text-amber-700">
                      공시지가 자료를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.
                    </p>
                  )}
                  {traitEnrichOn && txData?.trait_enrich_applied && (
                    <p className="text-[11px] text-slate-600">거래단가 만원/㎡ · 공시지가 원/㎡</p>
                  )}
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {ledgerOn && (
                  <>
                  <label className="flex items-center gap-1 text-[11px] text-slate-700 whitespace-nowrap">
                    <input
                      type="checkbox"
                      checked={traitEnrich}
                      onChange={(e) => {
                        if (e.target.checked) {
                          setTraitConsentOpen(true);
                          return;
                        }
                        setTraitEnrich(false);
                      }}
                    />
                    공시지가 표시
                    <PrivateFeatureBadge feature="land_ledger_link" />
                  </label>
                  <button
                    type="button"
                    aria-label="공시지가 표시 안내"
                    onClick={() => setTraitConsentOpen(true)}
                    className="rounded-full border border-slate-300 w-5 h-5 text-xs text-slate-700"
                  >?</button>
                  </>
                  )}
                  {!txLoading && !txError && txData && (
                    <div
                      className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-0.5"
                      role="tablist"
                      aria-label="거래 보기"
                    >
                      {(
                        [
                          ["list", "목록"],
                          ["aggregate", "집계"],
                        ] as const
                      ).map(([id, label]) => (
                        <button
                          key={id}
                          type="button"
                          role="tab"
                          aria-selected={txSubView === id}
                          className={`px-2 py-0.5 text-[11px] rounded transition-colors ${
                            txSubView === id
                              ? "bg-white text-slate-800 shadow-sm border border-slate-100 font-medium"
                              : "text-slate-500 hover:text-slate-700"
                          }`}
                          onClick={() => setTxSubView(id)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  )}
                  <AnalysisHelpPanel explain={txExplain} />
                  <button
                    type="button"
                    disabled={txExportLoading}
                    onClick={() => void handleTxExport()}
                    className="shrink-0 px-2.5 py-1 rounded border border-slate-200 text-[11px] font-medium text-slate-700 bg-white hover:bg-slate-50 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
                  >
                    {txExportLoading ? "내보내는 중…" : "CSV 내보내기"}
                  </button>
                </div>
              </div>
              {txLoading && (
                <p className="text-xs text-slate-400 text-center py-4">목록 불러오는 중…</p>
              )}
              {!txLoading && !txError && txData && (
                <div className="flex-1 min-h-0 flex flex-col">
                  {txSubView === "aggregate" ? (
                    <MatrixCellTransactionAggregate
                      items={txData.items}
                      total={txData.total}
                      truncated={txData.total > txData.items.length}
                      showLandCategory={matrixMode === "group"}
                      onDrillDown={handleAggregateDrillDown}
                    />
                  ) : (
                    <MatrixCellTransactionTable
                      items={txData.items}
                      truncated={txData.total > txData.items.length}
                      showLandCategory={matrixMode === "group"}
                      showZoneType={zoneGroupRows}
                      showTraitEnrich={traitEnrichOn && Boolean(txData.trait_enrich_applied)}
                      externalSelectFilters={txExternalFilters}
                      externalFilterToken={txExternalFilterToken}
                    />
                  )}
                </div>
              )}
            </div>
          )}

          {canDetail && landRegressionOn && panel === "regression" && filterRequest && (
            <div className="space-y-4">
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-3">
                <p className="text-xs font-semibold text-slate-600">투입 변수 선택</p>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
                  {(
                    [
                      ["area_sqm", "면적(㎡)"],
                      ["road_condition", "도로조건"],
                      ["deal_type", "거래유형"],
                      ["partial_ownership", "지분여부"],
                      ["year_trend", "연도추세"],
                      ["beopjungri_fe", "법정동 FE"],
                      ["assessed_land_price", "개별공시지가"],
                    ] as [keyof LandRegressionVariables, string][]
                  ).filter(([key]) => ledgerOn || key !== "assessed_land_price").map(([key, label]) => (
                    <label key={key} className="flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={Boolean(regVars[key])}
                        onChange={(e) =>
                          setRegVars((v) => ({ ...v, [key]: e.target.checked }))
                        }
                        className="accent-blue-600"
                      />
                      <span>{label}</span>
                      {key === "assessed_land_price" && <PrivateFeatureBadge feature="land_ledger_link" />}
                    </label>
                  ))}
                  {categoryFlags.map((flag) => (
                    <label key={flag} className="flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={categoryChoice[flag]}
                        onChange={(e) =>
                          setCategoryChoice((v) => ({ ...v, [flag]: e.target.checked }))
                        }
                        className="accent-blue-600"
                      />
                      <span>{CATEGORY_FLAG_LABEL[flag]}</span>
                    </label>
                  ))}
                </div>
                {regVars.assessed_land_price && (
                  <p className="text-[11px] text-slate-500">
                    개별공시지가는 log(원/㎡)로 사용합니다. 지분거래는 대장 보강이 불가능해 이 모형에서 제외합니다. 나머지 거래도 공시지가가 연결된 경우에만 사용합니다.
                  </p>
                )}
                {regVars.area_sqm && (
                  <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                    <input
                      type="checkbox"
                      checked={regVars.log_area}
                      onChange={(e) =>
                        setRegVars((v) => ({ ...v, log_area: e.target.checked }))
                      }
                      className="accent-blue-600"
                    />
                    <span className="text-slate-500">면적 로그 변환 (log area)</span>
                  </label>
                )}
                {regVars.area_sqm && regVars.log_area && regModelType === "log" && (
                  <p className="text-[11px] text-slate-500">
                    이 조합의 면적 계수는 면적이 1% 늘 때 단가의 % 변화입니다.
                  </p>
                )}
                <ZoneCaution />
                <div className="flex flex-wrap gap-4 text-xs">
                  <span className="text-slate-500 font-medium">종속변수:</span>
                  {(["log", "linear"] as const).map((mt) => (
                    <label key={mt} className="flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="radio"
                        name="regModelType"
                        value={mt}
                        checked={regModelType === mt}
                        onChange={() => setRegModelType(mt)}
                        className="accent-blue-600"
                      />
                      <span>{mt === "log" ? "log(단가)" : "단가(선형)"}</span>
                    </label>
                  ))}
                  <label className="flex items-center gap-1.5 ml-4">
                    <input
                      type="checkbox"
                      checked={filterRequest.exclude_outlier || regExcludeOutlier}
                      disabled={filterRequest.exclude_outlier}
                      onChange={(e) => setRegExcludeOutlier(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span className="text-slate-500">
                      {filterRequest.exclude_outlier
                        ? `거래목록 IQR ${filterRequest.outlier_iqr_multiplier} 적용`
                        : `회귀 표본 단가 IQR ${filterRequest.outlier_iqr_multiplier} 적용`}
                    </span>
                  </label>
                  <label className="flex items-center gap-1.5 cursor-pointer">
                    <span className="text-slate-500">범주 결측</span>
                    <select
                      className="border border-slate-200 rounded px-1 py-0.5"
                      value={categoricalMissing}
                      onChange={(e) =>
                        setCategoricalMissing(e.target.value as "keep_unknown" | "drop")
                      }
                    >
                      <option value="keep_unknown">미상 범주 유지</option>
                      <option value="drop">결측 거래 제외</option>
                    </select>
                  </label>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={regLoading}
                    onClick={async () => {
                      if (!filterRequest) return;
                      setRegLoading(true);
                      setRegError(null);
                      setRegResult(null);
                      setRegBody(null);
                      try {
                        const body = currentRegRequest!;
                        const res = await fetchLandRegression(body);
                        setRegBody(body);
                        setRegResult(res);
                      } catch (e) {
                        setRegError(parseApiError(e).message);
                      } finally {
                        setRegLoading(false);
                      }
                    }}
                    className="px-4 py-1.5 rounded bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 disabled:opacity-50"
                  >
                    {regLoading ? "계산 중…" : "회귀 실행"}
                  </button>
                  <button
                    type="button"
                    disabled={regLoading}
                    onClick={async () => {
                      if (!filterRequest) return;
                      setRegLoading(true);
                      setRegError(null);
                      try {
                        const body = currentRegRequest!;
                        setRegSuggestion(await fetchLandRegressionSuggestion(body));
                        setRegSuggestionBody(body);
                      } catch (e) {
                        setRegError(parseApiError(e).message);
                      } finally {
                        setRegLoading(false);
                      }
                    }}
                    className="px-4 py-1.5 rounded border border-indigo-500 text-indigo-700 text-xs font-semibold hover:bg-indigo-50 disabled:opacity-50"
                  >
                    {regLoading ? "계산 중…" : "모형 추천"}
                  </button>
                </div>
              </div>

              {regError && (
                <p className="text-xs text-red-500 bg-red-50 rounded p-2">{regError}</p>
              )}

              {regControlsStale && (
                <p className="text-[10px] text-amber-700">
                  분석 조건이 바뀌었습니다. 아래 결과는 이전 조건으로 계산했습니다.
                </p>
              )}

              {regResult && <LandRegressionResults data={regResult} />}

              {regSuggestion && suggestionIsCurrent && (
                <div className="rounded-lg border border-indigo-200 bg-indigo-50/40 p-3 space-y-2 text-xs">
                  <div className="font-semibold text-indigo-900">
                    토지 모형 추천 · 후보 간 공통 표본 n={regSuggestion.selection_n} · AIC 낮은 순
                  </div>
                  {regSuggestion.warnings.map((w) => (
                    <p key={w} className="text-amber-700">⚠ {w}</p>
                  ))}
                  {regResult && (regSuggestion.selection_n !== regResult.n || regSuggestion.excluded_blocks?.includes("assessed_land_price")) && (
                    <p className="text-amber-700">현재 적합 모형과 분석 조건 또는 표본이 다릅니다. 지표를 직접 비교하지 마세요.</p>
                  )}
                  <div className="space-y-1">
                    {regSuggestion.candidates_by_aic.map((candidate) => (
                      <div key={`aic-${candidate.rank}`} className="rounded border border-indigo-100 bg-white px-2 py-1">
                        #{candidate.rank} · {candidate.blocks.join(" + ")} · {candidate.model_type}
                        {" · "}AIC {candidate.aic?.toFixed(1) ?? "—"}
                        {" · "}학습 MAPE {candidate.mape != null ? `${candidate.mape}%` : "—"}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {regResult && (
                <LandRegressionScatterSection
                  data={regResult}
                  regionLabel={scopeNote?.trim() || `${zoneType} × ${landCategory}`}
                  zoneType={zoneType}
                  landCategory={landCategory}
                />
              )}

              {regResult && regBody && (
                <LandPredictPanel
                  regResult={regResult}
                  regBody={regBody}
                  vars={regBody.variables}
                  disabled={regControlsStale || regLoading}
                  regionLabel={scopeNote?.trim() || `${zoneType} × ${landCategory}`}
                />
              )}
            </div>
          )}

    </DraggableModalShell>
    <LandTraitConsentModal
      open={ledgerOn && traitConsentOpen}
      onCancel={() => setTraitConsentOpen(false)}
      onConfirm={() => {
        setTraitEnrich(true);
        setTraitConsentOpen(false);
      }}
    />
    </>
  );
}
