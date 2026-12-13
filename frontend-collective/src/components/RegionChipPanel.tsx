import clsx from "clsx";

function fmtNum(n: number) {
  return n.toLocaleString();
}

type ChipOption = {
  id?: string;
  name: string;
  count: number;
  parent?: string | null;
  disabled?: boolean;
  min_reliable_count?: number;
};

/**
 * 청주·수원 등(구→동): 목록에 구가 둘 이상일 때만 `서원구 · 개신동`.
 * 구를 이미 골랐거나 대구처럼 상위가 없으면 동 이름만.
 */
export function formatLeafChipLabel(
  o: { name: string; parent?: string | null },
  options: { parent?: string | null }[],
): string {
  if (!o.parent) return o.name;
  const parentCount = new Set(options.map((x) => x.parent).filter(Boolean)).size;
  if (parentCount > 1) return `${o.parent} · ${o.name}`;
  return o.name;
}

function isDisabled(o: ChipOption): boolean {
  return Boolean(o.disabled);
}

/** 왼쪽 지역 칩 복수 UI. false면 「전체」숨김 — 복수는 지도 인접 추가. 코드는 유지. */
export const LEFT_REGION_MULTI_SELECT = false;

/** 단일 선택: 같은 항목 재클릭 → 빈 배열(전체), 다른 항목 → 그 1개만(기존 클러스터 교체). */
export function toggleChipSingle(prev: string[], name: string): string[] {
  if (prev.length === 1 && prev[0] === name) return [];
  return [name];
}

export function toggleChipMulti(prev: string[], name: string): string[] {
  return prev.includes(name) ? prev.filter((x) => x !== name) : [...prev, name];
}

export default function RegionChipPanel({
  title,
  hint,
  selected,
  options,
  formatLabel,
  onToggle,
  onSelectAll,
  onClear,
  multiSelect = true,
  countsReady = true,
}: {
  title: string;
  hint: string;
  selected: string[];
  options: ChipOption[];
  formatLabel?: (o: ChipOption) => string;
  onToggle: (name: string) => void;
  onSelectAll: () => void;
  onClear: () => void;
  /** false: 「전체」버튼 숨김. onToggle은 호출측에서 single replace 권장. */
  multiSelect?: boolean;
  countsReady?: boolean;
}) {
  const label = formatLabel ?? ((o) => o.name);
  const enabledOptions = options.filter((o) => !countsReady || !isDisabled(o));
  const minN = options.find((o) => o.min_reliable_count)?.min_reliable_count ?? 15;
  const densityHint =
    countsReady && options.some((o) => isDisabled(o)) ? `회색 항목은 거래 ${minN}건 미만으로 선택 불가` : null;

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-slate-700 dark:text-slate-200">{title}</span>
        <span className="text-[10px] text-slate-400 dark:text-slate-500">{selected.length ? `${selected.length}개` : "전체"}</span>
      </div>
      <p className="text-[10px] text-slate-500 dark:text-slate-400 leading-snug">{hint}</p>
      {densityHint && <p className="text-[10px] text-amber-700 dark:text-amber-400">{densityHint}</p>}
      <div className="flex gap-1">
        {multiSelect && (
          <button
            type="button"
            className="btn btn-ghost text-[10px] py-0.5 px-1.5"
            onClick={onSelectAll}
            disabled={!enabledOptions.length}
          >
            전체
          </button>
        )}
        <button type="button" className="btn btn-ghost text-[10px] py-0.5 px-1.5" onClick={onClear} disabled={!selected.length}>
          해제
        </button>
      </div>
      <div className="flex flex-wrap gap-1.5 max-h-40 overflow-y-auto border border-slate-100 dark:border-slate-700 rounded p-1.5">
        {options.map((o) => {
          const disabled = countsReady && isDisabled(o);
          return (
            <label
              key={o.id ?? o.name}
              title={disabled ? `거래 ${minN}건 미만` : undefined}
              className={clsx(
                "relative flex items-center gap-0.5 text-sm px-2 py-1 rounded border has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-blue-600 dark:has-[:focus-visible]:outline-blue-400",
                disabled
                  ? "opacity-45 cursor-not-allowed bg-slate-50 dark:bg-slate-800 text-slate-400 border-slate-200 dark:border-slate-700"
                  : "cursor-pointer",
                !disabled &&
                  (selected.includes(o.name)
                    ? "bg-slate-800 dark:bg-slate-500 text-white border-slate-800 dark:border-slate-500"
                    : "bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 border-slate-200 dark:border-slate-600 hover:border-slate-400 dark:hover:border-slate-500"),
              )}
            >
              <input
                type="checkbox"
                className="sr-only left-0 top-0"
                checked={selected.includes(o.name)}
                disabled={disabled}
                onChange={() => {
                  if (!disabled) onToggle(o.name);
                }}
              />
              {label(o)}
              {countsReady && (
                <span className={clsx("opacity-70", selected.includes(o.name) && !disabled && "text-slate-300")}>
                  ({fmtNum(o.count)})
                </span>
              )}
            </label>
          );
        })}
        {!options.length && <span className="text-sm text-slate-400">항목 없음</span>}
      </div>
    </div>
  );
}
