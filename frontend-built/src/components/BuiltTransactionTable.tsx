import { useEffect, useMemo, useRef, useState } from "react";
import clsx from "clsx";
import type { AssetType, BuiltTransactionRow, SimilarityResponse } from "../types";
import { isOnlyDetached, isUnifiedAsset } from "../utils/assetTypes";
import {
  APPROVE_YEAR_MARK,
  builtTxAdminCols,
  builtTxDisplayedYear,
  builtTxHasRecoveredLot,
  builtTxLotDisplay,
  builtTxLotMatches,
  builtTxSortValue,
  formatBuiltTxCell,
  formatBuiltTxStructure,
  formatBuiltTxContractDate,
  type BuiltTxSortDir,
  type BuiltTxSortKey,
} from "../utils/builtTxDisplay";
import AnalysisHelpPanel from "./AnalysisHelpPanel";
import { AllocationCells } from "./AllocationUi";
import { assessedPriceYearInfo, TRANSACTION_ZONE_HELP, TRANSACTION_ASSESSED_PRICE_HELP } from "../utils/builtTransactionHelp";
import {
  allocationSortValue,
  type BandMap,
  type RowOverride,
} from "../utils/allocationCost";
import { filterReviewedTransactions } from "../utils/transactionReviewState";
import { resultOrder } from "../utils/similarity";

const PAGE_SIZE = 25;

type ColFilterType = "select" | "text" | "sort-only";
type TableSortKey = BuiltTxSortKey | "similarity";

interface ColDef {
  key: BuiltTxSortKey;
  label: string;
  align?: "left" | "right";
  filterType: ColFilterType;
  textPlaceholder?: string;
}

const ASSET_LABELS: Record<string, string> = {
  commercial: "상업",
  factory: "공장",
  detached: "단독",
};

function buildCols(assetType: AssetType, allocation: boolean): ColDef[] {
  const cols: ColDef[] = [
    { key: "contract_date", label: "계약일", filterType: "select" },
    { key: "sigungu", label: "시군구", filterType: "select" },
    { key: "gu_eup", label: "구·읍", filterType: "select" },
    { key: "dong_ri", label: "읍·면·동", filterType: "select" },
    { key: "ri", label: "리", filterType: "select" },
    { key: "lot", label: "지번", filterType: "text", textPlaceholder: "검색" },
    { key: "share", label: "지분", filterType: "select" },
    { key: "deal_type", label: "거래유형", filterType: "select" },
    { key: "road_name", label: "도로명", filterType: "text", textPlaceholder: "검색" },
  ];
  if (!allocation) {
    cols.splice(1, 0, { key: "sido", label: "시도", filterType: "select" });
  }
  if (isUnifiedAsset(assetType)) {
    cols.unshift({ key: "asset_type", label: "유형", filterType: "select" });
  }
  cols.push({ key: "zone_type", label: "용도지역", filterType: "select" });
  cols.push({
    key: "building_use",
    label: isOnlyDetached(assetType) ? "주택유형" : "건축물용도",
    filterType: "select",
  });
  cols.push({ key: "structure_group", label: "구조", filterType: "select" });
  cols.push({ key: "assessed_land_price", label: "공시지가", filterType: "sort-only" });
  cols.push(
    { key: "price", label: "금액(만)", align: "right", filterType: "sort-only" },
    { key: "gross_area", label: "연면적", align: "right", filterType: "sort-only" },
    { key: "land_area", label: "대지", align: "right", filterType: "sort-only" },
    { key: "building_year", label: "건축연도", align: "right", filterType: "sort-only" },
    { key: "road_width", label: "도로조건", filterType: "select" },
  );
  if (allocation) {
    cols.push(
      { key: "alloc_cost", label: "신축원가", align: "right", filterType: "sort-only" },
      { key: "alloc_life", label: "내용연수", align: "right", filterType: "sort-only" },
      { key: "alloc_land", label: "토지 배분단가", align: "right", filterType: "sort-only" },
    );
  }
  return cols;
}

function getSelectDisplayValue(r: BuiltTransactionRow, key: BuiltTxSortKey): string {
  if (key === "structure_group") return formatBuiltTxStructure(r.structure_group);
  if (key === "contract_date") return formatBuiltTxContractDate(r);
  const v = builtTxSortValue(r, key);
  if (v == null || v === "") return "—";
  return String(v);
}

function compareValues(
  a: string | number | null,
  b: string | number | null,
  dir: BuiltTxSortDir,
): number {
  const mul = dir === "asc" ? 1 : -1;
  if (a == null && b == null) return 0;
  if (a == null) return 1 * mul;
  if (b == null) return -1 * mul;
  if (typeof a === "number" && typeof b === "number") return (a - b) * mul;
  return String(a).localeCompare(String(b), "ko", { numeric: true, sensitivity: "base" }) * mul;
}

function fmtNum(n?: number | null, digits = 0) {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toLocaleString("ko-KR", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

interface DropdownPanelProps {
  colKey: BuiltTxSortKey;
  allValues: string[];
  included: Set<string> | undefined;
  onApply: (next: Set<string> | undefined) => void;
  onClose: () => void;
  containerRef: React.RefObject<HTMLDivElement | null>;
}

function DropdownPanel({
  colKey,
  allValues,
  included,
  onApply,
  onClose,
  containerRef,
}: DropdownPanelProps) {
  const [search, setSearch] = useState("");
  const [draft, setDraft] = useState<Set<string> | undefined>(() =>
    included === undefined ? undefined : new Set(included),
  );
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    searchRef.current?.focus();
  }, []);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        onClose();
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [containerRef, onClose]);

  const q = search.trim().toLowerCase();
  const filtered = q ? allValues.filter((v) => v.toLowerCase().includes(q)) : allValues;
  const isAllSelected = draft === undefined;

  const isChecked = (val: string) => {
    if (draft === undefined) return true;
    if (draft.size === 0) return false;
    return draft.has(val);
  };

  const toggleVal = (val: string) => {
    setDraft((cur) => {
      let next: Set<string>;
      if (cur === undefined) {
        next = new Set(allValues.filter((v) => v !== val));
      } else {
        next = new Set(cur);
        if (next.has(val)) next.delete(val);
        else next.add(val);
      }
      return next.size >= allValues.length ? undefined : next;
    });
  };

  const toggleAll = () => {
    setDraft((cur) => (cur === undefined ? new Set<string>() : undefined));
  };

  return (
    <div
      className="absolute z-50 top-full left-0 mt-0.5 w-44 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-600 rounded-lg shadow-lg text-[11px] overflow-hidden"
      onMouseDown={(e) => e.stopPropagation()}
    >
      <div className="px-2 pt-2 pb-1 border-b border-slate-100 dark:border-slate-700">
        <input
          ref={searchRef}
          type="search"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="값 검색…"
          className="w-full px-1.5 py-1 border border-slate-200 dark:border-slate-600 rounded text-[10px] text-slate-700 dark:text-slate-200 placeholder:text-slate-400 bg-white dark:bg-slate-900"
        />
      </div>
      <div className="px-2 py-1 border-b border-slate-100 dark:border-slate-700">
        <label className="flex items-center gap-1.5 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-700/50 rounded px-0.5 py-0.5">
          <input
            type="checkbox"
            checked={isAllSelected}
            onChange={toggleAll}
            className="accent-blue-600 w-3 h-3"
          />
          <span className="font-semibold text-slate-700 dark:text-slate-200">전체 선택</span>
          <span className="text-slate-400 ml-auto text-[9px]">
            {isAllSelected ? "클릭시 해제" : "클릭시 전체선택"}
          </span>
        </label>
      </div>
      <div className="max-h-52 overflow-y-auto">
        {filtered.length === 0 ? (
          <p className="text-center text-slate-400 py-3">결과 없음</p>
        ) : (
          filtered.map((val) => (
            <label
              key={`${colKey}-${val}`}
              className="flex items-center gap-1.5 px-2 py-1 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-700/50"
            >
              <input
                type="checkbox"
                checked={isChecked(val)}
                onChange={() => toggleVal(val)}
                className="accent-blue-600 w-3 h-3 shrink-0"
              />
              <span className="truncate text-slate-800 dark:text-slate-100">{val}</span>
            </label>
          ))
        )}
      </div>
      <div className="px-2 py-1.5 border-t border-slate-100 dark:border-slate-700 flex justify-end gap-1">
        <button
          type="button"
          onClick={onClose}
          className="text-[10px] px-2 py-0.5 rounded border border-slate-200 dark:border-slate-600 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700"
        >
          취소
        </button>
        <button
          type="button"
          onClick={() => {
            onApply(draft === undefined ? undefined : new Set(draft));
            onClose();
          }}
          className="text-[10px] px-2 py-0.5 rounded bg-blue-600 text-white hover:bg-blue-700"
        >
          확인
        </button>
      </div>
    </div>
  );
}

export default function BuiltTransactionTable({
  items,
  assetType,
  truncated,
  allocation = false,
  bands,
  rowOverrides,
  onOpenAllocation,
  activeRowId = null,
  selectedRowId = null,
  onSelectRow,
  reviewedRowIds = new Set<number>(),
  onToggleReviewed,
  reviewedOnly = false,
  similarityResult = null,
  similarityActive = false,
  similarityMinScore = null,
  onOpenSimilarity,
  externalSelectFilters,
  externalFilterToken = 0,
}: {
  items: BuiltTransactionRow[];
  assetType: AssetType;
  truncated?: boolean;
  allocation?: boolean;
  bands?: BandMap;
  rowOverrides?: Record<number, RowOverride>;
  onOpenAllocation?: (id: number) => void;
  activeRowId?: number | null;
  selectedRowId?: number | null;
  onSelectRow?: (id: number) => void;
  reviewedRowIds?: ReadonlySet<number>;
  onToggleReviewed?: (id: number) => void;
  reviewedOnly?: boolean;
  similarityResult?: SimilarityResponse | null;
  similarityActive?: boolean;
  similarityMinScore?: number | null;
  onOpenSimilarity?: (id: number) => void;
  externalSelectFilters?: Partial<Record<BuiltTxSortKey, Set<string>>>;
  /** 값이 바뀌면 externalSelectFilters를 목록 필터에 적용한다. */
  externalFilterToken?: number;
}) {
  const COLS = useMemo(() => buildCols(assetType, allocation), [assetType, allocation]);
  const SELECT_COLS = useMemo(() => COLS.filter((c) => c.filterType === "select"), [COLS]);
  const TEXT_COLS = useMemo(() => COLS.filter((c) => c.filterType === "text"), [COLS]);

  const [selectFilters, setSelectFilters] = useState<Partial<Record<BuiltTxSortKey, Set<string>>>>({});
  const [textFilters, setTextFilters] = useState<Partial<Record<BuiltTxSortKey, string>>>({});
  const [sortKey, setSortKey] = useState<TableSortKey>("contract_date");
  const [sortDir, setSortDir] = useState<BuiltTxSortDir>("desc");
  const previousSort = useRef<{ key: BuiltTxSortKey; dir: BuiltTxSortDir } | null>(null);
  const wasSimilarityActive = useRef(false);
  const [page, setPage] = useState(1);
  const [openFilterCol, setOpenFilterCol] = useState<BuiltTxSortKey | null>(null);
  const dropdownContainerRefs = useRef<Partial<Record<BuiltTxSortKey, HTMLDivElement | null>>>({});

  useEffect(() => {
    setSelectFilters({});
    setTextFilters({});
    setPage(1);
    setSortKey("contract_date");
    setSortDir("desc");
  }, [items, assetType]);

  useEffect(() => {
    if (similarityActive && !wasSimilarityActive.current) {
      if (sortKey !== "similarity") previousSort.current = { key: sortKey, dir: sortDir };
      setSortKey("similarity");
      setSortDir("asc");
      setPage(1);
    } else if (!similarityActive && wasSimilarityActive.current && sortKey === "similarity") {
      const restored = previousSort.current ?? { key: "contract_date", dir: "desc" };
      setSortKey(restored.key);
      setSortDir(restored.dir);
      setPage(1);
    }
    wasSimilarityActive.current = similarityActive;
  }, [similarityActive]);

  useEffect(() => {
    if (!externalFilterToken) return;
    setSelectFilters(
      externalSelectFilters
        ? Object.fromEntries(Object.entries(externalSelectFilters).map(([key, value]) => [key, new Set(value)]))
        : {},
    );
    setTextFilters({});
    setPage(1);
    setOpenFilterCol(null);
  }, [externalFilterToken, externalSelectFilters]);

  useEffect(() => {
    if (!openFilterCol) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpenFilterCol(null);
      }
    };
    window.addEventListener("keydown", handler, true);
    return () => window.removeEventListener("keydown", handler, true);
  }, [openFilterCol]);

  const distinctValues = useMemo(() => {
    const result: Partial<Record<BuiltTxSortKey, string[]>> = {};
    for (const col of SELECT_COLS) {
      const vals = new Set<string>();
      for (const item of items) {
        vals.add(getSelectDisplayValue(item, col.key));
      }
      result[col.key] = [...vals].sort((a, b) =>
        a.localeCompare(b, "ko", { numeric: true }),
      );
    }
    return result;
  }, [items, SELECT_COLS]);

  const activeFilterCount =
    Object.values(selectFilters).filter((s) => s !== undefined).length +
    Object.values(textFilters).filter((v) => v?.trim()).length;

  const similarityOrder = useMemo(() => resultOrder(similarityResult), [similarityResult]);
  const processed = useMemo(() => {
    let rows = filterReviewedTransactions(items, reviewedRowIds, reviewedOnly);

    if (similarityActive && similarityMinScore != null) {
      rows = rows.filter((row) => {
        const item = similarityResult?.items.find((candidate) => candidate.id === row.id);
        return item?.group === "normal" && item.similarity != null && item.similarity >= similarityMinScore;
      });
    }

    for (const col of SELECT_COLS) {
      const sel = selectFilters[col.key];
      if (sel === undefined) continue;
      if (sel.size === 0) {
        rows = [];
        break;
      }
      rows = rows.filter((r) => sel.has(getSelectDisplayValue(r, col.key)));
    }

    for (const col of TEXT_COLS) {
      const q = textFilters[col.key]?.trim().toLowerCase();
      if (!q) continue;
      rows = rows.filter((r) => {
        if (col.key === "lot") {
          return builtTxLotMatches(r, q);
        }
        const v = builtTxSortValue(r, col.key);
        return v != null && String(v).toLowerCase().includes(q);
      });
    }

    const sortOf = (row: BuiltTransactionRow) => {
      if (
        bands &&
        (sortKey === "alloc_cost" || sortKey === "alloc_life" || sortKey === "alloc_land")
      ) {
        return allocationSortValue(row, bands, rowOverrides?.[row.id], sortKey);
      }
      if (sortKey === "similarity") return similarityOrder.get(row.id) ?? Number.MAX_SAFE_INTEGER;
      return builtTxSortValue(row, sortKey);
    };
    rows.sort((a, b) => compareValues(sortOf(a), sortOf(b), sortDir));
    return rows;
  }, [
    items,
    reviewedRowIds,
    reviewedOnly,
    SELECT_COLS,
    TEXT_COLS,
    selectFilters,
    textFilters,
    sortKey,
    sortDir,
    bands,
    rowOverrides,
    similarityOrder,
    similarityActive,
    similarityMinScore,
  ]);

  const totalPages = Math.max(1, Math.ceil(processed.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const offset = (safePage - 1) * PAGE_SIZE;
  const pageRows = processed.slice(offset, offset + PAGE_SIZE);

  const handleSort = (key: TableSortKey) => {
    setPage(1);
    if (key === "similarity") {
      if (sortKey === "similarity") {
        const restored = previousSort.current ?? { key: "contract_date", dir: "desc" };
        setSortKey(restored.key);
        setSortDir(restored.dir);
      } else {
        previousSort.current = { key: sortKey as BuiltTxSortKey, dir: sortDir };
        setSortKey("similarity");
        setSortDir("asc");
      }
      return;
    }
    if (sortKey === key) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir(
        key === "contract_date" ||
          key === "price" ||
          key === "gross_area" ||
          key === "land_area" ||
          key === "alloc_cost" ||
          key === "alloc_land"
          ? "desc"
          : "asc",
      );
    }
  };

  const applySelectFilter = (key: BuiltTxSortKey, next: Set<string> | undefined) => {
    setPage(1);
    setSelectFilters((prev) => {
      const copy = { ...prev };
      if (next === undefined) delete copy[key];
      else copy[key] = next;
      return copy;
    });
  };

  const clearFilters = () => {
    setSelectFilters({});
    setTextFilters({});
    setPage(1);
  };

  const isFilterActive = (key: BuiltTxSortKey) => {
    const col = COLS.find((c) => c.key === key);
    if (col?.filterType === "select") {
      return selectFilters[key] !== undefined;
    }
    return Boolean(textFilters[key]?.trim());
  };

  const selectFilterLabel = (key: BuiltTxSortKey) => {
    const sel = selectFilters[key];
    if (sel === undefined) return "전체";
    if (sel.size === 0) return "선택 없음";
    return `${sel.size}개 선택`;
  };

  const showAssetCol = isUnifiedAsset(assetType);
  const hasRecoveredLot = builtTxHasRecoveredLot(pageRows);

  return (
    <div className="space-y-2 flex flex-col flex-1 min-h-0">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-2 py-1.5 rounded-lg bg-slate-50 dark:bg-slate-800/50 border border-slate-100 dark:border-slate-700 text-[11px]">
        <span className="text-slate-500 dark:text-slate-400">
          로드 <strong className="text-slate-700 dark:text-slate-200">{items.length.toLocaleString("ko-KR")}</strong>건
        </span>
        {activeFilterCount > 0 && (
          <>
            <span className="text-indigo-700 dark:text-indigo-400">
              필터 결과 <strong>{processed.length.toLocaleString("ko-KR")}</strong>건
            </span>
            <button
              type="button"
              onClick={clearFilters}
              className="ml-auto px-2 py-0.5 rounded border border-slate-200 dark:border-slate-600 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-700 text-[10px]"
            >
              필터 초기화 ({activeFilterCount})
            </button>
          </>
        )}
        {processed.length === 0 && activeFilterCount > 0 && (
          <span className="text-amber-700 dark:text-amber-400 font-medium">
            표시할 거래 없음 — 필터를 조정하거나 초기화하세요
          </span>
        )}
        {activeFilterCount === 0 && processed.length > 0 && (
          <span className="text-slate-400 ml-auto text-[10px]">▾ 열 제목 아래 필터를 사용하세요</span>
        )}
        {truncated && (
          <span className="text-amber-700 dark:text-amber-400 text-[10px]">
            · 상한 초과 — 로드된 건에만 필터 적용
          </span>
        )}
      </div>

      <div className="modal-table-wrap flex-1 min-h-[280px] overflow-x-auto overflow-y-auto rounded-lg border border-slate-100 dark:border-slate-700">
        <table className={clsx("w-full text-[11px] border-collapse modal-inner-table", allocation ? "min-w-[1280px]" : "min-w-[1100px]")}>
          <thead className="sticky top-0 z-10">
            <tr className="bg-slate-50 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
              <th className="border px-1 py-1 font-medium text-center w-10 min-w-10">
                검토
              </th>
              {similarityActive && (
                <th className="border px-1.5 py-1 font-medium text-left min-w-[6.5rem]">
                  <button
                    type="button"
                    onClick={() => handleSort("similarity")}
                    className="flex w-full items-center gap-0.5 hover:text-slate-900 dark:hover:text-slate-100"
                    title="유사도순 정렬"
                  >
                    <span>유사도</span>
                    {sortKey === "similarity" && (
                      <span className="text-[9px] text-indigo-600" aria-hidden>
                        {sortDir === "asc" ? "▲" : "▼"}
                      </span>
                    )}
                  </button>
                </th>
              )}
              {COLS.map((col) => {
                const filterOn = isFilterActive(col.key);
                return (
                  <th
                    key={col.key}
                    style={
                      col.key === "lot"
                        ? { width: "5.5rem", maxWidth: "5.5rem", paddingLeft: "0.25rem", paddingRight: "0.25rem" }
                        : col.key === "road_name"
                          ? { width: "6.5rem", maxWidth: "6.5rem", minWidth: "6.5rem" }
                          : col.key === "assessed_land_price"
                            ? { width: "8.5rem", maxWidth: "8.5rem", minWidth: "8.5rem" }
                            : undefined
                    }
                    className={clsx(
                      "border px-1.5 py-1 font-medium align-top",
                      col.align === "right" ? "text-right" : "text-left",
                    )}
                  >
                    <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => handleSort(col.key)}
                      className={clsx(
                        "flex items-center gap-0.5 w-full hover:text-slate-900 dark:hover:text-slate-100",
                        col.align === "right" ? "justify-end" : "justify-start",
                      )}
                      title={
                        col.key === "alloc_cost"
                          ? "만원/㎡. 클릭하면 정렬"
                          : col.key === "alloc_life"
                            ? "년. 클릭하면 정렬"
                            : col.key === "alloc_land"
                              ? "만원/㎡. 낮은 단가부터 높은 단가. 클릭하면 정렬"
                              : "클릭: 정렬"
                      }
                    >
                      <span>{col.label}</span>
                      {sortKey === col.key && (
                        <span className="text-[9px] text-indigo-600" aria-hidden>
                          {sortDir === "asc" ? "▲" : "▼"}
                        </span>
                      )}
                    </button>
                    {col.key === "zone_type" && <AnalysisHelpPanel explain={TRANSACTION_ZONE_HELP} />}
                    {col.key === "assessed_land_price" && <AnalysisHelpPanel explain={TRANSACTION_ASSESSED_PRICE_HELP} />}
                    </div>

                    {col.filterType === "select" && (
                      <div
                        className="relative mt-0.5"
                        ref={(el) => {
                          dropdownContainerRefs.current[col.key] = el;
                        }}
                      >
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setOpenFilterCol((prev) => (prev === col.key ? null : col.key));
                          }}
                          className={clsx(
                            "w-full flex items-center justify-between px-1.5 py-0.5 rounded border text-[10px] font-normal transition-colors",
                            selectFilters[col.key] !== undefined && selectFilters[col.key]!.size === 0
                              ? "border-amber-400 bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300"
                              : filterOn
                                ? "border-blue-400 bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300"
                                : "border-slate-200 dark:border-slate-600 bg-white dark:bg-slate-900 text-slate-500 hover:border-slate-300",
                          )}
                        >
                          <span>{selectFilterLabel(col.key)}</span>
                          <span aria-hidden>▾</span>
                        </button>
                        {openFilterCol === col.key && (
                          <DropdownPanel
                            colKey={col.key}
                            allValues={distinctValues[col.key] ?? []}
                            included={selectFilters[col.key]}
                            onApply={(next) => applySelectFilter(col.key, next)}
                            onClose={() => setOpenFilterCol(null)}
                            containerRef={{
                              current: dropdownContainerRefs.current[col.key] ?? null,
                            }}
                          />
                        )}
                      </div>
                    )}

                    {col.filterType === "text" && (
                      <input
                        type="search"
                        value={textFilters[col.key] ?? ""}
                        onChange={(e) => {
                          setPage(1);
                          setTextFilters((prev) => {
                            const next = { ...prev };
                            if (!e.target.value.trim()) delete next[col.key];
                            else next[col.key] = e.target.value;
                            return next;
                          });
                        }}
                        placeholder={col.textPlaceholder ?? "검색"}
                        className={clsx(
                          "mt-0.5 w-full min-w-0 px-1 py-0.5 text-[10px] font-normal border rounded bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 placeholder:text-slate-400",
                          col.key === "lot" && "max-w-[1.75rem]",
                          textFilters[col.key]?.trim()
                            ? "border-blue-400"
                            : "border-slate-200 dark:border-slate-600",
                        )}
                        onClick={(e) => e.stopPropagation()}
                      />
                    )}

                    {col.filterType === "sort-only" && (
                      <div
                        className={clsx(
                          "mt-0.5 flex gap-0.5",
                          col.align === "right" ? "justify-end" : "justify-start",
                        )}
                      >
                        <button
                          type="button"
                          onClick={() => {
                            setSortKey(col.key);
                            setSortDir("asc");
                            setPage(1);
                          }}
                          className={clsx(
                            "px-1 py-0.5 text-[9px] rounded border transition-colors",
                            sortKey === col.key && sortDir === "asc"
                              ? "border-blue-400 bg-blue-50 dark:bg-blue-950/40 text-blue-700 font-semibold"
                              : "border-slate-200 dark:border-slate-600 text-slate-400 hover:border-slate-300",
                          )}
                          title="오름차순"
                        >
                          ↑
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setSortKey(col.key);
                            setSortDir("desc");
                            setPage(1);
                          }}
                          className={clsx(
                            "px-1 py-0.5 text-[9px] rounded border transition-colors",
                            sortKey === col.key && sortDir === "desc"
                              ? "border-blue-400 bg-blue-50 dark:bg-blue-950/40 text-blue-700 font-semibold"
                              : "border-slate-200 dark:border-slate-600 text-slate-400 hover:border-slate-300",
                          )}
                          title="내림차순"
                        >
                          ↓
                        </button>
                      </div>
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {pageRows.length === 0 ? (
              <tr>
                <td
                  colSpan={COLS.length + 1 + (similarityActive ? 1 : 0)}
                  className="border px-2 py-6 text-center text-slate-400 align-top h-40"
                >
                  {activeFilterCount > 0
                    ? "필터 조건에 맞는 거래가 없습니다."
                    : "조건에 맞는 거래가 없습니다."}
                </td>
              </tr>
            ) : (
              pageRows.map((r) => {
                const admin = builtTxAdminCols(r);
                const shownYear = builtTxDisplayedYear(r);
                const priceYearInfo = assessedPriceYearInfo(r);
                return (
                  <tr
                    key={r.id}
                    tabIndex={onSelectRow ? 0 : undefined}
                    aria-selected={selectedRowId === r.id}
                    onClick={(e) => {
                      const target = e.target as HTMLElement;
                      if (target.closest("button,a,input,select,textarea,[role='button']")) return;
                      onSelectRow?.(r.id);
                    }}
                    onKeyDown={(e) => {
                      if ((e.key === "Enter" || e.key === " ") && onSelectRow) {
                        e.preventDefault();
                        onSelectRow(r.id);
                      }
                    }}
                    className={clsx(
                      "hover:bg-slate-50/50 dark:hover:bg-slate-800/40 cursor-pointer",
                      r.id === selectedRowId
                        ? "bg-indigo-200/90 hover:bg-indigo-200/90 dark:bg-indigo-800/60 dark:hover:bg-indigo-800/60"
                        : r.id === activeRowId
                          ? "bg-sky-200/90 hover:bg-sky-200/90 dark:bg-sky-800/60 dark:hover:bg-sky-800/60"
                          : reviewedRowIds.has(r.id) &&
                            "bg-amber-50/90 hover:bg-amber-100/80 dark:bg-amber-950/30 dark:hover:bg-amber-950/50",
                    )}
                  >
                    <td className="border px-1 py-1 text-center">
                      <input
                        type="checkbox"
                        checked={reviewedRowIds.has(r.id)}
                        onChange={() => onToggleReviewed?.(r.id)}
                        onClick={(e) => e.stopPropagation()}
                        aria-label={`거래 ${r.id} 검토함 ${reviewedRowIds.has(r.id) ? "해제" : "추가"}`}
                        className="accent-amber-600 w-3 h-3"
                      />
                    </td>
                    {similarityActive && (() => {
                      const similarity = similarityResult?.items.find((item) => item.id === r.id);
                      const label =
                        similarity?.group === "excluded"
                          ? `조건 밖: ${similarity.reasons.join(", ")}`
                          : similarity?.group === "low_coverage"
                            ? `정보 부족 ${Math.round((similarity.coverage ?? 0) * 100)}%`
                            : similarity?.similarity == null
                              ? "점수 없음"
                              : `${similarity.similarity}점`;
                      return (
                        <td
                          key={`similarity-${r.id}`}
                          className={clsx(
                            "border px-1.5 py-1 whitespace-nowrap",
                            similarity?.group === "normal" &&
                              (similarity.similarity ?? 0) >= 80 &&
                              "bg-emerald-100 text-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-300",
                            similarity?.group === "normal" &&
                              (similarity.similarity ?? 0) >= 60 &&
                              (similarity.similarity ?? 0) < 80 &&
                              "bg-amber-100 text-amber-800 dark:bg-amber-950/50 dark:text-amber-300",
                            similarity?.group === "normal" &&
                              (similarity.similarity ?? 0) < 60 &&
                              "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
                            (similarity?.group === "low_coverage" || similarity?.group === "excluded") &&
                              "bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400",
                          )}
                        >
                          <button
                            type="button"
                            onClick={(event) => {
                              event.stopPropagation();
                              if (similarity) onOpenSimilarity?.(r.id);
                            }}
                            className="w-full text-left hover:underline"
                            aria-label={`거래 ${r.id} ${label} 상세`}
                          >
                            {label}
                          </button>
                        </td>
                      );
                    })()}
                    {showAssetCol && (
                      <td className="border px-2 py-1 whitespace-nowrap">
                        {ASSET_LABELS[r.asset_type] ?? r.asset_type}
                      </td>
                    )}
                    <td className="border px-2 py-1 tabular-nums whitespace-nowrap">
                      {formatBuiltTxContractDate(r)}
                    </td>
                    {!allocation && (
                      <td className="border px-2 py-1 max-w-[72px] truncate" title={admin.sido ?? undefined}>
                        {formatBuiltTxCell(admin.sido)}
                      </td>
                    )}
                    <td className="border px-2 py-1 max-w-[88px] truncate" title={admin.sigungu ?? undefined}>
                      {formatBuiltTxCell(admin.sigungu)}
                    </td>
                    <td className="border px-2 py-1 max-w-[88px] truncate" title={admin.gu_eup ?? undefined}>
                      {formatBuiltTxCell(admin.gu_eup)}
                    </td>
                    <td className="border px-2 py-1 max-w-[88px] truncate" title={admin.dong_ri ?? undefined}>
                      {formatBuiltTxCell(admin.dong_ri)}
                    </td>
                    <td className="border px-2 py-1 max-w-[88px] truncate" title={admin.ri ?? undefined}>
                      {formatBuiltTxCell(admin.ri)}
                    </td>
                    <td className="border px-1 py-1 w-[5.5rem] max-w-[5.5rem]">
                      {(() => {
                        const lot = builtTxLotDisplay(r);
                        return (
                          <span
                            className={clsx("block max-w-[5rem] truncate", lot.recovered && "cursor-help")}
                            title={lot.title}
                          >
                            {formatBuiltTxCell(lot.text)}
                            {lot.recovered && (
                              <sup
                                data-lot-recovered
                                aria-label="추정"
                                className={clsx(
                                  "ml-0.5 text-slate-600",
                                  r.id === selectedRowId ? "dark:!text-slate-300" : "dark:text-slate-400",
                                )}
                              >
                                추
                              </sup>
                            )}
                          </span>
                        );
                      })()}
                    </td>
                    <td className="border px-2 py-1 whitespace-nowrap">
                      {r.is_partial_ownership ? "지분" : "—"}
                    </td>
                    <td className="border px-2 py-1 whitespace-nowrap">
                      {r.deal_type?.trim() || "—"}
                    </td>
                    <td className="border px-2 py-1 w-[6.5rem] max-w-[6.5rem] truncate" title={r.road_name ?? undefined}>
                      {formatBuiltTxCell(r.road_name)}
                    </td>
                    <td className="border px-2 py-1 whitespace-nowrap">
                      <span title={r.zone_source === "title" ? "용도지역 출처: 계약연도 토지대장 보강 자료" : r.zone_source === "ledger" ? "용도지역 출처: 실거래 자료" : undefined}>
                        {formatBuiltTxCell(r.zone_type)}
                      </span>
                      {r.zone_source === "title" && r.zone_type?.trim() && (
                        <span
                          className="ml-1 cursor-help text-slate-500 dark:text-slate-300"
                          title="용도지역 보강: 계약연도 토지대장 자료"
                          role="img"
                          aria-label="용도지역 보강: 계약연도 토지대장 자료"
                        >
                          †
                        </span>
                      )}
                    </td>
                    <td className="border px-2 py-1 whitespace-nowrap">
                      {formatBuiltTxCell(r.building_use)}
                    </td>
                    {(
                      <td className="border px-2 py-1 whitespace-nowrap">
                        {formatBuiltTxStructure(r.structure_group)}
                      </td>
                    )}
                    {(
                      <td className="border px-2 py-1 w-[8.5rem] max-w-[8.5rem] text-right tabular-nums truncate" title={r.assessed_land_price == null ? undefined : priceYearInfo.title}>
                        {r.assessed_land_price == null
                          ? "—"
                          : `${fmtNum(r.assessed_land_price)}${priceYearInfo.suffix}`}
                      </td>
                    )}
                    <td className="border px-2 py-1 text-right tabular-nums">{fmtNum(r.price)}</td>
                    <td className="border px-2 py-1 text-right tabular-nums">{fmtNum(r.gross_area, 1)}</td>
                    <td className="border px-2 py-1 text-right tabular-nums">{fmtNum(r.land_area, 1)}</td>
                    <td className="border px-2 py-1 text-right tabular-nums whitespace-nowrap">
                      {shownYear.year ?? "—"}
                      {shownYear.substituted && (
                        <span
                          className="ml-0.5 cursor-help text-slate-500 dark:text-slate-300"
                          title={APPROVE_YEAR_MARK}
                          role="img"
                          aria-label={APPROVE_YEAR_MARK}
                        >
                          †
                        </span>
                      )}
                    </td>
                    <td className="border px-2 py-1 max-w-[8rem] truncate" title={r.road_width_label ?? undefined}>
                      {formatBuiltTxCell(r.road_width_label)}
                    </td>
                    {allocation && bands && (
                      <AllocationCells
                        row={r}
                        bands={bands}
                        override={rowOverrides?.[r.id]}
                        onOpen={(id) => onOpenAllocation?.(id)}
                      />
                    )}
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <span className="flex flex-wrap items-center gap-2 text-slate-400">
          {processed.length > 0
            ? `${(offset + 1).toLocaleString("ko-KR")}–${Math.min(offset + pageRows.length, processed.length).toLocaleString("ko-KR")} / ${processed.length.toLocaleString("ko-KR")}`
            : "0건"}
          {hasRecoveredLot && <span>추: 건축물대장 결합으로 복원한 지번입니다(추정).</span>}
        </span>
        <div className="flex gap-2">
          <button
            type="button"
            disabled={safePage <= 1}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
            className="px-2 py-1 rounded border border-slate-200 dark:border-slate-600 text-slate-600 dark:text-slate-300 disabled:opacity-40 hover:bg-slate-50 dark:hover:bg-slate-800"
          >
            이전
          </button>
          <button
            type="button"
            disabled={safePage >= totalPages}
            onClick={() => setPage((p) => p + 1)}
            className="px-2 py-1 rounded border border-slate-200 dark:border-slate-600 text-slate-600 dark:text-slate-300 disabled:opacity-40 hover:bg-slate-50 dark:hover:bg-slate-800"
          >
            다음
          </button>
        </div>
      </div>
    </div>
  );
}
