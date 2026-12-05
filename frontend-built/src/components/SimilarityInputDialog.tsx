import clsx from "clsx";
import type {
  BuiltTransactionRow,
  SimilarityFilters,
  SimilarityWeight,
  SimilarityWeightKey,
} from "../types";
import DraggableModalShell from "./DraggableModalShell";
import {
  SIMILARITY_STRUCTURES,
  normalizeSimilarityWeights,
  subjectFromDraft,
  validateSimilarityDraft,
  type SimilarityErrorMap,
  type SimilaritySubjectDraft,
  type SimilarityWeightDraft,
} from "../utils/similarity";

const WEIGHT_LABELS: Record<SimilarityWeightKey, string> = {
  land_area: "대지",
  gross_area: "연면적",
  land_price: "공시지가",
  age: "경과연수",
  zone: "용도지역",
  road_grade: "도로 폭",
  use: "건물용도",
  structure: "구조",
  road_name: "도로명",
};

const STRUCTURE_LABELS: Record<string, string> = {
  RC: "철콘",
  SRC: "철골철콘",
};

function uniqueValues(items: BuiltTransactionRow[], key: "zone_type" | "building_use" | "road_width_label") {
  return [...new Set(items.map((row) => row[key]?.trim()).filter((value): value is string => Boolean(value)))].sort(
    (a, b) => a.localeCompare(b, "ko", { numeric: true }),
  );
}

function rowHint(row: BuiltTransactionRow | null): string {
  if (!row) return "선택한 거래 없음";
  const date = row.contract_date?.slice(0, 10) ?? (row.contract_year == null ? "계약일 없음" : `${row.contract_year}년`);
  const area = row.gross_area == null ? "연면적 없음" : `${row.gross_area.toLocaleString("ko-KR")}㎡`;
  return `${date} · ${area} 거래`;
}

function WeightSelect({
  value,
  disabled,
  error,
  appliedPercent,
  onChange,
}: {
  value: SimilarityWeight;
  disabled: boolean;
  error?: string;
  appliedPercent?: number;
  onChange: (value: SimilarityWeight) => void;
}) {
  return (
    <span className="inline-flex items-center gap-1 shrink-0">
      <select
        aria-label="비중"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(Number(event.target.value) as SimilarityWeight)}
        className="w-16 rounded border border-slate-200 bg-white px-1 py-1 text-[10px] disabled:opacity-40 dark:border-slate-600 dark:bg-slate-900"
      >
        <option value={0.5}>낮음</option>
        <option value={1}>보통</option>
        <option value={2}>높음</option>
      </select>
      {appliedPercent != null && <span className="text-[10px] text-slate-500">{appliedPercent.toFixed(1)}%</span>}
      {error && <span className="text-[10px] text-red-600">{error}</span>}
    </span>
  );
}

function TextField({
  label,
  value,
  placeholder,
  error,
  suffix,
  onChange,
  weightKey,
  weight,
  weightError,
  appliedPercent,
  disabledWeight,
  onWeightChange,
}: {
  label: string;
  value: string;
  placeholder?: string;
  error?: string;
  suffix?: string;
  onChange: (value: string) => void;
  weightKey: SimilarityWeightKey;
  weight: SimilarityWeight;
  weightError?: string;
  appliedPercent?: number;
  disabledWeight: boolean;
  onWeightChange: (value: SimilarityWeight) => void;
}) {
  return (
    <label className="grid grid-cols-[5.5rem_minmax(0,1fr)_auto] items-start gap-1.5 text-[11px]">
      <span className="pt-1.5 text-slate-600 dark:text-slate-300">{label}</span>
      <span>
        <span className="flex items-center gap-1">
          <input
            type="text"
            inputMode={suffix ? "decimal" : "text"}
            value={value}
            placeholder={placeholder}
            onChange={(event) => onChange(event.target.value)}
            className={clsx(
              "min-w-0 flex-1 rounded border bg-white px-2 py-1 text-[11px] text-slate-800 dark:bg-slate-900 dark:text-slate-100",
              error ? "border-red-400" : "border-slate-200 dark:border-slate-600",
            )}
          />
          {suffix && <span className="shrink-0 text-[10px] text-slate-400">{suffix}</span>}
        </span>
        {error && <span className="block pt-0.5 text-[10px] text-red-600">{error}</span>}
      </span>
      <WeightSelect
        value={weight}
        disabled={disabledWeight}
        error={weightError}
        appliedPercent={appliedPercent}
        onChange={onWeightChange}
      />
      <span className="col-start-2 text-[10px] text-slate-400">{WEIGHT_LABELS[weightKey]} 비중</span>
    </label>
  );
}

export default function SimilarityInputDialog({
  open,
  draft,
  filters,
  weights,
  errors,
  items,
  selectedRow,
  calculating,
  truncated,
  onDraftChange,
  onFilterChange,
  onWeightChange,
  onFillSelected,
  onCalculate,
  onResetWeights,
  onReset,
  onClose,
}: {
  open: boolean;
  draft: SimilaritySubjectDraft;
  filters: SimilarityFilters;
  weights: SimilarityWeightDraft;
  errors: SimilarityErrorMap;
  items: BuiltTransactionRow[];
  selectedRow: BuiltTransactionRow | null;
  calculating: boolean;
  truncated: boolean;
  onDraftChange: (key: keyof SimilaritySubjectDraft, value: string) => void;
  onFilterChange: (key: keyof SimilarityFilters, value: boolean) => void;
  onWeightChange: (key: SimilarityWeightKey, value: SimilarityWeight) => void;
  onFillSelected: () => void;
  onCalculate: () => void;
  onResetWeights: () => void;
  onReset: () => void;
  onClose: () => void;
}) {
  const zoneValues = uniqueValues(items, "zone_type");
  const useValues = uniqueValues(items, "building_use");
  const roadValues = uniqueValues(items, "road_width_label");
  const entered = subjectFromDraft(draft);
  const hasInput = Object.values(entered).some((value) => value != null);
  const validationErrors = validateSimilarityDraft(draft);
  const fieldErrors = { ...validationErrors, ...errors.subject };
  const appliedWeights = normalizeSimilarityWeights(entered, weights);
  const conditionEnabled: Record<keyof SimilarityFilters, boolean> = {
    same_zone: Boolean(draft.zone_type.trim()),
    land_ratio: Boolean(draft.land_area.trim()),
    gross_ratio: Boolean(draft.gross_area.trim()),
    exclude_partial: true,
  };

  return (
    <DraggableModalShell
      open={open}
      onClose={onClose}
      titleId="similarity-input-title"
      title="유사물건 찾기"
      subtitle="대상물건 입력값을 기준으로 거래를 비교합니다."
      maxWidthClass="max-w-2xl"
      defaultWidth={680}
      defaultHeight={680}
      minWidth={500}
      minHeight={460}
      zClassName="z-[130]"
    >
      <div className="space-y-3 overflow-y-auto pr-1 text-slate-700 dark:text-slate-200">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 p-2 text-[11px] dark:bg-slate-800/60">
          <span>
            선택 행 채우기: <strong>{rowHint(selectedRow)}</strong>
          </span>
          <button
            type="button"
            disabled={!selectedRow}
            onClick={onFillSelected}
            className="rounded border border-indigo-300 px-2 py-1 text-[11px] text-indigo-700 disabled:cursor-not-allowed disabled:opacity-40 dark:border-indigo-700 dark:text-indigo-300"
          >
            선택한 행 값으로 채우기
          </button>
        </div>

        <div className="space-y-2 rounded-lg border border-slate-200 p-3 dark:border-slate-700">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold">대상물건 특성</h3>
            <span className="text-[10px] text-slate-400">입력하지 않은 항목은 비교하지 않습니다.</span>
          </div>
          <TextField
            label="대지면적"
            value={draft.land_area}
            suffix="㎡"
            onChange={(value) => onDraftChange("land_area", value)}
            error={fieldErrors.land_area}
            weightKey="land_area"
            weight={weights.land_area}
            disabledWeight={!draft.land_area.trim()}
            weightError={errors.weights.land_area}
            appliedPercent={appliedWeights.land_area == null ? undefined : appliedWeights.land_area * 100}
            onWeightChange={(value) => onWeightChange("land_area", value)}
          />
          <TextField
            label="연면적"
            value={draft.gross_area}
            suffix="㎡"
            onChange={(value) => onDraftChange("gross_area", value)}
            error={fieldErrors.gross_area}
            weightKey="gross_area"
            weight={weights.gross_area}
            disabledWeight={!draft.gross_area.trim()}
            weightError={errors.weights.gross_area}
            appliedPercent={appliedWeights.gross_area == null ? undefined : appliedWeights.gross_area * 100}
            onWeightChange={(value) => onWeightChange("gross_area", value)}
          />
          <TextField
            label="개별공시지가"
            value={draft.assessed_land_price}
            suffix="원/㎡"
            onChange={(value) => onDraftChange("assessed_land_price", value)}
            error={fieldErrors.assessed_land_price}
            weightKey="land_price"
            weight={weights.land_price}
            disabledWeight={!draft.assessed_land_price.trim()}
            weightError={errors.weights.land_price}
            appliedPercent={appliedWeights.land_price == null ? undefined : appliedWeights.land_price * 100}
            onWeightChange={(value) => onWeightChange("land_price", value)}
          />
          <TextField
            label="경과연수"
            value={draft.age}
            suffix="년"
            onChange={(value) => onDraftChange("age", value)}
            error={fieldErrors.age}
            weightKey="age"
            weight={weights.age}
            disabledWeight={!draft.age.trim()}
            weightError={errors.weights.age}
            appliedPercent={appliedWeights.age == null ? undefined : appliedWeights.age * 100}
            onWeightChange={(value) => onWeightChange("age", value)}
          />

          {(
            [
              ["zone_type", "용도지역", zoneValues],
              ["road_width_label", "도로 폭", roadValues],
              ["building_use", "건물용도", useValues],
            ] as const
          ).map(([key, label, values]) => (
            <label key={key} className="grid grid-cols-[5.5rem_minmax(0,1fr)_auto] items-start gap-1.5 text-[11px]">
              <span className="pt-1.5 text-slate-600 dark:text-slate-300">{label}</span>
              <span>
                <select
                  value={draft[key]}
                  onChange={(event) => onDraftChange(key, event.target.value)}
                  className={clsx(
                    "w-full rounded border bg-white px-2 py-1 text-[11px] dark:bg-slate-900",
                    fieldErrors[key] ? "border-red-400" : "border-slate-200 dark:border-slate-600",
                  )}
                >
                  <option value="">입력 안 함</option>
                  {values.map((value) => <option key={value} value={value}>{value}</option>)}
                </select>
                {fieldErrors[key] && <span className="block pt-0.5 text-[10px] text-red-600">{fieldErrors[key]}</span>}
              </span>
              <WeightSelect
                value={weights[key === "zone_type" ? "zone" : key === "road_width_label" ? "road_grade" : "use"]}
                disabled={!draft[key].trim()}
                error={errors.weights[key === "zone_type" ? "zone" : key === "road_width_label" ? "road_grade" : "use"]}
                appliedPercent={appliedWeights[key === "zone_type" ? "zone" : key === "road_width_label" ? "road_grade" : "use"] == null
                  ? undefined
                  : appliedWeights[key === "zone_type" ? "zone" : key === "road_width_label" ? "road_grade" : "use"]! * 100}
                onChange={(value) => onWeightChange(key === "zone_type" ? "zone" : key === "road_width_label" ? "road_grade" : "use", value)}
              />
            </label>
          ))}
          <TextField
            label="도로명"
            value={draft.road_name}
            onChange={(value) => onDraftChange("road_name", value)}
            error={fieldErrors.road_name}
            weightKey="road_name"
            weight={weights.road_name}
            disabledWeight={!draft.road_name.trim()}
            weightError={errors.weights.road_name}
            appliedPercent={appliedWeights.road_name == null ? undefined : appliedWeights.road_name * 100}
            onWeightChange={(value) => onWeightChange("road_name", value)}
          />
          <label className="grid grid-cols-[5.5rem_minmax(0,1fr)_auto] items-start gap-1.5 text-[11px]">
            <span className="pt-1.5 text-slate-600 dark:text-slate-300">구조</span>
            <span>
              <select
                value={draft.structure_group}
                onChange={(event) => onDraftChange("structure_group", event.target.value)}
                className={clsx(
                  "w-full rounded border bg-white px-2 py-1 text-[11px] dark:bg-slate-900",
                  fieldErrors.structure_group ? "border-red-400" : "border-slate-200 dark:border-slate-600",
                )}
              >
                <option value="">입력 안 함</option>
                {SIMILARITY_STRUCTURES.map((value) => (
                  <option key={value} value={value}>{STRUCTURE_LABELS[value] ?? value}</option>
                ))}
              </select>
              {fieldErrors.structure_group && <span className="block pt-0.5 text-[10px] text-red-600">{fieldErrors.structure_group}</span>}
            </span>
            <WeightSelect
              value={weights.structure}
              disabled={!draft.structure_group.trim()}
              error={errors.weights.structure}
              appliedPercent={appliedWeights.structure == null ? undefined : appliedWeights.structure * 100}
              onChange={(value) => onWeightChange("structure", value)}
            />
          </label>
        </div>

        <details className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
          <summary className="cursor-pointer text-xs font-semibold">상세 설정</summary>
          <p className="mt-2 text-[10px] text-slate-400">기본은 모든 항목을 같은 비중으로 비교합니다.</p>
          <button type="button" onClick={onResetWeights} className="mt-2 rounded border border-slate-200 px-2 py-1 text-[10px] dark:border-slate-600">
            비중 초기화
          </button>
          <h3 className="mt-3 text-xs font-semibold">필수 조건</h3>
          {([
            ["same_zone", "용도지역이 같은 거래만"],
            ["land_ratio", "대지면적 0.5~2배"],
            ["gross_ratio", "연면적 0.5~2배"],
            ["exclude_partial", "지분거래 제외"],
          ] as const).map(([key, label]) => (
            <label key={key} className="flex items-center gap-2 text-[11px]">
              <input
                type="checkbox"
                checked={filters[key]}
                disabled={!conditionEnabled[key]}
                onChange={(event) => onFilterChange(key, event.target.checked)}
                className="accent-indigo-600"
              />
              {label}
              {!conditionEnabled[key] && <span className="text-[10px] text-slate-400">값을 입력하면 쓸 수 있습니다</span>}
            </label>
          ))}
        </details>

        {errors.general && <p className="text-[11px] text-red-600">{errors.general}</p>}
        {truncated && <p className="text-[11px] text-amber-700">불러온 5,000건 안에서 계산합니다.</p>}
        <div className="flex justify-end gap-2 border-t border-slate-100 pt-2 dark:border-slate-700">
          <button type="button" onClick={onClose} className="rounded border border-slate-200 px-3 py-1.5 text-[11px] dark:border-slate-600">
            취소
          </button>
          <button
            type="button"
            disabled={!hasInput || calculating || Object.keys(validationErrors).length > 0}
            onClick={onCalculate}
            className="rounded bg-indigo-600 px-3 py-1.5 text-[11px] font-medium text-white disabled:cursor-not-allowed disabled:opacity-50"
          >
            {calculating ? "계산 중…" : "유사도 계산"}
          </button>
          <button type="button" onClick={onReset} className="rounded border border-slate-200 px-3 py-1.5 text-[11px] dark:border-slate-600">
            초기화
          </button>
        </div>
      </div>
    </DraggableModalShell>
  );
}
