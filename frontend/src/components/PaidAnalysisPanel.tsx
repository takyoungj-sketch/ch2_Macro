import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  fetchFreeStats,
  fetchFreeStatsBulk,
  fetchPaidMatrixYearly,
  fetchRegions,
  fetchUpperStats,
} from "../api/client";
import {
  MATRIX_VIEW_OPTIONS,
  normalizeRowAxis,
  type MatrixMode,
  type MatrixRowAxis,
} from "../constants/jimokGroup";
import { REGIONS_CATALOG_QUERY_KEY } from "../constants/regionsCatalog";
import {
  buildFreeStatsExplain,
  buildMatrixLegendExplain,
  buildPaidFilteredExplain,
} from "../constants/landStatsExplain";
import { useAppStore } from "../store";
import { type MatrixYearlyRequest, type MatrixYearlyStat, normalizeFreeStatsWindowYears } from "../types";
import { parseApiError } from "../utils/apiError";
import {
  calendarYearReferenceRows,
} from "../utils/freeStatsV2";
import { buildPaidMatrixCellRequest, buildPaidPayload, paidFilterSignature } from "../utils/paidAnalysisPayload";
import { resolveUnionBeopjungriCodes } from "../utils/regionTier";
import { resolveUpperSingleFromTier, upperToFreeStatsShape } from "../utils/upperTierStats";
import { shouldUseBulkStats } from "../utils/statsFetchStrategy";
import MatrixStatsTable, { MatrixStatsLegend } from "./MatrixStatsTable";
import PaidMatrixYearlyModal from "./PaidMatrixYearlyModal";
import YearlyStatsTable from "./YearlyStatsTable";
import AnalysisHelpPanel from "./AnalysisHelpPanel";
import { filteredAnalysisResultTitle } from "../constants/landAnalysisLabels";
import RegionalProfileLink from "./RegionalProfileLink";
import { PublishAiContext } from "@ch2/ai-assistant/ActiveAiView";
import {
  buildLandMatrixContext,
  landFiltersFromRequest,
  landPeriodFromRequest,
  landRegionFullLabel,
} from "../api/aiContext";
import { ai2LandFilteredScope } from "@ch2/ai2-screen/landEvidence";

export default function PaidAnalysisPanel() {
  const viewMode = useAppStore((s) => s.viewMode);
  const paidBasicStatsKick = useAppStore((s) => s.paidBasicStatsKick);
  const syncPaidBasicStatsMeta = useAppStore((s) => s.syncPaidBasicStatsMeta);
  const tierSelection = useAppStore((s) => s.tierSelection);
  const paidRequest = useAppStore((s) => s.paidRequest);
  const paidRoadExcluded = useAppStore((s) => s.paidRoadExcluded);
  const paidAreaExcluded = useAppStore((s) => s.paidAreaExcluded);
  const paidDealTypeExcluded = useAppStore((s) => s.paidDealTypeExcluded);
  const freeStatsWindowYears = useAppStore((s) =>
    normalizeFreeStatsWindowYears(s.freeStatsWindowYears)
  );
  const status = useAppStore((s) => s.paidAnalysisStatus);
  const result = useAppStore((s) => s.paidAnalysisResult);
  const apiErr = useAppStore((s) => s.paidAnalysisError);
  const startedAt = useAppStore((s) => s.paidAnalysisStartedAt);
  const runPaidFilteredAnalysis = useAppStore((s) => s.runPaidFilteredAnalysis);
  const cancelPaidFilteredAnalysis = useAppStore((s) => s.cancelPaidFilteredAnalysis);
  const setPaidRequest = useAppStore((s) => s.setPaidRequest);
  const paidBulkBeopjungriCodes = useAppStore((s) => s.paidBulkBeopjungriCodes);
  const paidFilteredAnalysisScopeNotice = useAppStore((s) => s.paidFilteredAnalysisScopeNotice);

  const matrixMode: MatrixMode =
    (result?.request.matrix_mode ?? paidRequest.matrix_mode) === "group" ? "group" : "category";
  /** 행 축: 실행된 요청이 기준. 응답 request 에 row_axis 가 없으면 용도지역. */
  const rowAxis: MatrixRowAxis = normalizeRowAxis(
    result ? result.request.row_axis : paidRequest.row_axis,
  );
  const filtersChanged = result !== null
    && paidFilterSignature(result.request) !== paidFilterSignature(
      buildPaidPayload(paidRequest, [], paidRoadExcluded, paidAreaExcluded, paidDealTypeExcluded)
    );

  const [trendModal, setTrendModal] = useState<{
    zoneType: string;
    landCategory: string;
  } | null>(null);
  const [trendLoading, setTrendLoading] = useState(false);
  const [trendError, setTrendError] = useState<string | null>(null);
  const [trendRows, setTrendRows] = useState<MatrixYearlyStat[]>([]);
  const [trendRequest, setTrendRequest] = useState<MatrixYearlyRequest | null>(null);
  const trendRequestId = useRef(0);

  const { data: regions = [], isLoading: regionsLoading } = useQuery({
    queryKey: REGIONS_CATALOG_QUERY_KEY,
    queryFn: () => fetchRegions(),
    staleTime: 6 * 60 * 60 * 1000,
  });

  const resolvedCodes = useMemo(
    () => resolveUnionBeopjungriCodes(regions, tierSelection),
    [regions, tierSelection]
  );

  const upperSingle = useMemo(() => resolveUpperSingleFromTier(tierSelection), [tierSelection]);
  const useUpperPaidBasic = viewMode === "paid" && upperSingle !== null;

  const bulkKey = useMemo(() => [...resolvedCodes].slice().sort().join(","), [resolvedCodes]);

  /** 지역 변경 시 매트릭스는 항상 용도×지목(category) — 지목군은 버튼으로만 */
  const regionScopeKey = useMemo(() => {
    if (upperSingle != null) {
      return `upper:${upperSingle.level}:${upperSingle.code}`;
    }
    return `beop:${bulkKey}`;
  }, [upperSingle, bulkKey]);
  const prevRegionScopeKey = useRef<string | null>(null);
  useEffect(() => {
    const prev = prevRegionScopeKey.current;
    prevRegionScopeKey.current = regionScopeKey;
    if (prev === null || prev === regionScopeKey) return;
    trendRequestId.current += 1;
    setPaidRequest({ matrix_mode: "category", row_axis: undefined });
    setTrendModal(null);
    setTrendRequest(null);
    setTrendLoading(false);
    setTrendError(null);
    setTrendRows([]);
    if (status === "success" || status === "loading" || status === "error") {
      cancelPaidFilteredAnalysis();
    }
  }, [regionScopeKey, setPaidRequest, cancelPaidFilteredAnalysis, status]);

  const useBulkBasic =
    viewMode === "paid" &&
    !useUpperPaidBasic &&
    shouldUseBulkStats(resolvedCodes.length, upperSingle);

  const canFetchBasic =
    !regionsLoading &&
    viewMode === "paid" &&
    (useUpperPaidBasic ||
      useBulkBasic ||
      (!upperSingle && resolvedCodes.length === 1));

  const {
    data: basicData,
    isLoading: basicLoading,
    isError: basicIsError,
    error: basicError,
  } = useQuery({
    queryKey: useUpperPaidBasic
      ? [
          "upperStats",
          upperSingle!.level,
          upperSingle!.code,
          paidBasicStatsKick,
          freeStatsWindowYears,
        ]
      : useBulkBasic
        ? ["freeStatsBulkV2", bulkKey, paidBasicStatsKick, freeStatsWindowYears]
        : ["freeStatsV2", resolvedCodes[0] ?? "", paidBasicStatsKick, viewMode, freeStatsWindowYears],
    queryFn: async () => {
      if (useUpperPaidBasic) {
        const up = await fetchUpperStats(upperSingle!.level, upperSingle!.code, {
          window_years: freeStatsWindowYears,
        });
        return upperToFreeStatsShape(up);
      }
      if (useBulkBasic) {
        return fetchFreeStatsBulk(resolvedCodes, { window_years: freeStatsWindowYears });
      }
      return fetchFreeStats(resolvedCodes[0]!, { window_years: freeStatsWindowYears });
    },
    enabled: canFetchBasic,
  });

  useEffect(() => {
    if (basicData === undefined) return;
    if (useUpperPaidBasic) {
      syncPaidBasicStatsMeta({ analysis_base_key: null, beopjungri_code: null });
      return;
    }
    syncPaidBasicStatsMeta({
      analysis_base_key: basicData.analysis_base_key ?? null,
      beopjungri_code: basicData.beopjungri_code ?? null,
    });
  }, [basicData, useUpperPaidBasic, syncPaidBasicStatsMeta]);

  /** 상단 참고표: 순수 만년력 연도(1·1~12·31). 필터 칩과 무관. */
  const yearlyReferenceRowsPaid = useMemo(() => {
    if (!basicData) return [];
    const cal = calendarYearReferenceRows(basicData);
    if (cal && cal.length > 0) return cal;
    return basicData.by_year ?? [];
  }, [basicData]);

  const isLoading = status === "loading";
  const [analyzeWaitSec, setAnalyzeWaitSec] = useState(0);
  useEffect(() => {
    if (!isLoading || startedAt == null) {
      setAnalyzeWaitSec(0);
      return;
    }
    const update = () =>
      setAnalyzeWaitSec(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    update();
    const id = window.setInterval(update, 400);
    return () => window.clearInterval(id);
  }, [isLoading, startedAt]);

  const codesForPaidMatrix = useMemo(() => {
    if (paidBulkBeopjungriCodes != null && paidBulkBeopjungriCodes.length > 0) {
      return paidBulkBeopjungriCodes;
    }
    /**
     * 상위지역(시·도/시군구/읍·면·동) 기본통계는 beopjungri_code 에 region_code(8자 등)가 들어간다.
     * paid API·매트릭스 모달은 10자리 법정리 코드가 필요하므로 산하 union(resolvedCodes)를 우선한다.
     */
    if (useUpperPaidBasic) {
      return resolvedCodes;
    }
    const fromBasic = basicData?.beopjungri_code
      ?.split(",")
      .map((x) => x.trim())
      .filter(Boolean);
    if (fromBasic != null && fromBasic.length > 0) return fromBasic;
    return resolvedCodes;
  }, [paidBulkBeopjungriCodes, basicData?.beopjungri_code, resolvedCodes, useUpperPaidBasic]);

  const closeTrend = () => {
    trendRequestId.current += 1;
    setTrendModal(null);
    setTrendRequest(null);
    setTrendLoading(false);
    setTrendError(null);
    setTrendRows([]);
  };

  const openMatrixTrend = useCallback(
    async (zoneType: string, landCategory: string) => {
      if (!result) return;
      const requestId = ++trendRequestId.current;
      const body = buildPaidMatrixCellRequest(result.request, zoneType, landCategory);

      setTrendModal({ zoneType, landCategory });
      setTrendRequest(body);
      setTrendLoading(true);
      setTrendError(null);
      setTrendRows([]);
      try {
        const data = await fetchPaidMatrixYearly(body);
        if (trendRequestId.current === requestId) setTrendRows(data.rows ?? []);
      } catch (e) {
        if (trendRequestId.current === requestId) setTrendError(parseApiError(e).message);
      } finally {
        if (trendRequestId.current === requestId) setTrendLoading(false);
      }
    },
    [result]
  );

  const switchMatrixView = useCallback(
    (nextRowAxis: MatrixRowAxis, mode: MatrixMode) => {
      if (mode === matrixMode && nextRowAxis === rowAxis) return;
      closeTrend();
      // 기본(용도지역)은 키를 두지 않아 요청 본문이 예전과 같다.
      setPaidRequest({
        matrix_mode: mode,
        row_axis: nextRowAxis === "zone_group" ? "zone_group" : undefined,
      });
      if (codesForPaidMatrix.length > 0 && status === "success") {
        void runPaidFilteredAnalysis(codesForPaidMatrix);
      }
    },
    [
      matrixMode,
      rowAxis,
      setPaidRequest,
      codesForPaidMatrix,
      status,
      runPaidFilteredAnalysis,
    ]
  );

  /** AI 문맥: 실행된 요청(result.request) 기준. 화면의 현재 필터 입력값이 아니다. */
  const aiRegion = useMemo(() => landRegionFullLabel(tierSelection, regions), [tierSelection, regions]);
  const aiRegionLabel = aiRegion.label || basicData?.beopjungri_name || "";
  const aiFilteredContext = useMemo(() => {
    if (!result) return null;
    const executed = result.request;
    return buildLandMatrixContext({
      resultKind: "filtered",
      scope: {
        regionLabel: aiRegionLabel,
        regionLevel: aiRegion.level,
        regionCodes: executed.region_codes ?? executed.region_selections?.map((unit) => unit.code) ?? null,
        period: landPeriodFromRequest(executed),
        filters: landFiltersFromRequest(executed),
        asOfMonth: result.as_of_month ?? basicData?.as_of_month ?? null,
        statsReferenceDate: result.stats_reference_date ?? basicData?.stats_reference_date ?? null,
      },
      matrixMode,
      matrix: result.matrix,
      byZone: result.by_zone,
      byLandCategory: result.by_land_category,
      byYear: result.by_year,
      total: result.total,
      filtersChanged,
    });
  }, [result, aiRegionLabel, aiRegion.level, basicData?.as_of_month, basicData?.stats_reference_date, matrixMode, filtersChanged]);

  const setAi2LandEvidence = useAppStore((s) => s.setAi2LandEvidence);
  useEffect(() => {
    if (status !== "success" || !result || !aiFilteredContext) return;
    setAi2LandEvidence({ context: aiFilteredContext, queryScope: ai2LandFilteredScope(result.request) });
    return () => setAi2LandEvidence(null);
  }, [status, result, aiFilteredContext, setAi2LandEvidence]);

  // 셀 모달이 열려 있는 동안 AI2에 그 칸을 알린다. 닫히거나 패널이 사라지면 비운다.
  const setAi2LandCell = useAppStore((s) => s.setAi2LandCell);
  useEffect(() => {
    setAi2LandCell(trendModal);
    return () => setAi2LandCell(null);
  }, [trendModal, setAi2LandCell]);

  const legendExplain = useMemo(() => buildMatrixLegendExplain(), []);
  const basicStatsExplain = useMemo(
    () =>
      basicData
        ? buildFreeStatsExplain({
            data: basicData,
            viewMode: "paid",
            isPaidBasic: true,
            windowYears: freeStatsWindowYears,
            useUpper: useUpperPaidBasic,
            upperLevelLabel: upperSingle
              ? `${upperSingle.level} (${upperSingle.code})`
              : undefined,
          })
        : null,
    [basicData, freeStatsWindowYears, useUpperPaidBasic, upperSingle],
  );
  const filteredExplain = useMemo(
    () =>
      result
        ? buildPaidFilteredExplain({
            result,
            regionLabel: basicData?.beopjungri_name,
          })
        : null,
    [result, basicData?.beopjungri_name],
  );

  return (
    <div className="space-y-4">
      {/* 기본 통계 보기와 동일: 상단 연도별 표 + 범례 1회만 (매트릭스에는 범례 비표시) */}
      <div className="bg-white rounded-xl shadow-sm p-5 space-y-5">
        {basicLoading && (
          <p className="text-xs text-slate-400 text-center py-4">연도별 요약 불러오는 중…</p>
        )}
        {basicIsError && (
          <p className="text-xs text-amber-700 text-center py-2">
            연도별 요약을 불러오지 못했습니다
            {basicError ? ` — ${parseApiError(basicError).message}` : ""}
          </p>
        )}
        {!basicLoading && basicData && (
          <>
            {Boolean(basicData.stats_excluded_codes?.length) && (
              <p className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded-md px-2 py-1.5 leading-snug mb-3">
                사전 집계가 없는 법정코드 {(basicData.stats_excluded_codes ?? []).length}건은 요청 목록에서는 보냈지만
                합산 표본에서는 자동으로 제외했습니다. 예:{" "}
                {(basicData.stats_excluded_codes ?? []).slice(0, 6).join(", ")}
                {(basicData.stats_excluded_codes?.length ?? 0) > 6 ? " …" : ""}
              </p>
            )}
            <div className="flex flex-wrap items-stretch gap-3 gap-y-2">
              <div className="flex items-start gap-1 shrink-0 self-start max-w-md">
                <h2 className="text-base font-bold text-slate-800 leading-tight">
                  {basicData.beopjungri_name}
                </h2>
                <AnalysisHelpPanel explain={basicStatsExplain} />
                <RegionalProfileLink />
              </div>
              <div className="min-w-0 flex-1 basis-[12rem]">
                <YearlyStatsTable rows={yearlyReferenceRowsPaid} hideTitle />
              </div>
              <MatrixStatsLegend matchYearlyStatsHeight helpExplain={legendExplain} />
            </div>
          </>
        )}
        {!basicLoading && !basicData && !basicIsError && canFetchBasic && (
          <p className="text-xs text-slate-400 text-center py-4">연도별 요약 데이터가 없습니다.</p>
        )}
      </div>

      {isLoading && (
        <div className="flex flex-col items-center justify-center gap-3 py-8 px-4 text-center rounded-xl bg-white shadow-sm border border-slate-100">
          {paidFilteredAnalysisScopeNotice ? (
            <p className="text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded-md px-3 py-2 max-w-lg leading-relaxed text-left">
              {paidFilteredAnalysisScopeNotice}
            </p>
          ) : null}
          <div
            className="h-9 w-9 rounded-full border-2 border-slate-200 border-t-blue-600 animate-spin shrink-0"
            aria-hidden
          />
          <div className="text-sm text-slate-700">
            필터 분석 중…{" "}
            {analyzeWaitSec > 0 && (
              <span className="text-slate-500 font-medium tabular-nums">({analyzeWaitSec}초 경과)</span>
            )}
          </div>
          {analyzeWaitSec >= 5 && (
            <button
              type="button"
              onClick={() => cancelPaidFilteredAnalysis()}
              className="mt-1 text-[11px] text-slate-500 underline underline-offset-2 hover:text-red-600"
            >
              취소하고 초기 상태로
            </button>
          )}
        </div>
      )}

      {!isLoading && apiErr != null && (
        <div
          className={`rounded-xl border px-4 py-3 text-center text-sm leading-relaxed ${
            apiErr.status === 404
              ? "border-amber-200 bg-amber-50 text-amber-950"
              : "border-red-200 bg-red-50 text-red-800"
          }`}
          role="alert"
        >
          {paidFilteredAnalysisScopeNotice ? (
            <p className="text-[11px] text-left text-slate-700 bg-white/70 border border-slate-200 rounded-md px-2 py-1.5 mb-2 leading-relaxed">
              {paidFilteredAnalysisScopeNotice}
            </p>
          ) : null}
          <p className="font-medium">{apiErr.message}</p>
        </div>
      )}

      {!isLoading && status === "success" && result && aiFilteredContext && (
        <PublishAiContext context={aiFilteredContext} />
      )}

      {!isLoading && status === "success" && result && (
        <div className="bg-white rounded-xl shadow-sm p-5 space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1">
              <h2 className="text-base font-bold text-slate-800">{filteredAnalysisResultTitle()}</h2>
              <AnalysisHelpPanel explain={filteredExplain} />
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs text-slate-400">{result.response_ms}ms</span>
              <button
                type="button"
                onClick={() => void runPaidFilteredAnalysis(codesForPaidMatrix)}
                disabled={resolvedCodes.length === 0 || isLoading}
                className="text-xs font-medium text-blue-600 hover:text-blue-800 disabled:opacity-40"
              >
                {filtersChanged ? "현재 필터로 재실행" : "동일 조건 재실행"}
              </button>
            </div>
          </div>

          {filtersChanged && (
            <p role="status" className="text-xs text-amber-800">
              필터가 변경됐습니다. 현재 표와 칸 상세는 마지막으로 실행한 조건을 표시합니다.
            </p>
          )}

          {paidFilteredAnalysisScopeNotice ? (
            <p className="text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded-md px-2 py-1.5 leading-relaxed">
              {paidFilteredAnalysisScopeNotice}
            </p>
          ) : null}

          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
            <span className="font-medium text-slate-700">매트릭스</span>
            {MATRIX_VIEW_OPTIONS.map((opt) => (
              <button
                key={`${opt.rowAxis}:${opt.mode}`}
                type="button"
                onClick={() => switchMatrixView(opt.rowAxis, opt.mode)}
                disabled={isLoading}
                aria-pressed={matrixMode === opt.mode && rowAxis === opt.rowAxis}
                className={
                  matrixMode === opt.mode && rowAxis === opt.rowAxis
                    ? "rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-white"
                    : "rounded border border-slate-300 bg-white px-2 py-0.5 hover:bg-slate-50 disabled:opacity-40"
                }
              >
                {opt.label}
              </button>
            ))}
          </div>

          <MatrixStatsTable
            title=""
            matrix={result.matrix}
            byZone={result.by_zone}
            byLandCategory={result.by_land_category}
            landAxisLabel={matrixMode === "group" ? "지목군" : "지목"}
            rowAxisLabel={rowAxis === "zone_group" ? "용도군" : "용도지역"}
            zoneGroups={rowAxis === "zone_group" ? result.zone_groups : null}
            zoneGroupComposition={rowAxis === "zone_group" ? result.zone_group_composition : null}
            showEmbeddedLegend={false}
            onPaidMatrixCellClick={openMatrixTrend}
            suppressEscapeClose={trendModal != null}
          />
        </div>
      )}

      <PaidMatrixYearlyModal
        open={trendModal != null}
        onClose={closeTrend}
        loading={trendLoading}
        error={trendError}
        zoneType={trendModal?.zoneType ?? ""}
        landCategory={trendModal?.landCategory ?? ""}
        matrixMode={trendRequest?.matrix_mode}
        rowAxis={normalizeRowAxis(trendRequest?.row_axis)}
        zoneComposition={
          (result?.matrix ?? []).find(
            (cell) => cell.zone_type === trendModal?.zoneType && cell.land_category === trendModal?.landCategory,
          )?.zone_composition ?? null
        }
        rows={trendRows}
        filterRequest={trendRequest}
        aiRegionLabel={aiRegionLabel}
        aiAsOfMonth={result?.as_of_month ?? basicData?.as_of_month ?? null}
        aiCellStats={
          (result?.matrix ?? []).find(
            (cell) => cell.zone_type === trendModal?.zoneType && cell.land_category === trendModal?.landCategory,
          )?.stats ?? null
        }
      />
    </div>
  );
}
