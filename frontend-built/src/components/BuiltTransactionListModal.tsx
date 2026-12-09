import { useEffect, useMemo, useReducer, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import {
  downloadBuiltTransactionsCsv,
  fetchAllBuiltTransactions,
  rankSimilarity,
  type TransactionQueryParams,
} from "../api/client";
import type { AssetType, BuiltTransactionRow } from "../types";
import { isOnlyDetached, isUnifiedAsset } from "../utils/assetTypes";
import type { BuiltTxDrillDownFilters } from "../utils/builtTxAggregate";
import {
  defaultBands,
  type BandMap,
  type RowOverride,
} from "../utils/allocationCost";
import {
  TRANSACTION_AGGREGATE_HELP,
  TRANSACTION_CSV_HELP,
} from "../utils/builtTransactionHelp";
import AnalysisHelpPanel from "./AnalysisHelpPanel";
import BuiltTransactionAggregate from "./BuiltTransactionAggregate";
import BuiltTransactionTable from "./BuiltTransactionTable";
import { AllocationDetailDialog, AllocationReferenceDialog } from "./AllocationUi";
import DraggableModalShell from "./DraggableModalShell";
import {
  nextSelectedTransactionId,
  toggleTransactionReview,
} from "../utils/transactionReviewState";
import {
  buildSimilarityRequest,
  errorMapFromResponse,
  fillDraftFromRow,
  hashSimilarityRows,
  initialSimilarityState,
  itemById,
  similarityFilterSummary,
  similarityReducer,
  similaritySnapshot,
  similaritySummary,
  similaritySubjectSummary,
  validateSimilarityDraft,
  type SimilarityErrorMap,
} from "../utils/similarity";
import SimilarityInputDialog from "./SimilarityInputDialog";
import SimilarityPopover from "./SimilarityPopover";
import { buildAi2TransactionView, type Ai2TransactionView } from "@ch2/ai2-screen/transactionEvidence";

async function txExportErrorMessage(err: unknown): Promise<string> {
  const ax = err as { response?: { data?: Blob | { detail?: string } } };
  const data = ax.response?.data;
  if (data instanceof Blob) {
    try {
      const text = await data.text();
      const parsed = JSON.parse(text) as { detail?: string };
      if (parsed.detail) return parsed.detail;
    } catch {
      /* fall through */
    }
  } else if (data && typeof data === "object" && "detail" in data && data.detail) {
    return String(data.detail);
  }
  return "CSV보내기에 실패했습니다.";
}

function defaultTxModalSize(): { width: number; height: number } {
  if (typeof window === "undefined") return { width: 960, height: 640 };
  return {
    width: Math.min(1152, window.innerWidth - 32),
    height: Math.min(Math.round(window.innerHeight * 0.85), Math.max(520, window.innerHeight - 48)),
  };
}

export default function BuiltTransactionListModal({
  open,
  onClose,
  assetType,
  exportParams,
  summary,
  onAi2ViewChange,
}: {
  open: boolean;
  onClose: () => void;
  assetType: AssetType;
  exportParams: Omit<TransactionQueryParams, "page" | "page_size">;
  summary?: string;
  /** AI2-009: 관리자 AI2 근거용 모달 상태. 모달 계산·표시에는 쓰지 않는다. */
  onAi2ViewChange?: (view: Ai2TransactionView | null) => void;
}) {
  const [exportLoading, setExportLoading] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [defaultSize] = useState(defaultTxModalSize);
  const [allocation, setAllocation] = useState(false);
  const [bands, setBands] = useState<BandMap>(() => defaultBands());
  const [rowOverrides, setRowOverrides] = useState<Record<number, RowOverride>>({});
  const [refOpen, setRefOpen] = useState(false);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [selectedRowId, setSelectedRowId] = useState<number | null>(null);
  const [reviewedRowIds, setReviewedRowIds] = useState<Set<number>>(() => new Set());
  const [reviewedOnly, setReviewedOnly] = useState(false);
  const [similarityInputOpen, setSimilarityInputOpen] = useState(false);
  const [similarityDetailId, setSimilarityDetailId] = useState<number | null>(null);
  const [similarityErrors, setSimilarityErrors] = useState<SimilarityErrorMap>({ subject: {}, weights: {} });
  const [similarityMinScore, setSimilarityMinScore] = useState<number | null>(null);
  const [similarityState, dispatchSimilarity] = useReducer(
    similarityReducer,
    initialSimilarityState(),
  );
  const similaritySeqRef = useRef(0);
  const [txView, setTxView] = useState<"list" | "aggregate">("list");
  const [externalFilters, setExternalFilters] = useState<BuiltTxDrillDownFilters | undefined>(undefined);
  const [externalToken, setExternalToken] = useState(0);

  useEffect(() => {
    if (open) setExportError(null);
    if (!open) {
      setAllocation(false);
      setRefOpen(false);
      setDetailId(null);
      setSelectedRowId(null);
      setReviewedRowIds(new Set());
      setReviewedOnly(false);
      setTxView("list");
      setBands(defaultBands());
      setRowOverrides({});
    }
  }, [open, exportParams]);

  useEffect(() => {
    if (reviewedOnly && reviewedRowIds.size === 0) setReviewedOnly(false);
  }, [reviewedOnly, reviewedRowIds]);

  const txQ = useQuery({
    queryKey: ["built-tx-modal-all", exportParams],
    queryFn: () => fetchAllBuiltTransactions(exportParams),
    enabled: open,
  });

  const total = txQ.data?.total ?? 0;
  const items = txQ.data?.items ?? [];
  const truncated = txQ.data?.truncated ?? false;
  const listIdentity = useMemo(
    () => JSON.stringify([exportParams, hashSimilarityRows(items)]),
    [exportParams, items],
  );
  const selectedSimilarityRow = selectedRowId == null ? null : items.find((row) => row.id === selectedRowId) ?? null;
  const similarityDetail = itemById(similarityState.result, similarityDetailId);
  const similarityDetailRow =
    similarityDetailId == null ? null : items.find((row) => row.id === similarityDetailId) ?? null;

  useEffect(() => {
    if (open) {
      similaritySeqRef.current += 1;
      dispatchSimilarity({ type: "listChanged", identity: listIdentity });
      return;
    }
    similaritySeqRef.current += 1;
    dispatchSimilarity({ type: "reset", identity: "" });
    setSimilarityInputOpen(false);
    setSimilarityDetailId(null);
    setSimilarityErrors({ subject: {}, weights: {} });
    setSimilarityMinScore(null);
  }, [open, listIdentity]);

  useEffect(() => {
    if (!onAi2ViewChange) return;
    if (!open || !txQ.data) {
      onAi2ViewChange(null);
      return;
    }
    const current = buildSimilarityRequest(similarityState.draft, [], similarityState.filters, similarityState.weights);
    onAi2ViewChange(buildAi2TransactionView({
      total,
      loaded: items.length,
      truncated,
      currentIds: new Set(items.map((row) => row.id)),
      listIdentity,
      selectedRowId,
      reviewedRowIds,
      reviewedOnly,
      minScore: similarityMinScore,
      similarity: similarityState,
      current: { subject: current.subject, filters: current.filters, weights: current.weights ?? {} },
    }));
  }, [onAi2ViewChange, open, txQ.data, total, items, listIdentity, truncated, selectedRowId, reviewedRowIds, reviewedOnly,
    similarityMinScore, similarityState]);

  useEffect(() => () => onAi2ViewChange?.(null), [onAi2ViewChange]);

  const detailRow: BuiltTransactionRow | null =
    detailId == null ? null : items.find((row) => row.id === detailId) ?? null;

  const patchOverride = (id: number, patch: RowOverride) => {
    setRowOverrides((prev) => {
      const next = { ...prev, [id]: { ...prev[id] } };
      (Object.keys(patch) as (keyof RowOverride)[]).forEach((key) => {
        const value = patch[key];
        if (value == null) delete next[id][key];
        else next[id][key] = value;
      });
      if (Object.keys(next[id]).length === 0) delete next[id];
      return next;
    });
  };

  const handleExport = async () => {
    setExportLoading(true);
    setExportError(null);
    try {
      await downloadBuiltTransactionsCsv(exportParams);
    } catch (err) {
      setExportError(await txExportErrorMessage(err));
    } finally {
      setExportLoading(false);
    }
  };

  const invalidateSimilarityRequest = () => {
    similaritySeqRef.current += 1;
  };

  const handleSimilarityCalculate = async () => {
    const seq = ++similaritySeqRef.current;
    const body = buildSimilarityRequest(
      similarityState.draft,
      items,
      similarityState.filters,
      similarityState.weights,
    );
    const draftErrors = validateSimilarityDraft(similarityState.draft);
    if (Object.keys(draftErrors).length > 0) {
      setSimilarityErrors({ subject: draftErrors, weights: {} });
      return;
    }
    setSimilarityErrors({ subject: {}, weights: {} });
    dispatchSimilarity({ type: "request", seq });
    try {
      const result = await rankSimilarity(body);
      if (seq !== similaritySeqRef.current) return;
      dispatchSimilarity({
        type: "success",
        seq,
        result: { ...result, calculation_snapshot: similaritySnapshot(body) },
      });
      setSimilarityInputOpen(false);
      setSimilarityDetailId(null);
    } catch (error) {
      if (seq !== similaritySeqRef.current) return;
      const mapped = errorMapFromResponse(error);
      setSimilarityErrors(mapped);
      dispatchSimilarity({
        type: "failure",
        seq,
        message: mapped.general ?? "유사도 계산에 실패했습니다. 입력값을 확인하세요.",
      });
    }
  };

  const resetSimilarity = () => {
    invalidateSimilarityRequest();
    dispatchSimilarity({ type: "reset", identity: listIdentity });
    setSimilarityErrors({ subject: {}, weights: {} });
    setSimilarityInputOpen(true);
    setSimilarityDetailId(null);
  };

  return (
    <DraggableModalShell
      open={open}
      onClose={onClose}
      titleId="built-tx-modal-title"
      title="거래 목록"
      subtitle={summary}
      maxWidthClass="max-w-6xl"
      resizable
      defaultWidth={defaultSize.width}
      defaultHeight={defaultSize.height}
      minWidth={480}
      minHeight={360}
      zClassName="z-[100]"
    >
      <div className="h-full min-h-0 space-y-2 flex flex-col">
        {txQ.isLoading && (
          <p className="text-xs text-slate-400 text-center py-6">목록 불러오는 중…</p>
        )}
        {txQ.isError && (
          <p className="text-xs text-red-600 text-center py-6">거래 목록을 불러오지 못했습니다.</p>
        )}
        {txQ.data && (
          <>
            <div className="flex flex-wrap items-start justify-between gap-2 shrink-0">
              <p className="text-[11px] text-slate-500">
                전체 <strong className="text-slate-700">{total.toLocaleString("ko-KR")}</strong>건
                {truncated && (
                  <span className="text-amber-700 ml-1">
                    · 최대 {items.length.toLocaleString("ko-KR")}건만 로드됨
                  </span>
                )}
              </p>
              <div className="flex flex-wrap items-center justify-end gap-1.5">
                <button
                  type="button"
                  disabled={items.length === 0}
                  onClick={() => setSimilarityInputOpen(true)}
                  className={clsx(
                    "shrink-0 rounded border px-2.5 py-1 text-[11px] font-medium whitespace-nowrap",
                    similarityState.result
                      ? "border-indigo-600 bg-indigo-600 text-white"
                      : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50",
                    items.length === 0 && "cursor-not-allowed opacity-50",
                  )}
                >
                  {similarityState.result ? "입력값 수정" : "유사물건 찾기"}
                </button>
                <button
                  type="button"
                  aria-pressed={reviewedOnly}
                  disabled={reviewedRowIds.size === 0}
                  onClick={() => setReviewedOnly((value) => !value)}
                  className={clsx(
                    "shrink-0 px-2.5 py-1 rounded border text-[11px] font-medium whitespace-nowrap",
                    reviewedOnly
                      ? "border-amber-600 bg-amber-600 text-white"
                      : "border-slate-200 text-slate-700 bg-white hover:bg-slate-50",
                    reviewedRowIds.size === 0 && "opacity-50 cursor-not-allowed",
                  )}
                >
                  검토한 것만 보기 · 검토 {reviewedRowIds.size}건
                </button>
                {items.length > 0 && (
                  <span className="inline-flex items-center gap-0.5">
                    <div
                      className="inline-flex rounded-md border border-slate-200 dark:border-slate-600 bg-slate-50 dark:bg-slate-800 p-0.5"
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
                          aria-selected={txView === id}
                          className={clsx(
                            "px-2 py-0.5 text-[11px] rounded transition-colors",
                            txView === id
                              ? "bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-100 shadow-sm font-medium"
                              : "text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200",
                          )}
                          onClick={() => setTxView(id)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                    <AnalysisHelpPanel explain={TRANSACTION_AGGREGATE_HELP} title="거래목록 집계 설명" />
                  </span>
                )}
                <span className="inline-flex items-center gap-0.5">
                  <button
                    type="button"
                    aria-haspopup="dialog"
                    aria-expanded={refOpen}
                    onClick={() => {
                      setDetailId(null);
                      setRefOpen(true);
                    }}
                    className={clsx(
                      "shrink-0 px-2.5 py-1 rounded border text-[11px] font-medium whitespace-nowrap",
                      allocation
                        ? "border-blue-600 bg-blue-600 text-white"
                        : "border-slate-200 text-slate-700 bg-white hover:bg-slate-50",
                    )}
                  >
                    간이 토지 배분단가
                  </button>
                </span>
                <span className="inline-flex items-center gap-0.5">
                  <button
                    type="button"
                    disabled={exportLoading || total === 0}
                    onClick={() => void handleExport()}
                    className="shrink-0 px-2.5 py-1 rounded border border-slate-200 text-[11px] font-medium text-slate-700 bg-white hover:bg-slate-50 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
                  >
                    {exportLoading ? "보내는 중…" : "CSV보내기"}
                  </button>
                  <AnalysisHelpPanel explain={TRANSACTION_CSV_HELP} title="CSV보내기 설명" />
                </span>
              </div>
            </div>
            {allocation && (
              <p className="text-[11px] text-slate-500 leading-4">
                토지 배분단가는 원가 가정에 따라 계산한 참고값입니다. 목록의 원가·내용연수·배분단가를 누르면 거래별로 조정할 수 있습니다. 설명과 원가표는 ‘간이 토지 배분단가’ 버튼에서 다시 확인하세요.
              </p>
            )}
            {exportError && <p className="text-[11px] text-red-600 shrink-0">{exportError}</p>}
            {similarityState.result && (
              <div className="shrink-0 rounded-lg border border-indigo-100 bg-indigo-50/60 px-2.5 py-1.5 text-[11px] text-slate-600 dark:border-indigo-900 dark:bg-indigo-950/30 dark:text-slate-300">
                대상 {similaritySubjectSummary(similarityState.result.calculation_snapshot?.subject ?? {})} ·{" "}
                {similarityState.result.variables_used.length}개 항목 · {similaritySummary(similarityState.result)}
                {similarityState.result.weights_customized && " · 비중 조정됨"}
                {truncated && " · 불러온 5,000건 안에서 계산했습니다"}
                {similarityFilterSummary(similarityState.result).map((text) => (
                  <span key={text} className="ml-2">{text}</span>
                ))}
                <label className="ml-2 inline-flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={similarityMinScore != null}
                    onChange={(event) => setSimilarityMinScore(event.target.checked ? 60 : null)}
                  />
                  <span>○점 이상만</span>
                  {similarityMinScore != null && (
                    <input
                      type="number"
                      min={0}
                      max={100}
                      value={similarityMinScore}
                      onChange={(event) => setSimilarityMinScore(Math.max(0, Math.min(100, Number(event.target.value) || 0)))}
                      className="w-10 rounded border border-indigo-200 bg-white px-1 text-[10px] dark:bg-slate-900"
                      aria-label="점수 하한"
                    />
                  )}
                </label>
                <span className="ml-2 inline-flex gap-1">
                  <button type="button" className="text-indigo-700 underline dark:text-indigo-300" onClick={() => setSimilarityInputOpen(true)}>입력값 수정</button>
                  <button
                    type="button"
                    className="text-slate-500 underline dark:text-slate-400"
                    onClick={() => {
                      dispatchSimilarity({ type: "clearResult" });
                      setSimilarityDetailId(null);
                    }}
                  >
                    검색 해제
                  </button>
                </span>
              </div>
            )}
            {similarityState.staleMessage && (
              <p className="shrink-0 text-[11px] text-amber-700">
                {similarityState.staleMessage}
                <button type="button" className="ml-1 underline" onClick={() => setSimilarityInputOpen(true)}>다시 계산</button>
              </p>
            )}
            {similarityState.error && <p className="shrink-0 text-[11px] text-red-600">{similarityState.error}</p>}
            {items.length > 0 ? (
              <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
                {txView === "aggregate" ? (
                  <BuiltTransactionAggregate
                    items={items}
                    total={total}
                    truncated={truncated}
                    showStructure
                    showAsset={isUnifiedAsset(assetType)}
                    useLabel={isOnlyDetached(assetType) ? "주택유형" : "건축물용도"}
                    allocation={allocation}
                    bands={bands}
                    rowOverrides={rowOverrides}
                    onDrillDown={(filters) => {
                      setExternalFilters(filters);
                      setExternalToken((token) => token + 1);
                      setTxView("list");
                    }}
                  />
                ) : (
                  <BuiltTransactionTable
                    items={items}
                    assetType={assetType}
                    truncated={truncated}
                    allocation={allocation}
                    bands={bands}
                    rowOverrides={rowOverrides}
                    onOpenAllocation={setDetailId}
                    activeRowId={detailId}
                    selectedRowId={selectedRowId}
                    onSelectRow={(id) => setSelectedRowId((current) => nextSelectedTransactionId(current, id))}
                    reviewedRowIds={reviewedRowIds}
                    onToggleReviewed={(id) => setReviewedRowIds((current) => toggleTransactionReview(current, id))}
                    reviewedOnly={reviewedOnly}
                    similarityResult={similarityState.result}
                    similarityActive={Boolean(similarityState.result)}
                    similarityMinScore={similarityMinScore}
                    onOpenSimilarity={(id) => setSimilarityDetailId(id)}
                    externalSelectFilters={externalFilters}
                    externalFilterToken={externalToken}
                  />
                )}
              </div>
            ) : (
              <p className="text-xs text-slate-400 text-center py-6">조건에 맞는 거래가 없습니다.</p>
            )}
          </>
        )}
      </div>
      <AllocationReferenceDialog
        open={refOpen}
        bands={bands}
        items={items}
        onConfirm={(nextBands, showAllocation) => {
          setBands(nextBands);
          setAllocation(showAllocation);
          if (showAllocation) setTxView("list");
          setRefOpen(false);
        }}
        onClose={() => setRefOpen(false)}
      />
      <AllocationDetailDialog
        row={detailRow}
        bands={bands}
        override={detailId == null ? undefined : rowOverrides[detailId]}
        onOverride={patchOverride}
        onClear={(id) => {
          setRowOverrides((prev) => {
            const next = { ...prev };
            delete next[id];
            return next;
          });
        }}
        onClose={() => setDetailId(null)}
      />
      <SimilarityInputDialog
        open={similarityInputOpen}
        draft={similarityState.draft}
        filters={similarityState.filters}
        weights={similarityState.weights}
        errors={similarityErrors}
        items={items}
        selectedRow={selectedSimilarityRow}
        calculating={similarityState.status === "calculating"}
        truncated={truncated}
        onDraftChange={(key, value) => {
          invalidateSimilarityRequest();
          dispatchSimilarity({ type: "draft", key, value });
          setSimilarityErrors({ subject: {}, weights: {} });
        }}
        onFilterChange={(key, value) => {
          invalidateSimilarityRequest();
          dispatchSimilarity({ type: "filter", key, value });
          setSimilarityErrors({ subject: {}, weights: {} });
        }}
        onWeightChange={(key, value) => {
          invalidateSimilarityRequest();
          dispatchSimilarity({ type: "weight", key, value });
          setSimilarityErrors({ subject: {}, weights: {} });
        }}
        onFillSelected={() => {
          if (!selectedSimilarityRow) return;
          invalidateSimilarityRequest();
          const filled = fillDraftFromRow(selectedSimilarityRow);
          (Object.keys(filled) as (keyof typeof filled)[]).forEach((key) => {
            dispatchSimilarity({ type: "draft", key, value: filled[key] });
          });
          setSimilarityErrors({ subject: {}, weights: {} });
        }}
        onCalculate={() => void handleSimilarityCalculate()}
        onResetWeights={() => {
          invalidateSimilarityRequest();
          (Object.keys(similarityState.weights) as (keyof typeof similarityState.weights)[]).forEach((key) => {
            dispatchSimilarity({ type: "weight", key, value: 1 });
          });
        }}
        onReset={resetSimilarity}
        onClose={() => setSimilarityInputOpen(false)}
      />
      {similarityDetail && similarityDetailRow && similarityState.result && (
        <SimilarityPopover
          row={similarityDetailRow}
          item={similarityDetail}
          response={similarityState.result}
          onClose={() => setSimilarityDetailId(null)}
        />
      )}
    </DraggableModalShell>
  );
}
