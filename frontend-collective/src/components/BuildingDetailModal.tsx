import TargetPicker from "../../../shared/regression-ui/TargetPicker";
import { PublishAiContext } from "@ch2/ai-assistant/ActiveAiView";
import { buildOpenBuildingDetailContext } from "../api/aiContext";
import { buildingDisplayName } from "../utils/buildingName";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useProductAccess } from "@ch2/macro-shell/productAccess";
import { setApiScreen } from "@ch2/macro-shell/apiScreen";
import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import {
  COLLECTIVE_EXPERIMENT_MODE,
  downloadBuildingTransactionsCsv,
  downloadCohortTransactionsCsv,
  fetchAllBuildingTransactions,
  fetchAllCohortTransactions,
  fetchBuildingAreaRolling,
  fetchBuildingHistogram,
  fetchBuildingRollingStats,
  fetchBuildingYearlyStats,
  fetchDanjiAttributes,
  fetchPresaleCatalog,
  presaleCatalogAddress,
  fetchCohortHistogram,
  type BuildingStatsRow,
} from "../api/client";
import type { AssetSelectorType, AssetType, DanjiAttributesResponse } from "../types";
import { assetTypeLabel } from "../types";
import { CH2_AI_ACTION_EVENT, type AiScreenAction } from "@ch2/ai-assistant/aiActions";
import BuildingRegressionPanel from "./BuildingRegressionPanel";
import CohortTrendPanel from "./CohortTrendPanel";
import CollectiveTransactionTable from "./CollectiveTransactionTable";
import TransactionAggregatePanel, { TxListSubViewToggle, type TxSubView } from "./TransactionAggregatePanel";
import DraggableModalShell from "./DraggableModalShell";
import FloorIndexPanel from "./FloorIndexPanel";
import HistogramChart from "./HistogramChart";
import type { CohortTrendMetric } from "./MultiBuildingTrendChart";
import AreaRollingView, { RollingScopeToggle, type RollingScope } from "./AreaRollingView";
import RollingTrendChart from "./RollingTrendChart";
import YearlyTrendChart, { yearlyPointPrice } from "./YearlyTrendChart";
import LongTermMetricToggle, { longTermPriceLabel, type LongTermPriceMetric } from "./LongTermMetricToggle";
import type { StatsWindowYears } from "./StatsWindowToggle";
import { buildAnalysisPeriodParams, formatPeriodLabel, type AnalysisPeriodParams } from "../utils/analysisPeriod";
import {
  collectiveTxAggregateDimensions,
  collectiveTxArea,
  collectiveTxCrossPresets,
  collectiveTxDimensionValue,
  collectiveTxDrillDownKey,
  collectiveTxUnitPrice,
  type CollectiveTxAggregateDim,
} from "../utils/collectiveTxAggregate";
import type { CollectiveTxSortKey } from "../utils/collectiveTxDisplay";
import type { TxDrillDownFilters } from "../utils/txAggregate";
import { rollingToTrendSeries, yearlyResponseToTrendSeries } from "../utils/cohortTrendSeries";
import AnalysisHelpPanel from "./AnalysisHelpPanel";
import SaleRentJoinPanel from "./SaleRentJoinPanel";
import { collectiveModalPanelHelp } from "../utils/residentialAnalysisHelp";
import { regressionTabTitle, regressionTabWarns } from "../utils/analysisGates";
import { StatsGlossaryHelp } from "@ch2/stats-glossary";
import { rowFromTypeSibling } from "../utils/typeSibling";
import type { TypeSibling } from "../types";

type PanelMode =
  | "trend"
  | "long_term"
  | "histogram"
  | "transactions"
  | "floor_index"
  | "regression"
  | "danji"
  | "rent";

const MAX_COHORT_BUILDINGS = 10;

function defaultBuildingDetailSize(): { width: number; height: number } {
  if (typeof window === "undefined") return { width: 896, height: 640 };
  return {
    width: Math.min(896, window.innerWidth - 32),
    height: Math.min(Math.round(window.innerHeight * 0.85), Math.max(520, window.innerHeight - 48)),
  };
}

const TABS: { id: PanelMode; label: string | ((assetType: AssetType) => string) }[] = [
  { id: "trend", label: "롤링 구간" },
  { id: "histogram", label: "단가 분포" },
  { id: "transactions", label: "거래 목록" },
  { id: "floor_index", label: (t) => (t === "presale" ? "층·권리·면적 효용지수" : "층·동·면적 효용지수") },
  { id: "danji", label: "단지 정보" },
  { id: "regression", label: "회귀 분석" },
  { id: "long_term", label: "장기 추세" },
  { id: "rent", label: "전월세" },
];

function fmtPrice(v: number | null | undefined) {
  if (v == null) return "—";
  return v.toLocaleString(undefined, { maximumFractionDigits: 1 });
}

function TypeSiblingStrip({
  row,
  siblings,
  onOpen,
}: {
  row: BuildingStatsRow;
  siblings: TypeSibling[];
  onOpen?: (next: BuildingStatsRow) => void;
}) {
  const cards: { assetType: string; name: string; count: number; median: number | null | undefined; current: boolean; open?: () => void }[] = [
    {
      assetType: row.asset_type,
      name: buildingDisplayName(row),
      count: row.count,
      median: row.median,
      current: true,
    },
    ...siblings.map((s) => ({
      assetType: s.asset_type,
      name: s.display_name,
      count: s.count,
      median: s.median,
      current: false,
      open: onOpen ? () => onOpen(rowFromTypeSibling(row, s)) : undefined,
    })),
  ];
  return (
    <div className="rounded border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50/70 dark:bg-indigo-950/30 px-2 py-1.5 text-[10px]">
      <div className="flex flex-wrap items-center gap-1 mb-1">
        <span className="font-semibold text-indigo-900 dark:text-indigo-200">같은 지번 유형별 거래</span>
        <StatsGlossaryHelp termId="type_stats_vs_complex_scale" size="xs" />
        <span className="text-slate-500">중앙값은 합치지 않습니다</span>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
        {cards.map((c) => (
          <button
            key={c.current ? `cur-${row.building_key}` : `sib-${c.assetType}-${c.name}-${c.count}`}
            type="button"
            disabled={c.current || !c.open}
            onClick={c.open}
            className={clsx(
              "text-left rounded border px-2 py-1.5",
              c.current
                ? "border-indigo-300 bg-white dark:bg-slate-800 dark:border-indigo-400/50"
                : "border-slate-200 bg-white/80 dark:bg-slate-800/80 hover:bg-white dark:hover:bg-slate-700",
            )}
          >
            <p className="font-semibold text-slate-800 dark:text-slate-100">
              {assetTypeLabel(c.assetType)}
              {c.current ? " · 현재" : " · 전환"}
            </p>
            <p className="text-slate-600 dark:text-slate-300">
              n={c.count.toLocaleString("ko-KR")} · 중앙 {fmtPrice(c.median)} 만원/㎡
            </p>
          </button>
        ))}
      </div>
    </div>
  );
}

const DANJI_SECTION_TITLE = "text-[10px] font-semibold text-slate-600 dark:text-slate-300 px-3 pt-3 pb-1";
const DANJI_TH = "border px-2 py-1.5 text-left font-medium w-[38%]";
const DANJI_TD = "border px-2 py-1 text-slate-800 dark:text-slate-100";

function danjiText(v: string | null | undefined) {
  return v == null || v === "" ? "—" : v;
}

function danjiNumber(v: number | null | undefined, maximumFractionDigits = 0) {
  if (v == null) return "—";
  return v.toLocaleString("ko-KR", { maximumFractionDigits });
}

function DanjiBadge({ label, tone }: { label: string; tone: "slate" | "amber" }) {
  return (
    <span
      className={clsx(
        "ml-1 px-1.5 py-0.5 rounded text-[9px] font-semibold border",
        tone === "amber"
          ? "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/50 dark:bg-amber-500/10 dark:text-amber-300"
          : "border-slate-300 bg-slate-50 text-slate-600 dark:border-slate-500 dark:bg-slate-700/50 dark:text-slate-200",
      )}
    >
      {label}
    </span>
  );
}

function DanjiNotes({ notes }: { notes: string[] }) {
  if (notes.length === 0) return null;
  return (
    <ul className="space-y-0.5 text-[10px] text-slate-500 dark:text-slate-400">
      {notes.map((n) => (
        <li key={n}>· {n}</li>
      ))}
    </ul>
  );
}

function DanjiLandPriceRow({
  landPrice,
}: {
  landPrice: DanjiAttributesResponse["land_price"];
}) {
  const year = landPrice?.assessed_land_price_year;
  return (
    <tr>
      <th className={DANJI_TH}>개별공시지가{year != null ? `(${year})` : ""}</th>
      <td
        className={clsx(DANJI_TD, "tabular-nums")}
        title="단지 전체 필지 평균이 아니라 기본통계 대표 필지 1개의 최신 원값입니다."
      >
        {landPrice?.assessed_land_price == null
          ? "—"
          : `${danjiNumber(landPrice.assessed_land_price)} 원/㎡`}
      </td>
    </tr>
  );
}

export const ATTRIBUTE_SOURCE_NOTICE =
  "단지 속성은 K-apt 및 인터넷 검색 자료 등을 기반으로 일부 자동 보강되었습니다. 실제 현황과 다르거나 동일 시공사의 명칭이 다르게 표시될 수 있으므로 중요한 판단 시 별도 확인하시기 바랍니다.";

function AttributeSourceHelp() {
  return (
    <AnalysisHelpPanel
      className="ml-1 h-4 w-4 text-[10px]"
      title="속성 출처"
      hideMetadata
      explain={{
        spec_id: "collective.attribute_source",
        spec_version: "1",
        title: "속성 출처",
        summary: ATTRIBUTE_SOURCE_NOTICE,
        interpretation: [],
        limitations: [],
        interpretation_hints: [],
        presets: [],
      }}
    />
  );
}

function DanjiAttributesPanel({
  data,
  assetType,
  complexScale = false,
}: {
  data: DanjiAttributesResponse;
  assetType?: AssetType | string | null;
  complexScale?: boolean;
}) {
  const { match, builder, brand, scale, structure, classification } = data;
  const risky = !match.usable_for_regression;

  const banner = (
    <div
      className={clsx(
        "rounded border px-2 py-1.5 text-[10px] space-y-0.5",
        risky
          ? "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/50 dark:bg-amber-500/10 dark:text-amber-300"
          : "border-slate-200 bg-slate-50/80 text-slate-600 dark:border-slate-600 dark:bg-slate-800/40 dark:text-slate-300",
      )}
    >
      <p>
        <span className="font-semibold">{data.source_label}</span>
        <AttributeSourceHelp />
        <span> · 매칭 {match.tier_label}</span>
        <span>
          {" "}
          (tier {match.tier}/{match.rule})
        </span>
        <span> · 신뢰도 {match.reliability}</span>
        {data.dictionary_version && <span> · 사전 {data.dictionary_version}</span>}
      </p>
      {data.matched && match.tier === "T" && (
        <p>
          표제부 {danjiNumber(scale?.dong_count)}동 합산 · 사용승인{" "}
          {danjiNumber(match.approved_year)}년 · 실거래 건축 {danjiNumber(match.building_year)}년
          {match.year_diff != null ? ` (차이 ${match.year_diff}년)` : ""}
          {builder?.raw ? "" : " · 시공사 없음"}
        </p>
      )}
      {data.matched && match.tier !== "T" && (
        <p>
          K-apt 단지 {danjiText(match.danji_name)}
          {match.danji_code ? ` (${match.danji_code})` : ""}
          {(match.candidates?.length ?? 0) > 1 ? ` 외 ${match.candidates!.length - 1}곳` : ""}
          {" "}
          · 사용승인 {danjiNumber(match.approved_year)}년 · 실거래 건축 {danjiNumber(match.building_year)}년
          {match.year_diff != null ? ` (차이 ${match.year_diff}년)` : ""}
        </p>
      )}
      {match.note && <p>{match.note}</p>}
    </div>
  );

  if (!data.matched) {
    return (
      <div className="space-y-3">
        {banner}
        <div className="modal-table-wrap">
          <p className={DANJI_SECTION_TITLE}>규모·구조</p>
          <table className="w-full text-xs border-collapse modal-inner-table">
            <tbody>
              <DanjiLandPriceRow landPrice={data.land_price} />
            </tbody>
          </table>
        </div>
        <div className="modal-card px-3 py-3 space-y-1.5">
          <p className="text-[11px] font-semibold text-slate-700 dark:text-slate-200">
            연결된 K-apt 단지 정보가 없습니다
          </p>
          <p className="text-[11px] text-slate-600 dark:text-slate-300">
            {match.note ?? match.tier_label}
          </p>
          {brand?.name && (
            <p className="text-[11px] text-slate-700 dark:text-slate-200">
              브랜드 <span className="font-semibold">{brand.name}</span>
              {brand.confidence && (
                <DanjiBadge
                  label={`신뢰도 ${brand.confidence}`}
                  tone={brand.confidence === "low" ? "amber" : "slate"}
                />
              )}
              {brand.detected_from ? ` · 출처 ${brand.detected_from}` : ""}
            </p>
          )}
          <DanjiNotes notes={data.notes} />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {banner}

      {(match.candidates?.length ?? 0) > 1 && (
        <div className="modal-table-wrap">
          <p className={DANJI_SECTION_TITLE}>
            K-apt 후보 {match.candidates!.length}곳 — 세대수는 합산, 시공사는 첫 단지 + 외
          </p>
          <table className="w-full text-xs border-collapse modal-inner-table">
            <thead>
              <tr>
                <th className={DANJI_TH}>단지명</th>
                <th className={DANJI_TH}>세대수</th>
                <th className={DANJI_TH}>시공사</th>
              </tr>
            </thead>
            <tbody>
              {match.candidates!.map((c) => (
                <tr key={c.danji_code ?? c.danji_name ?? ""}>
                  <td className={DANJI_TD}>
                    {danjiText(c.danji_name)}
                    {c.danji_code ? ` (${c.danji_code})` : ""}
                  </td>
                  <td className={clsx(DANJI_TD, "tabular-nums")}>{danjiNumber(c.households)}</td>
                  <td className={DANJI_TD}>{danjiText(c.builder_raw)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="modal-table-wrap">
        <p className={DANJI_SECTION_TITLE}>
          시공사·브랜드
          {builder?.is_joint && <DanjiBadge label="공동시공" tone="amber" />}
          {(builder?.is_public || brand?.is_public) && <DanjiBadge label="공공 공급주체" tone="amber" />}
        </p>
        <table className="w-full text-xs border-collapse modal-inner-table">
          <tbody>
            <tr>
              <th className={DANJI_TH}>시공사</th>
              <td className={DANJI_TD}>{danjiText(builder?.raw)}</td>
            </tr>
            <tr>
              <th className={DANJI_TH}>시공사 표기 정규화</th>
              <td className={DANJI_TD}>{danjiText(builder?.norm)}</td>
            </tr>
            <tr>
              <th className={DANJI_TH}>시공사 기업집단 (분석 단위)</th>
              <td className={DANJI_TD}>{danjiText(builder?.group)}</td>
            </tr>
            <tr>
              <th className={DANJI_TH}>{match.tier === "T" ? "시행사 원문" : "시행사 원문 (K-apt)"}</th>
              <td className={DANJI_TD}>{danjiText(builder?.developer_raw)}</td>
            </tr>
            <tr>
              <th className={DANJI_TH}>브랜드</th>
              <td className={DANJI_TD}>
                {danjiText(brand?.name)}
                {brand?.confidence && <DanjiBadge label={`신뢰도 ${brand.confidence}`} tone={brand.confidence === "low" ? "amber" : "slate"} />}
              </td>
            </tr>
            <tr>
              <th className={DANJI_TH}>브랜드 검출 출처</th>
              <td className={DANJI_TD}>{danjiText(brand?.detected_from)}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div className="modal-table-wrap">
        <p className={DANJI_SECTION_TITLE}>규모·구조</p>
        <table className="w-full text-xs border-collapse modal-inner-table">
          <tbody>
            <tr>
              <th className={DANJI_TH}>
                세대수
                {(match.candidates?.length ?? 0) > 1 ? " (합산)" : ""}
                {complexScale || match.rule === "kapt_same_pnu"
                  ? " (단지 전체)"
                  : assetType === "officetel" && match.tier === "T"
                    ? " (표제부 호수)"
                    : ""}
                {(complexScale || match.rule === "kapt_same_pnu") && (
                  <StatsGlossaryHelp termId="type_stats_vs_complex_scale" size="xs" />
                )}
              </th>
              <td className={clsx(DANJI_TD, "tabular-nums")}>
                {complexScale || match.rule === "kapt_same_pnu" ? (
                  <>
                    단지 전체 {danjiNumber(scale?.households)}세대
                    <span className="ml-1 text-[10px] text-slate-500">(이 유형 재고가 아님)</span>
                  </>
                ) : (
                  danjiNumber(scale?.households)
                )}
              </td>
            </tr>
            <tr>
              <th className={DANJI_TH}>분양 세대수</th>
              <td className={clsx(DANJI_TD, "tabular-nums")}>{danjiNumber(scale?.households_sale)}</td>
            </tr>
            <tr>
              <th className={DANJI_TH}>임대 세대수</th>
              <td className={clsx(DANJI_TD, "tabular-nums")}>{danjiNumber(scale?.households_rent)}</td>
            </tr>
            <tr>
              <th className={DANJI_TH}>동수</th>
              <td className={clsx(DANJI_TD, "tabular-nums")}>
                {danjiNumber(scale?.dong_count)}
              </td>
            </tr>
            <tr>
              <th className={DANJI_TH}>최고층수</th>
              <td className={clsx(DANJI_TD, "tabular-nums")}>
                {danjiNumber(scale?.max_floor)}
              </td>
            </tr>
            <tr>
              <th className={DANJI_TH}>총 주차대수</th>
              <td className={clsx(DANJI_TD, "tabular-nums")}>
                {danjiNumber(scale?.parking_total)}
              </td>
            </tr>
            <tr>
              <th className={DANJI_TH}>세대당 주차</th>
              <td className={clsx(DANJI_TD, "tabular-nums")}>
                {danjiNumber(scale?.parking_per_household, 3)}
              </td>
            </tr>
            <tr>
              <th className={DANJI_TH}>구조</th>
              <td className={DANJI_TD}>
                {danjiText(structure?.raw)}
                {structure?.group && <DanjiBadge label={structure.group} tone="slate" />}
              </td>
            </tr>
            <tr>
              <th className={DANJI_TH}>단지분류</th>
              <td className={DANJI_TD}>{danjiText(classification?.danji_class)}</td>
            </tr>
            <tr>
              <th className={DANJI_TH}>공급형태</th>
              <td className={DANJI_TD}>{danjiText(classification?.supply_type)}</td>
            </tr>
            <DanjiLandPriceRow landPrice={data.land_price} />
          </tbody>
        </table>
      </div>

      <DanjiNotes notes={data.notes} />
    </div>
  );
}

async function txExportErrorMessage(err: unknown): Promise<string> {
  const ax = err as { response?: { data?: Blob | { detail?: string } } };
  const data = ax.response?.data;
  if (data instanceof Blob) {
    try {
      const parsed = JSON.parse(await data.text()) as { detail?: string };
      if (parsed.detail) return String(parsed.detail);
    } catch {
      /* ignore */
    }
  } else if (data && typeof data === "object" && "detail" in data && data.detail) {
    return String(data.detail);
  }
  return "CSV 내보내기에 실패했습니다.";
}

export default function BuildingDetailModal({
  row,
  assetType,
  windowYears = 5,
  yearFrom,
  yearTo,
  periodStart,
  periodEnd,
  statsAsOfLabel,
  peerBuildings = [],
  onClose,
  onOpenSibling,
  initialPanel,
}: {
  row: BuildingStatsRow;
  assetType: AssetSelectorType;
  windowYears?: StatsWindowYears;
  yearFrom?: number;
  yearTo?: number;
  periodStart?: string | null;
  periodEnd?: string | null;
  statsAsOfLabel?: string | null;
  peerBuildings?: BuildingStatsRow[];
  onClose: () => void;
  onOpenSibling?: (row: BuildingStatsRow) => void;
  initialPanel?: PanelMode;
}) {
  const effectiveAssetType = (row.asset_type || (
    assetType === "all" || String(assetType).includes(",") ? row.asset_type : assetType
  )) as AssetType;
  const typeSiblings = row.type_siblings ?? [];
  const analysisPeriod: AnalysisPeriodParams = useMemo(
    () => buildAnalysisPeriodParams(yearFrom, yearTo, periodStart, periodEnd),
    [yearFrom, yearTo, periodStart, periodEnd],
  );
  const periodLabel = formatPeriodLabel(periodStart, periodEnd);
  const usesMartPeriod = Boolean(analysisPeriod.contract_date_from && analysisPeriod.contract_date_to);
  const { entitled, narrow, requestPaid } = useProductAccess();
  const [panel, setPanel] = useState<PanelMode>(initialPanel ?? "trend");
  useEffect(() => {
    if (narrow && !initialPanel) setPanel("trend");
  }, [narrow, initialPanel]);
  useEffect(() => {
    setApiScreen(`residential-detail/${panel}`);
    return () => setApiScreen(null);
  }, [panel]);
  const [cohortExtra, setCohortExtra] = useState<string[]>([]);
  const [cohortRunKeys, setCohortRunKeys] = useState<string[]>([]);
  const [cohortRunByPanel, setCohortRunByPanel] = useState<Partial<Record<PanelMode, number>>>({});
  const [histScope, setHistScope] = useState<"all" | "single">("all");
  const [histYear, setHistYear] = useState<number | null>(null);
  const [txExportLoading, setTxExportLoading] = useState(false);
  const [txExportError, setTxExportError] = useState<string | null>(null);
  const [txSubView, setTxSubView] = useState<TxSubView>("list");
  const [txExternalFilters, setTxExternalFilters] = useState<
    Partial<Record<CollectiveTxSortKey, Set<string>>>
  >({});
  const [txExternalFilterToken, setTxExternalFilterToken] = useState(0);
  const [cohortChartMetric, setCohortChartMetric] = useState<CohortTrendMetric>("mean");
  const [longTermMetric, setLongTermMetric] = useState<LongTermPriceMetric>("mean");
  const [showQuartiles, setShowQuartiles] = useState(false);
  const [rollMetric, setRollMetric] = useState<LongTermPriceMetric>("mean");
  const [rollQuartiles, setRollQuartiles] = useState(false);
  const [rollScope, setRollScope] = useState<RollingScope>("all");
  const [defaultSize] = useState(defaultBuildingDetailSize);
  const [presaleOverlay, setPresaleOverlay] = useState<{ key: string; name: string }[]>([]);
  const [showPresalePicker, setShowPresalePicker] = useState(false);
  const experiment = COLLECTIVE_EXPERIMENT_MODE;
  /** 준공 거주유형(아파트·연립·오피스텔) — 분양권 본인 모달에는 불필요 */
  const canAttachPresaleAnnual = effectiveAssetType !== "presale";

  const cohortKeys = useMemo(
    () => [row.building_key, ...cohortExtra.filter((k) => k !== row.building_key)].slice(0, MAX_COHORT_BUILDINGS),
    [row.building_key, cohortExtra],
  );
  const cohortStale =
    Object.keys(cohortRunByPanel).length > 0 &&
    (cohortRunKeys.length !== cohortKeys.length || cohortRunKeys.some((k, i) => k !== cohortKeys[i]));
  const canRunCohort = cohortKeys.length > 1;
  const cohortRunForPanel = (p: PanelMode) => (cohortStale ? 0 : cohortRunByPanel[p] ?? 0);

  const cohortBody = useMemo(
    () => ({
      building_keys: cohortRunKeys,
      asset_type: assetType === "all" || assetType.includes(",") ? undefined : effectiveAssetType,
      experiment,
      ...analysisPeriod,
    }),
    [cohortRunKeys, assetType, effectiveAssetType, experiment, analysisPeriod],
  );
  const peerOptions = useMemo(
    () => peerBuildings.filter((b) => b.building_key !== row.building_key && !cohortExtra.includes(b.building_key)),
    [peerBuildings, row.building_key, cohortExtra],
  );

  const rollingQ = useQuery({
    queryKey: ["b-rolling", row.building_key, windowYears],
    queryFn: () => fetchBuildingRollingStats(row.building_key, windowYears),
    enabled: cohortRunForPanel("trend") === 0 && panel === "trend",
  });
  const areaRollingQ = useQuery({
    queryKey: ["b-rolling-area", row.building_key, windowYears],
    queryFn: () => fetchBuildingAreaRolling(row.building_key, windowYears),
    enabled: cohortRunForPanel("trend") === 0 && panel === "trend" && rollScope === "area",
  });

  const longTermYearQ = useQuery({
    queryKey: ["b-year-long", row.building_key],
    queryFn: () => fetchBuildingYearlyStats(row.building_key),
    enabled: cohortRunForPanel("long_term") === 0 && panel === "long_term",
  });

  const windowYearQ = useQuery({
    queryKey: ["b-year-window", row.building_key, analysisPeriod],
    queryFn: () =>
      fetchBuildingYearlyStats(row.building_key, {
        contract_date_from: analysisPeriod.contract_date_from,
        contract_date_to: analysisPeriod.contract_date_to,
      }),
    enabled: cohortRunForPanel("histogram") === 0 && panel === "histogram",
  });

  const histYears = useMemo(
    () => [...(windowYearQ.data?.points ?? [])].sort((a, b) => a.year - b.year),
    [windowYearQ.data?.points],
  );

  const longTermYears = useMemo(
    () => [...(longTermYearQ.data?.points ?? [])].sort((a, b) => a.year - b.year),
    [longTermYearQ.data?.points],
  );

  useEffect(() => {
    if (histYears.length && histYear == null) {
      setHistYear(histYears[histYears.length - 1].year);
    }
  }, [histYears, histYear]);

  const histQ = useQuery({
    queryKey: ["b-hist", row.building_key, histScope, histScope === "single" ? histYear : null, analysisPeriod],
    queryFn: () =>
      fetchBuildingHistogram(row.building_key, {
        contract_year: histScope === "single" && histYear != null ? histYear : undefined,
        ...analysisPeriod,
      }),
    enabled: cohortRunForPanel("histogram") === 0,
  });

  const txQ = useQuery({
    queryKey: ["b-tx-all", row.building_key, analysisPeriod],
    queryFn: () => fetchAllBuildingTransactions(row.building_key, analysisPeriod),
    enabled: cohortRunForPanel("transactions") === 0 && panel === "transactions",
  });

  const cohortTxQ = useQuery({
    queryKey: ["cohort-tx-all", cohortRunKeys, cohortRunForPanel("transactions"), analysisPeriod],
    queryFn: () => fetchAllCohortTransactions(cohortBody),
    enabled:
      cohortRunForPanel("transactions") > 0 && cohortRunKeys.length > 1 && panel === "transactions",
  });

  const cohortRollingQ = useQuery({
    queryKey: ["cohort-rolling", cohortRunKeys, windowYears, cohortRunForPanel("trend")],
    queryFn: async () => Promise.all(cohortRunKeys.map((k) => fetchBuildingRollingStats(k, windowYears))),
    enabled: cohortRunForPanel("trend") > 0 && cohortRunKeys.length > 1 && panel === "trend",
  });

  const cohortLongTermQ = useQuery({
    queryKey: ["cohort-year-long", cohortRunKeys, cohortRunForPanel("long_term")],
    queryFn: async () => Promise.all(cohortRunKeys.map((k) => fetchBuildingYearlyStats(k))),
    enabled: cohortRunForPanel("long_term") > 0 && cohortRunKeys.length > 1 && panel === "long_term",
  });

  const danjiQ = useQuery({
    queryKey: ["b-danji-attrs", row.building_key],
    queryFn: () => fetchDanjiAttributes(row.building_key),
    enabled: panel === "danji",
  });

  const presaleCatalogQ = useQuery({
    queryKey: ["presale-catalog", row.building_key],
    queryFn: () => fetchPresaleCatalog(row.building_key),
    enabled: showPresalePicker && canAttachPresaleAnnual && panel === "long_term",
  });
  const presaleSearchOptions = useMemo(() => {
    const added = new Set(presaleOverlay.map((p) => p.key));
    return (presaleCatalogQ.data?.items ?? [])
      .filter((c) => !added.has(c.building_key))
      .map((c) => ({
        key: c.building_key,
        label: c.display_name,
        address: presaleCatalogAddress(c),
        count: c.total_count,
      }));
  }, [presaleCatalogQ.data, presaleOverlay]);

  const presaleOverlayQ = useQuery({
    queryKey: ["presale-overlay-year", row.building_key, presaleOverlay.map((p) => p.key)],
    queryFn: async () =>
      Promise.all(
        presaleOverlay.map(async (p) => {
          const data = await fetchBuildingYearlyStats(p.key);
          return { ...data, display_name: `비교 분양권 · ${p.name || data.display_name}` };
        }),
      ),
    enabled:
      cohortRunForPanel("long_term") === 0 &&
      presaleOverlay.length > 0 &&
      panel === "long_term",
  });

  const typeSiblingOverlayQ = useQuery({
    queryKey: ["type-sib-year", row.building_key, typeSiblings.map((s) => s.building_key)],
    queryFn: async () =>
      Promise.all(
        typeSiblings.map(async (s) => {
          const data = await fetchBuildingYearlyStats(s.building_key);
          return {
            ...data,
            display_name: `${assetTypeLabel(s.asset_type)} · ${s.display_name || data.display_name}`,
          };
        }),
      ),
    enabled:
      cohortRunForPanel("long_term") === 0 &&
      typeSiblings.length > 0 &&
      panel === "long_term",
  });

  const overlayLongTermSeries = useMemo(() => {
    const extra = [...(typeSiblingOverlayQ.data ?? []), ...(presaleOverlayQ.data ?? [])];
    if (!longTermYearQ.data || extra.length === 0) return null;
    return [
      yearlyResponseToTrendSeries(longTermYearQ.data),
      ...extra.map(yearlyResponseToTrendSeries),
    ];
  }, [longTermYearQ.data, typeSiblingOverlayQ.data, presaleOverlayQ.data]);

  const cohortHistQ = useQuery({
    queryKey: [
      "cohort-hist",
      cohortRunKeys,
      cohortRunForPanel("histogram"),
      histScope,
      histScope === "single" ? histYear : null,
      analysisPeriod,
    ],
    queryFn: () =>
      fetchCohortHistogram(cohortBody, {
        contract_year: histScope === "single" && histYear != null ? histYear : undefined,
      }),
    enabled: cohortRunForPanel("histogram") > 0 && cohortRunKeys.length > 1,
  });

  useEffect(() => {
    setPanel(initialPanel ?? "trend");
    setTxExportError(null);
    setHistScope("all");
    setCohortExtra([]);
    setCohortRunKeys([]);
    setCohortRunByPanel({});
    setCohortChartMetric("mean");
    setRollMetric("mean");
    setRollQuartiles(false);
    setPresaleOverlay([]);
    setShowPresalePicker(false);
  }, [row.building_key, initialPanel]);

  const runCohortAnalysis = () => {
    if (!canRunCohort) return;
    setCohortRunKeys([...cohortKeys]);
    setCohortRunByPanel((prev) => ({ ...prev, [panel]: (prev[panel] ?? 0) + 1 }));
  };

  useEffect(() => {
    const on = (e: Event) => {
      const a = (e as CustomEvent<AiScreenAction>).detail;
      if (!a) return;
      const wantReg =
        a.ui === "collective_cohort" ||
        a.ui === "collective_integrated" ||
        a.kind === "run_engine";
      if (wantReg) setPanel("regression");
    };
    window.addEventListener(CH2_AI_ACTION_EVENT, on);
    return () => window.removeEventListener(CH2_AI_ACTION_EVENT, on);
  }, []);

  const addToCohort = (buildingKey: string) => {
    if (cohortKeys.length >= MAX_COHORT_BUILDINGS) return;
    setCohortExtra((prev) => (prev.includes(buildingKey) ? prev : [...prev, buildingKey]));
  };


  const analysis = row.analysis ?? {
    floor_index: row.count >= 50,
    regression: row.count >= 15,
    count_total: row.count,
    count_recent: 0,
    messages: [],
  };
  const countTotal = analysis.count_total ?? row.count;
  const countRecent = row.analysis?.count_recent;
  const gateTip =
    (analysis.messages ?? []).join(" ") ||
    "선택 연도 구간 거래건수가 부족하여 통계 분석을 제공하지 않습니다.";

  const trendCohortActive = cohortRunForPanel("trend") > 0;
  const longTermCohortActive = cohortRunForPanel("long_term") > 0;
  const histCohortActive = cohortRunForPanel("histogram") > 0;
  const txCohortActive = cohortRunForPanel("transactions") > 0;
  const detailAiContext = useMemo(
    () =>
      buildOpenBuildingDetailContext({
        panel,
        regionLabel: buildingDisplayName(row),
        assetType: effectiveAssetType,
        metric: panel === "long_term" ? longTermMetric : rollMetric,
        rolling: rollingQ.data,
        areaRolling: areaRollingQ.data,
        rollScope,
        cohortRolling: trendCohortActive ? cohortRollingQ.data : null,
        labels: { [row.building_key]: row.display_label },
        yearly: longTermCohortActive ? null : longTermYearQ.data,
        cohortYearly: longTermCohortActive ? cohortLongTermQ.data : null,
        histogram: histCohortActive ? cohortHistQ.data : histQ.data,
        transactionTotal: txCohortActive ? cohortTxQ.data?.total : txQ.data?.total,
        transactionLoaded: txCohortActive ? cohortTxQ.data?.items.length : txQ.data?.items.length,
      }),
    [
      panel,
      row,
      effectiveAssetType,
      longTermMetric,
      rollMetric,
      rollingQ.data,
      areaRollingQ.data,
      rollScope,
      trendCohortActive,
      cohortRollingQ.data,
      longTermCohortActive,
      longTermYearQ.data,
      cohortLongTermQ.data,
      histCohortActive,
      histQ.data,
      cohortHistQ.data,
      txCohortActive,
      txQ.data,
      cohortTxQ.data,
    ],
  );
  const activeTxQ = txCohortActive ? cohortTxQ : txQ;

  useEffect(() => {
    setTxSubView("list");
    setTxExternalFilters({});
    setTxExternalFilterToken(0);
    setRollScope("all");
  }, [row.building_key]);

  const handleTxDrillDown = useCallback((filters: TxDrillDownFilters<CollectiveTxSortKey>) => {
    setTxExternalFilters(
      Object.fromEntries(Object.entries(filters).map(([k, v]) => [k, new Set(v)])),
    );
    setTxExternalFilterToken((t) => t + 1);
    setTxSubView("list");
  }, []);

  const txDimValue = useCallback(
    (item: Parameters<typeof collectiveTxDimensionValue>[0], dim: CollectiveTxAggregateDim) =>
      collectiveTxDimensionValue(item, dim, effectiveAssetType),
    [effectiveAssetType],
  );

  const txAggDimensions = useMemo(
    () => collectiveTxAggregateDimensions(effectiveAssetType, txCohortActive),
    [effectiveAssetType, txCohortActive],
  );
  const txAggPresets = useMemo(
    () => collectiveTxCrossPresets(effectiveAssetType, txCohortActive),
    [effectiveAssetType, txCohortActive],
  );

  const handleTxExport = async () => {
    setTxExportLoading(true);
    setTxExportError(null);
    try {
      if (txCohortActive && cohortRunKeys.length > 1) {
        await downloadCohortTransactionsCsv(cohortBody);
      } else {
        await downloadBuildingTransactionsCsv(row.building_key, analysisPeriod);
      }
    } catch (err) {
      setTxExportError(await txExportErrorMessage(err));
    } finally {
      setTxExportLoading(false);
    }
  };

  const txExportButton = (
    <button
      type="button"
      disabled={txExportLoading}
      onClick={() => void handleTxExport()}
      className="shrink-0 px-2.5 py-1 rounded border border-slate-200 text-[11px] font-medium text-slate-700 bg-white hover:bg-slate-50 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
    >
      {txExportLoading ? "내보내는 중…" : "CSV 내보내기"}
    </button>
  );

  return (
    <DraggableModalShell
      open={true}
      onClose={onClose}
      initialFullscreen={narrow}
      titleId="building-detail-modal-title"
      title={buildingDisplayName(row)}
      subtitle={
        <>
          {assetTypeLabel(effectiveAssetType)} · n={(row.count ?? 0).toLocaleString("ko-KR")} · 평균 {fmtPrice(row.mean)}{" "}
          만원/㎡
          {usesMartPeriod && periodLabel && (
            <span className="ml-1.5 text-indigo-600 dark:text-indigo-400">
              · 분석 {periodLabel}
              {statsAsOfLabel ? ` (${statsAsOfLabel})` : ""}
            </span>
          )}
          {(yearFrom != null || yearTo != null) && (
            <span className="ml-1.5 text-indigo-600 dark:text-indigo-400">
              · 연도 {yearFrom ?? "…"}–{yearTo ?? "…"}
            </span>
          )}
          {experiment && <span className="ml-1.5 text-indigo-600 font-medium">· 실험 모드</span>}
        </>
      }
      headerExtra={
        <>
          {!narrow && (
          <div
            className="flex flex-wrap gap-0.5 rounded-md border modal-tab-bar p-0.5"
            role="tablist"
          >
            {TABS
              .filter(({ id }) => effectiveAssetType !== "presale" || (id !== "rent" && id !== "danji"))
              .map(({ id, label }) => {
              const tabLabel = typeof label === "function" ? label(effectiveAssetType) : label;
              const showWarn =
                id === "floor_index"
                  ? !analysis.floor_index && !experiment
                  : id === "regression"
                    ? regressionTabWarns(countTotal, countRecent)
                    : false;
              const tabTitle =
                id === "regression" ? regressionTabTitle(countTotal, countRecent) : showWarn ? gateTip : undefined;
              return (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={panel === id}
                  title={tabTitle}
                  className={clsx(
                    "px-3 py-1.5 text-sm font-medium rounded transition-colors whitespace-nowrap",
                    panel === id
                      ? "modal-tab-active"
                      : "modal-tab-idle",
                    showWarn && panel !== id && "text-amber-700",
                  )}
                  onClick={() => {
                    if (!entitled && id !== "trend") {
                      requestPaid();
                      return;
                    }
                    setPanel(id);
                  }}
                >
                  {tabLabel}
                  {showWarn && <span className="ml-0.5 text-xs">*</span>}
                </button>
              );
            })}
          </div>
          )}
          {(() => {
            const help = collectiveModalPanelHelp(panel);
            return help ? <AnalysisHelpPanel explain={help} className="ml-1" /> : null;
          })()}
          {!narrow && peerBuildings.length > 0 && panel !== "danji" && (
            <div className="mt-2 rounded border border-indigo-300 dark:border-indigo-400/70 bg-indigo-50 dark:bg-indigo-950/60 px-2.5 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-indigo-950 dark:text-indigo-100">
                  {cohortExtra.length > 0 ? `함께 분석할 단지 ${cohortExtra.length}곳` : "함께 분석할 단지"}
                </span>
                {cohortExtra.length === 0 && (
                  <span className="text-slate-700 dark:text-slate-200">단일 단지</span>
                )}
                {canRunCohort && panel !== "regression" && (
                  <button
                    type="button"
                    className="ml-auto px-2 py-0.5 rounded bg-indigo-700 text-white text-xs font-semibold hover:bg-indigo-800 disabled:opacity-50"
                    title="현재 탭 기준 실시간 통합 분석"
                    onClick={runCohortAnalysis}
                  >
                    통합분석
                  </button>
                )}
                {canRunCohort && panel === "regression" && (
                  <span className="ml-auto text-slate-700 dark:text-slate-200">변수를 고른 뒤 아래 「회귀 실행」</span>
                )}
              </div>
              {cohortExtra.length > 0 ? (
                <details className="mt-1">
                  <summary className="cursor-pointer text-indigo-950 dark:text-indigo-100">선택 내역 보기</summary>
                  <div className="mt-1 space-y-1">
                    <p>원래 단지: {buildingDisplayName(row)}. 목록의 n은 조회 거래수이며, 회귀 적합 수는 실행 결과에서 확인하세요.</p>
                    {cohortKeys.length >= MAX_COHORT_BUILDINGS && (
                      <p className="text-slate-500">최대 {MAX_COHORT_BUILDINGS}개 단지까지 포함할 수 있습니다.</p>
                    )}
                    <div className="flex flex-wrap gap-1">
                      {cohortExtra.map((k) => {
                        const peer = peerBuildings.find((b) => b.building_key === k);
                        const label = peer ? buildingDisplayName(peer) : k.slice(0, 8);
                        return (
                          <button
                            key={k}
                            type="button"
                            className="px-2 py-1 rounded bg-white dark:bg-slate-900 border border-indigo-300 dark:border-indigo-400 text-indigo-950 dark:text-indigo-100 text-sm font-medium"
                            onClick={() => setCohortExtra((prev) => prev.filter((x) => x !== k))}
                            title="코호트에서 제거"
                          >
                            {label} ×
                          </button>
                        );
                      })}
                    </div>
                    {peerOptions.length > 0 && <TargetPicker label="+ 인근단지 추가"
                      options={peerOptions.map(b => ({ key: b.building_key, label: buildingDisplayName(b), address: b.jibun_address || b.road_address || b.address, count: b.count }))} onChoose={addToCohort}
                      disabled={cohortKeys.length >= MAX_COHORT_BUILDINGS} />}
                  </div>
                </details>
              ) : (
              <p className="mt-1 text-slate-700 dark:text-slate-200">원래 단지: {buildingDisplayName(row)}. 목록의 n은 조회 거래수이며, 회귀 적합 수는 실행 결과에서 확인하세요.</p>
              )}
              {cohortStale && panel !== "regression" && (
                <p className="mt-1 text-amber-700">코호트가 변경되었습니다. 「통합분석」을 다시 실행하세요.</p>
              )}
              {cohortExtra.length === 0 && cohortKeys.length >= MAX_COHORT_BUILDINGS && (
                <p className="mt-1 text-slate-500">최대 {MAX_COHORT_BUILDINGS}개 단지까지 포함할 수 있습니다.</p>
              )}
              {cohortExtra.length === 0 && peerOptions.length > 0 && <TargetPicker label="+ 인근단지 추가"
                options={peerOptions.map(b => ({ key: b.building_key, label: buildingDisplayName(b), address: b.jibun_address || b.road_address || b.address, count: b.count }))} onChoose={addToCohort}
                disabled={cohortKeys.length >= MAX_COHORT_BUILDINGS} />}
            </div>
          )}
        </>
      }
      resizable
      zClassName="z-[100]"
      backdropClassName="bg-black/35"
      defaultWidth={defaultSize.width}
      defaultHeight={defaultSize.height}
      maxWidthClass="max-w-4xl"
      minWidth={480}
      minHeight={360}
      bodyClassName="flex-1 min-h-0 overflow-auto px-4 py-3 space-y-4"
    >
          {detailAiContext ? <PublishAiContext context={detailAiContext} /> : null}
          {typeSiblings.length > 0 && (
            <TypeSiblingStrip row={row} siblings={typeSiblings} onOpen={onOpenSibling} />
          )}
          {panel === "trend" && (
            <>
              {trendCohortActive && cohortRollingQ.isLoading && (
                <p className="text-xs text-slate-400 text-center py-6">코호트 롤링 구간 집계 중…</p>
              )}
              {trendCohortActive && cohortRollingQ.isError && (
                <p className="text-xs text-amber-700 text-center py-6">
                  {String(
                    (cohortRollingQ.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
                      "통합 롤링 추세를 불러오지 못했습니다.",
                  )}
                </p>
              )}
              {trendCohortActive && cohortRollingQ.data && (
                <CohortTrendPanel
                  series={cohortRollingQ.data.map(rollingToTrendSeries)}
                  metric={cohortChartMetric}
                  onMetricChange={setCohortChartMetric}
                  buildingCount={cohortRunKeys.length}
                  chartTitle="12개월 롤링 버킷 추이 (꺾은선)"
                  note={
                    cohortRollingQ.data[0]?.stats_as_of_label
                      ? `${cohortRollingQ.data[0].stats_as_of_label}${cohortRollingQ.data[0].window_years ? ` · ${cohortRollingQ.data[0].window_years}년 창` : ""}`
                      : undefined
                  }
                />
              )}
              {!trendCohortActive && panel === "trend" && rollingQ.isLoading && (
                <p className="text-xs text-slate-400 text-center py-6">롤링 구간 집계 중…</p>
              )}
              {!trendCohortActive && panel === "trend" && rollingQ.isError && (
                <p className="text-xs text-amber-700 dark:text-amber-400 text-center py-6">롤링 추세를 불러오지 못했습니다.</p>
              )}
              {!trendCohortActive && panel === "trend" && rollingQ.data && rollingQ.data.points.length > 0 && (
                <>
                  {rollingQ.data.stats_as_of_label && (
                    <p className="text-xs text-indigo-600 dark:text-indigo-400 mb-1">
                      {rollingQ.data.stats_as_of_label}
                      {rollingQ.data.window_years ? ` · ${rollingQ.data.window_years}년 창` : ""}
                    </p>
                  )}
                  <div className="modal-card px-2 py-3">
                    <div className="flex flex-wrap items-center justify-between gap-2 px-1 mb-2">
                      <p className="text-xs font-semibold text-slate-600 dark:text-slate-300">12개월 롤링 버킷 추이</p>
                      <div className="flex flex-wrap items-center gap-2">
                        <RollingScopeToggle value={rollScope} onChange={setRollScope} areaLabel="면적형" />
                        <LongTermMetricToggle
                          metric={rollMetric}
                          onChange={setRollMetric}
                          showQuartiles={rollScope === "all" && rollQuartiles}
                          onQuartilesChange={rollScope === "all" ? setRollQuartiles : undefined}
                          ariaLabel="롤링 구간 단가 기준"
                        />
                      </div>
                    </div>
                    {rollScope === "all" && rollMetric === "median" && (
                      <p className="text-[11px] text-slate-500 dark:text-slate-400 px-1 mb-2">
                        이 12개월 구간 거래의 중앙값입니다. 25·75도 같은 목록입니다. 장기 추세 탭의 만년력 연도 값과 다릅니다.
                      </p>
                    )}
                    {rollScope === "all" && (
                      <RollingTrendChart points={rollingQ.data.points} metric={rollMetric} showQuartiles={rollQuartiles} />
                    )}
                    {rollScope === "area" && areaRollingQ.isLoading && (
                      <p className="text-xs text-slate-400 text-center py-6">면적형 집계 중…</p>
                    )}
                    {rollScope === "area" && areaRollingQ.isError && (
                      <p className="text-xs text-amber-700 dark:text-amber-400 text-center py-6">면적형 추세를 불러오지 못했습니다.</p>
                    )}
                    {rollScope === "area" && areaRollingQ.data && areaRollingQ.data.series.length === 0 && (
                      <p className="text-xs text-slate-400 text-center py-6">면적형으로 나눌 거래가 없습니다.</p>
                    )}
                    {rollScope === "area" && areaRollingQ.data && areaRollingQ.data.series.length > 0 && (
                      <AreaRollingView
                        series={areaRollingQ.data.series}
                        metric={rollMetric}
                        areaRule={areaRollingQ.data.area_rule}
                        areaColumnLabel="면적형"
                      />
                    )}
                  </div>
                  {rollScope === "all" && <div className="modal-table-wrap">
                    <p className="text-xs font-semibold text-slate-600 dark:text-slate-300 px-3 pt-3 pb-1">구간별 수치</p>
                    <table className="w-full text-xs border-collapse modal-inner-table">
                      <thead>
                        <tr>
                          <th className="border px-2 py-1.5 text-left font-medium">구간</th>
                          <th className="border px-2 py-1.5 text-right font-medium">건수</th>
                          {rollMetric === "median" && rollQuartiles && (
                            <th className="border px-2 py-1.5 text-right font-medium">25%</th>
                          )}
                          <th className="border px-2 py-1.5 text-right font-bold text-blue-700 dark:text-blue-400">
                            {longTermPriceLabel(rollMetric)}(만원/㎡)
                          </th>
                          {rollMetric === "median" && rollQuartiles && (
                            <th className="border px-2 py-1.5 text-right font-medium">75%</th>
                          )}
                        </tr>
                      </thead>
                      <tbody>
                        {[...rollingQ.data.points].sort((a, b) => a.bucket_index - b.bucket_index).map((p) => (
                          <tr key={p.bucket_index}>
                            <td className="border px-2 py-1 tabular-nums">{p.label}</td>
                            <td className="border px-2 py-1 text-right tabular-nums">
                              {p.count.toLocaleString("ko-KR")}
                            </td>
                            {rollMetric === "median" && rollQuartiles && (
                              <td className="border px-2 py-1 text-right tabular-nums text-slate-600 dark:text-slate-300">
                                {p.p25 != null ? fmtPrice(p.p25) : "—"}
                              </td>
                            )}
                            <td className="border px-2 py-1 text-right tabular-nums text-blue-600 dark:text-blue-400 font-bold">
                              {(rollMetric === "median" ? p.median : p.mean) != null
                                ? fmtPrice(rollMetric === "median" ? p.median : p.mean)
                                : "—"}
                            </td>
                            {rollMetric === "median" && rollQuartiles && (
                              <td className="border px-2 py-1 text-right tabular-nums text-slate-600 dark:text-slate-300">
                                {p.p75 != null ? fmtPrice(p.p75) : "—"}
                              </td>
                            )}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>}
                </>
              )}
              {!trendCohortActive && panel === "trend" && rollingQ.data && rollingQ.data.points.length === 0 && (
                <p className="text-xs text-slate-400 text-center py-6">표시할 롤링 데이터가 없습니다.</p>
              )}
            </>
          )}

          {panel === "long_term" && (
            <>
              {canAttachPresaleAnnual && !longTermCohortActive && (
                <div className="mb-2 rounded border border-slate-200 dark:border-slate-600 bg-slate-50/80 dark:bg-slate-800/40 px-2 py-1.5 text-[10px] space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-slate-700 dark:text-slate-200">확인된 과거 분양권</span>
                    <span className="text-slate-500">확인된 과거 분양권 없음</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-slate-700 dark:text-slate-200">분양권 직접 검색</span>
                    <span className="text-slate-500">
                      같은 동의 분양권을 비교 분양권으로만 겹칩니다
                    </span>
                    <button
                      type="button"
                      className="ml-auto px-2 py-0.5 rounded border border-slate-300 dark:border-slate-500 text-slate-700 dark:text-slate-200 hover:bg-white dark:hover:bg-slate-700"
                      onClick={() => setShowPresalePicker((v) => !v)}
                    >
                      {showPresalePicker ? "검색 닫기" : "분양권 검색"}
                    </button>
                  </div>
                  {presaleOverlay.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {presaleOverlay.map((p) => (
                        <button
                          key={p.key}
                          type="button"
                          className="px-1.5 py-0.5 rounded bg-white dark:bg-slate-700 border border-slate-200 dark:border-slate-500 text-slate-700 dark:text-slate-200"
                          onClick={() => setPresaleOverlay((prev) => prev.filter((x) => x.key !== p.key))}
                          title="제거"
                        >
                          비교 분양권 · {p.name} ×
                        </button>
                      ))}
                    </div>
                  )}
                  {showPresalePicker && presaleCatalogQ.isLoading && (
                    <p className="text-slate-400">분양권 목록을 불러오는 중…</p>
                  )}
                  {showPresalePicker && presaleCatalogQ.isError && (
                    <p className="text-amber-700">분양권 목록을 불러오지 못했습니다.</p>
                  )}
                  {showPresalePicker && presaleCatalogQ.data && presaleCatalogQ.data.items.length === 0 && (
                    <p className="text-slate-400">
                      {presaleCatalogQ.data.source_dong
                        ? `${presaleCatalogQ.data.source_dong} 분양권 거래가 없습니다.`
                        : "이 동의 분양권 거래가 없습니다."}
                    </p>
                  )}
                  {showPresalePicker && (presaleCatalogQ.data?.items.length ?? 0) > 0 && (
                    <p className="text-slate-500">
                      {presaleCatalogQ.data?.source_dong} 분양권만 표시합니다. 단지명, 주소, 사업블록으로 찾습니다.
                    </p>
                  )}
                  {showPresalePicker && presaleSearchOptions.length > 0 && (
                    <TargetPicker
                      label="+ 비교 분양권"
                      options={presaleSearchOptions}
                      disabled={presaleOverlay.length + 1 >= MAX_COHORT_BUILDINGS}
                      onChoose={(key) => {
                        const item = presaleCatalogQ.data?.items.find((c) => c.building_key === key);
                        if (!item) return;
                        setPresaleOverlay((prev) =>
                          prev.some((p) => p.key === key) || prev.length + 1 >= MAX_COHORT_BUILDINGS
                            ? prev
                            : [...prev, { key, name: item.display_name }],
                        );
                      }}
                    />
                  )}
                </div>
              )}
              {longTermCohortActive && cohortLongTermQ.isLoading && (
                <p className="text-xs text-slate-400 text-center py-6">코호트 연도별 집계 중…</p>
              )}
              {longTermCohortActive && cohortLongTermQ.isError && (
                <p className="text-xs text-amber-700 text-center py-6">
                  {String(
                    (cohortLongTermQ.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
                      "통합 장기 추세를 불러오지 못했습니다.",
                  )}
                </p>
              )}
              {longTermCohortActive && cohortLongTermQ.data && (
                <CohortTrendPanel
                  series={cohortLongTermQ.data.map(yearlyResponseToTrendSeries)}
                  metric={cohortChartMetric}
                  onMetricChange={setCohortChartMetric}
                  buildingCount={cohortRunKeys.length}
                  chartTitle="연도별 추이 (꺾은선)"
                  note="만년력 · 롤링 통계 창과 기간·표본이 다를 수 있음"
                  variant="longTerm"
                  priceMetric={longTermMetric}
                  onPriceMetricChange={setLongTermMetric}
                />
              )}
              {!longTermCohortActive && overlayLongTermSeries && (
                <CohortTrendPanel
                  series={overlayLongTermSeries}
                  metric={cohortChartMetric}
                  onMetricChange={setCohortChartMetric}
                  buildingCount={overlayLongTermSeries.length}
                  chartTitle={
                    typeSiblings.length > 0 && presaleOverlay.length > 0
                      ? "연도별 추이 (본유형 + 같은 지번 유형 + 비교 분양권)"
                      : typeSiblings.length > 0
                        ? "연도별 추이 (본유형 + 같은 지번 유형)"
                        : "연도별 추이 (본단지 + 비교 분양권)"
                  }
                  note={
                    presaleOverlay.length > 0
                      ? "비교 분양권은 별도 선 · 가격을 합치거나 평균내지 않음"
                      : "유형은 키를 합치지 않은 sibling 비교 · 중앙값 병합 없음"
                  }
                  variant="longTerm"
                  priceMetric={longTermMetric}
                  onPriceMetricChange={setLongTermMetric}
                  combineSeries={presaleOverlay.length === 0}
                />
              )}
              {!longTermCohortActive &&
                !overlayLongTermSeries &&
                (presaleOverlay.length > 0 || typeSiblings.length > 0) &&
                (longTermYearQ.isLoading || presaleOverlayQ.isLoading || typeSiblingOverlayQ.isLoading) && (
                <p className="text-xs text-slate-400 text-center py-6">유형별·분양권 연도별 집계 중…</p>
              )}
              {!longTermCohortActive && !overlayLongTermSeries && !presaleOverlay.length && !typeSiblings.length && longTermYearQ.isLoading && (
                <p className="text-xs text-slate-400 text-center py-6">연도별 집계 중…</p>
              )}
              {!longTermCohortActive && !overlayLongTermSeries && !presaleOverlay.length && !typeSiblings.length && !longTermYearQ.isLoading && longTermYears.length === 0 && (
                <p className="text-xs text-slate-400 text-center py-6">표시할 연도별 데이터가 없습니다.</p>
              )}
              {!longTermCohortActive && !overlayLongTermSeries && !presaleOverlay.length && !typeSiblings.length && longTermYears.length > 0 && (
                <>
                  {longTermYears.some((p) => p.year < 2021) && (
                    <p className="text-xs text-indigo-600 dark:text-indigo-400 mb-1">
                      2010–2020 구간 포함 · {longTermYearQ.data?.data_source === "mart" ? "annual mart" : "실시간 집계"}
                    </p>
                  )}
                  <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                    <p className="text-[10px] text-slate-500 dark:text-slate-400">
                      만년력 연도별 추이 · 롤링 통계 창({periodLabel ?? "5년"})과 기간·표본이 다릅니다.
                    </p>
                    <LongTermMetricToggle
                      metric={longTermMetric}
                      onChange={setLongTermMetric}
                      showQuartiles={showQuartiles}
                      onQuartilesChange={setShowQuartiles}
                    />
                  </div>
                  <div className="modal-card px-2 py-3">
                    <p className="text-xs font-semibold text-slate-600 dark:text-slate-300 px-1 mb-2">추이 (꺾은선)</p>
                    <YearlyTrendChart points={longTermYears} metric={longTermMetric} showQuartiles={showQuartiles} />
                  </div>
                  <div className="modal-table-wrap">
                    <p className="text-xs font-semibold text-slate-600 dark:text-slate-300 px-3 pt-3 pb-1">연도별 수치</p>
                    <table className="w-full text-xs border-collapse modal-inner-table">
                      <thead>
                        <tr>
                          <th className="border px-2 py-1.5 text-left font-medium">연도</th>
                          <th className="border px-2 py-1.5 text-right font-medium">건수</th>
                          {showQuartiles && (
                            <th className="border px-2 py-1.5 text-right font-medium">25%</th>
                          )}
                          <th className="border px-2 py-1.5 text-right font-bold text-blue-700 dark:text-blue-400">
                            {longTermPriceLabel(longTermMetric)}(만원/㎡)
                          </th>
                          {showQuartiles && (
                            <th className="border px-2 py-1.5 text-right font-medium">75%</th>
                          )}
                        </tr>
                      </thead>
                      <tbody>
                        {longTermYears.map((p) => (
                          <tr key={p.year}>
                            <td className="border px-2 py-1 tabular-nums">{p.year}</td>
                            <td className="border px-2 py-1 text-right tabular-nums">
                              {p.count.toLocaleString("ko-KR")}
                            </td>
                            {showQuartiles && (
                              <td className="border px-2 py-1 text-right tabular-nums text-slate-600 dark:text-slate-300">
                                {p.p25 != null ? fmtPrice(p.p25) : "—"}
                              </td>
                            )}
                            <td className="border px-2 py-1 text-right tabular-nums text-blue-600 dark:text-blue-400 font-bold">
                              {yearlyPointPrice(p, longTermMetric) != null ? fmtPrice(yearlyPointPrice(p, longTermMetric)!) : "—"}
                            </td>
                            {showQuartiles && (
                              <td className="border px-2 py-1 text-right tabular-nums text-slate-600 dark:text-slate-300">
                                {p.p75 != null ? fmtPrice(p.p75) : "—"}
                              </td>
                            )}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </>
          )}

          {panel === "histogram" && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <span className="text-slate-500">표본 범위</span>
                <select
                  value={histScope}
                  onChange={(e) => setHistScope(e.target.value === "single" ? "single" : "all")}
                  className="modal-select"
                >
                  <option value="all">{usesMartPeriod ? "분석 구간 전체" : "전체 연도"}</option>
                  <option value="single">특정 연도만</option>
                </select>
                {histScope === "single" && (
                  <select
                    value={histYear ?? ""}
                    onChange={(e) => setHistYear(Number(e.target.value))}
                    className="modal-select"
                  >
                    {histYears.map((p) => (
                      <option key={p.year} value={p.year}>
                        {p.year} ({p.count.toLocaleString("ko-KR")}건)
                      </option>
                    ))}
                  </select>
                )}
              </div>
              {histCohortActive && cohortHistQ.isLoading && (
                <p className="text-xs text-slate-400 text-center py-4">코호트 분포 계산 중…</p>
              )}
              {histCohortActive && cohortHistQ.isError && (
                <p className="text-xs text-amber-700 text-center py-4">통합 분포를 불러오지 못했습니다.</p>
              )}
              {histCohortActive && cohortHistQ.data && (
                <>
                  <p className="text-xs text-indigo-700 dark:text-indigo-300 bg-indigo-50 border border-indigo-100 rounded px-2 py-1">
                    {cohortRunKeys.length}개 단지 통합 · 실시간 · n={cohortHistQ.data.n.toLocaleString("ko-KR")}건
                  </p>
                  <p className="text-[11px] text-slate-500">
                    최소 {fmtPrice(cohortHistQ.data.min_unit_price)} · 25% {fmtPrice(cohortHistQ.data.p25_unit_price)} · 중앙값{" "}
                    {fmtPrice(cohortHistQ.data.median_unit_price)} · 75% {fmtPrice(cohortHistQ.data.p75_unit_price)} · 최대{" "}
                    {fmtPrice(cohortHistQ.data.max_unit_price)} (만원/㎡, 막대와 같은 표본)
                  </p>
                  <div className="rounded-lg border border-slate-100 bg-slate-50/60 px-2 py-2">
                    <HistogramChart bins={cohortHistQ.data.bins} box={cohortHistQ.data} />
                  </div>
                </>
              )}
              {!histCohortActive && histQ.isLoading && <p className="text-xs text-slate-400 text-center py-4">분포 계산 중…</p>}
              {!histCohortActive && histQ.isError && <p className="text-xs text-red-500 text-center py-4">분포를 불러오지 못했습니다.</p>}
              {!histCohortActive && histQ.data && (
                <>
                  <p className="text-xs text-slate-500">
                    {histScope === "single" && histYear != null && (
                      <>
                        {" "}
                        · 대상 연도 <strong className="text-slate-700">{histYear}</strong>
                      </>
                    )}
                    {histScope === "all" && usesMartPeriod && periodLabel && (
                      <span> · 분석 {periodLabel}</span>
                    )}
                  </p>
                  <p className="text-[11px] text-slate-500">
                    최소 {fmtPrice(histQ.data.min_unit_price)} · 25% {fmtPrice(histQ.data.p25_unit_price)} · 중앙값{" "}
                    {fmtPrice(histQ.data.median_unit_price)} · 75% {fmtPrice(histQ.data.p75_unit_price)} · 최대{" "}
                    {fmtPrice(histQ.data.max_unit_price)} (만원/㎡, 막대와 같은 표본)
                  </p>
                  <div className="rounded-lg border border-slate-100 bg-slate-50/60 px-2 py-2">
                    <HistogramChart bins={histQ.data.bins} box={histQ.data} />
                  </div>
                </>
              )}
            </div>
          )}

          {panel === "transactions" && (
            <div className="space-y-2 flex flex-col min-h-[360px]">
              {activeTxQ.isLoading && (
                <p className="text-xs text-slate-400 text-center py-4">
                  {txCohortActive ? "코호트 목록 불러오는 중…" : "목록 불러오는 중…"}
                </p>
              )}
              {activeTxQ.isError && (
                <p className="text-xs text-amber-700 dark:text-amber-400 text-center py-4">
                  {txCohortActive ? "통합 거래 목록을 불러오지 못했습니다." : "목록을 불러오지 못했습니다."}
                </p>
              )}
              {activeTxQ.data && (
                <>
                  <div className="flex flex-wrap items-start justify-between gap-2 shrink-0">
                    <p
                      className={
                        txCohortActive
                          ? "text-[10px] text-indigo-700 dark:text-indigo-300 bg-indigo-50 border border-indigo-100 rounded px-2 py-1"
                          : "text-[10px] text-slate-500 dark:text-slate-400"
                      }
                    >
                      {txCohortActive ? (
                        <>
                          {cohortRunKeys.length}개 단지 통합 · 실시간 · 전체{" "}
                          {activeTxQ.data.total.toLocaleString("ko-KR")}건
                        </>
                      ) : (
                        <>
                          전체{" "}
                          <strong className="text-slate-700 dark:text-slate-200">
                            {activeTxQ.data.total.toLocaleString("ko-KR")}
                          </strong>
                          건
                        </>
                      )}
                      {yearFrom != null || yearTo != null ? (
                        <span>
                          {" "}
                          · 연도 {yearFrom ?? "…"}–{yearTo ?? "…"}
                        </span>
                      ) : usesMartPeriod && periodLabel ? (
                        <span> · 분석 {periodLabel}</span>
                      ) : txCohortActive ? null : (
                        " (전체 연도)"
                      )}
                    </p>
                    <div className="flex items-center gap-2 shrink-0">
                      <TxListSubViewToggle value={txSubView} onChange={setTxSubView} />
                      {txExportButton}
                    </div>
                  </div>
                  {txExportError && <p className="text-[10px] text-red-500">{txExportError}</p>}
                  {txSubView === "aggregate" ? (
                    <TransactionAggregatePanel
                      items={activeTxQ.data.items}
                      total={activeTxQ.data.total}
                      truncated={Boolean(activeTxQ.data.truncated)}
                      dimensions={txAggDimensions}
                      presets={txAggPresets}
                      defaultDimension="dong"
                      defaultRow="dong"
                      defaultCol="contract_year"
                      defaultPresetId="dong_year"
                      dimensionValue={txDimValue}
                      unitPrice={collectiveTxUnitPrice}
                      area={collectiveTxArea}
                      drillDownKey={collectiveTxDrillDownKey}
                      onDrillDown={handleTxDrillDown}
                    />
                  ) : (
                    <CollectiveTransactionTable
                      items={activeTxQ.data.items}
                      assetType={effectiveAssetType}
                      showBuilding={txCohortActive}
                      truncated={activeTxQ.data.truncated}
                      externalSelectFilters={txExternalFilters}
                      externalFilterToken={txExternalFilterToken}
                    />
                  )}
                </>
              )}
            </div>
          )}

          {panel === "floor_index" && (
            <FloorIndexPanel
              buildingKey={row.building_key}
              cohortKeys={cohortRunKeys}
              cohortRunId={cohortRunForPanel("floor_index")}
              assetType={effectiveAssetType}
              yearFrom={yearFrom}
              yearTo={yearTo}
              periodStart={periodStart ?? undefined}
              periodEnd={periodEnd ?? undefined}
              experiment={experiment}
              floorIndexEligible={analysis.floor_index}
              gateTip={gateTip}
            />
          )}

          {panel === "danji" && (
            <>
              {danjiQ.isLoading && (
                <p className="text-xs text-slate-400 text-center py-6">단지 정보 불러오는 중…</p>
              )}
              {danjiQ.isError && (
                <p className="text-xs text-amber-700 dark:text-amber-400 text-center py-6">
                  단지 정보를 불러오지 못했습니다.
                </p>
              )}
              {danjiQ.data && (
                <DanjiAttributesPanel
                  data={danjiQ.data}
                  assetType={effectiveAssetType}
                  complexScale={row.scale_scope === "complex" || typeSiblings.length > 0}
                />
              )}
            </>
          )}

          {panel === "rent" && (
            <SaleRentJoinPanel
              buildingKey={row.building_key}
              assetType={effectiveAssetType}
              windowYears={windowYears}
            />
          )}

          {panel === "regression" && (
            <BuildingRegressionPanel
              buildingKey={row.building_key}
              cohortKeys={cohortKeys}
              assetType={effectiveAssetType}
              yearFrom={yearFrom}
              yearTo={yearTo}
              periodStart={periodStart ?? undefined}
              periodEnd={periodEnd ?? undefined}
              experiment={experiment}
              countTotal={countTotal}
              countRecent={countRecent}
              gateMessages={analysis.messages}
              displayLabel={row.display_label}
            />
          )}
    </DraggableModalShell>
  );
}
