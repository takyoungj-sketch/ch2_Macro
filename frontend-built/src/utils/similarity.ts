import type {
  BuiltTransactionRow,
  SimilarityFilters,
  SimilarityItem,
  SimilarityRequest,
  SimilarityResponse,
  SimilaritySubject,
  SimilarityWeight,
  SimilarityWeightKey,
} from "../types";

export const SIMILARITY_INPUT_LIMITS = {
  land_area: { min: 0, max: 1_000_000, label: "대지면적" },
  gross_area: { min: 0, max: 10_000_000, label: "연면적" },
  assessed_land_price: { min: 0, max: 1_000_000_000, label: "개별공시지가" },
  age: { min: 0, max: 150, label: "경과연수" },
} as const;

export const SIMILARITY_WEIGHT_KEYS: SimilarityWeightKey[] = [
  "land_area",
  "gross_area",
  "land_price",
  "age",
  "zone",
  "road_grade",
  "use",
  "structure",
  "road_name",
];

export const SUBJECT_FIELD_BY_WEIGHT: Record<SimilarityWeightKey, keyof SimilaritySubject> = {
  land_area: "land_area",
  gross_area: "gross_area",
  land_price: "assessed_land_price",
  age: "age",
  zone: "zone_type",
  road_grade: "road_width_label",
  use: "building_use",
  structure: "structure_group",
  road_name: "road_name",
};

export const EMPTY_SIMILARITY_DRAFT: SimilaritySubjectDraft = {
  land_area: "",
  gross_area: "",
  assessed_land_price: "",
  age: "",
  zone_type: "",
  road_width_label: "",
  road_name: "",
  building_use: "",
  structure_group: "",
};

export const DEFAULT_SIMILARITY_FILTERS: SimilarityFilters = {
  same_zone: false,
  land_ratio: false,
  gross_ratio: false,
  exclude_partial: true,
};

export const DEFAULT_SIMILARITY_WEIGHTS: SimilarityWeightDraft = Object.fromEntries(
  SIMILARITY_WEIGHT_KEYS.map((key) => [key, 1]),
) as SimilarityWeightDraft;

export const SIMILARITY_STRUCTURES = ["RC", "SRC", "철골", "벽돌", "블록", "목", "기타"] as const;

export interface SimilaritySubjectDraft {
  land_area: string;
  gross_area: string;
  assessed_land_price: string;
  age: string;
  zone_type: string;
  road_width_label: string;
  road_name: string;
  building_use: string;
  structure_group: string;
}

export type SimilarityWeightDraft = Record<SimilarityWeightKey, SimilarityWeight>;

export interface SimilarityErrorMap {
  subject: Partial<Record<keyof SimilaritySubjectDraft, string>>;
  weights: Partial<Record<SimilarityWeightKey, string>>;
  general?: string;
}

export type SimilaritySubjectErrorKey = keyof SimilaritySubjectDraft;

export function validateSimilarityDraft(draft: SimilaritySubjectDraft): SimilarityErrorMap["subject"] {
  const errors: SimilarityErrorMap["subject"] = {};
  for (const key of ["land_area", "gross_area", "assessed_land_price", "age"] as const) {
    const raw = draft[key].trim().replace(/,/g, "");
    if (!raw) continue;
    const value = Number(raw);
    const limit = SIMILARITY_INPUT_LIMITS[key];
    if (!Number.isFinite(value)) {
      errors[key] = "숫자를 입력하세요.";
    } else if ((key === "age" ? value < limit.min : value <= limit.min) || value > limit.max) {
      errors[key] = `${limit.label}은 ${key === "age" ? "0~150" : `${limit.min} 초과 ~ ${limit.max.toLocaleString("ko-KR")} 이하`} 범위입니다.`;
    }
  }
  return errors;
}

export function normalizeSimilarityWeights(
  subject: SimilaritySubject,
  weights: SimilarityWeightDraft,
): Partial<Record<SimilarityWeightKey, number>> {
  const active = SIMILARITY_WEIGHT_KEYS.filter((key) => subject[SUBJECT_FIELD_BY_WEIGHT[key]] != null);
  const halfUnits = Object.fromEntries(active.map((key) => [key, Math.trunc(weights[key] * 2)])) as Record<
    SimilarityWeightKey,
    number
  >;
  const total = active.reduce((sum, key) => sum + halfUnits[key], 0);
  if (!total) return {};
  const displayed = Object.fromEntries(
    active.map((key) => [key, [Math.floor((halfUnits[key] * 10_000) / total), (halfUnits[key] * 10_000) % total]]),
  ) as Record<SimilarityWeightKey, [number, number]>;
  const missing = 10_000 - active.reduce((sum, key) => sum + displayed[key][0], 0);
  const roundedUp = [...active]
    .sort((a, b) => displayed[b][1] - displayed[a][1])
    .slice(0, missing);
  return Object.fromEntries(
    active.map((key) => [key, (displayed[key][0] + (roundedUp.includes(key) ? 1 : 0)) / 10_000]),
  ) as Partial<Record<SimilarityWeightKey, number>>;
}

export interface SimilarityState {
  draft: SimilaritySubjectDraft;
  filters: SimilarityFilters;
  weights: SimilarityWeightDraft;
  result: SimilarityResponse | null;
  status: "idle" | "calculating" | "ready" | "error";
  error: string | null;
  staleMessage: string | null;
  listChangePending: boolean;
  requestSeq: number;
  listIdentity: string;
}

export type SimilarityAction =
  | { type: "draft"; key: keyof SimilaritySubjectDraft; value: string }
  | { type: "filter"; key: keyof SimilarityFilters; value: boolean }
  | { type: "weight"; key: SimilarityWeightKey; value: SimilarityWeight }
  | { type: "request"; seq: number }
  | { type: "success"; seq: number; result: SimilarityResponse }
  | { type: "failure"; seq: number; message: string }
  | { type: "listChanged"; identity: string }
  | { type: "clearResult" }
  | { type: "reset"; identity: string };

export function initialSimilarityState(identity = ""): SimilarityState {
  return {
    draft: { ...EMPTY_SIMILARITY_DRAFT },
    filters: { ...DEFAULT_SIMILARITY_FILTERS },
    weights: { ...DEFAULT_SIMILARITY_WEIGHTS },
    result: null,
    status: "idle",
    error: null,
    staleMessage: null,
    listChangePending: false,
    requestSeq: 0,
    listIdentity: identity,
  };
}

function changed(state: SimilarityState): SimilarityState {
  return {
    ...state,
    requestSeq: state.requestSeq + 1,
    status: state.result ? "ready" : "idle",
    staleMessage: state.result
      ? "입력값이 바뀌었습니다 — 다시 계산하세요"
      : state.listChangePending
        ? "거래목록이 바뀌었습니다. 다시 계산하세요"
        : null,
    error: null,
  };
}

export function similarityReducer(state: SimilarityState, action: SimilarityAction): SimilarityState {
  switch (action.type) {
    case "draft":
      return changed({ ...state, draft: { ...state.draft, [action.key]: action.value } });
    case "filter":
      return changed({ ...state, filters: { ...state.filters, [action.key]: action.value } });
    case "weight":
      return changed({ ...state, weights: { ...state.weights, [action.key]: action.value } });
    case "request":
      return {
        ...state,
        status: "calculating",
        error: null,
        staleMessage: null,
        listChangePending: false,
        requestSeq: action.seq,
      };
    case "success":
      if (action.seq !== state.requestSeq) return state;
      return {
        ...state,
        result: action.result,
        status: "ready",
        error: null,
        staleMessage: null,
        listChangePending: false,
      };
    case "failure":
      if (action.seq !== state.requestSeq) return state;
      return {
        ...state,
        status: "error",
        error: action.message,
        staleMessage: state.result ? "이전 계산 결과를 표시하고 있습니다." : null,
      };
    case "listChanged":
      return {
        ...state,
        result: null,
        status: "idle",
        error: null,
        staleMessage: state.result || state.listChangePending
          ? "거래목록이 바뀌었습니다. 다시 계산하세요"
          : null,
        listChangePending: Boolean(state.result) || state.listChangePending,
        listIdentity: action.identity,
        requestSeq: state.requestSeq + 1,
      };
    case "clearResult":
      return {
        ...state,
        result: null,
        status: "idle",
        error: null,
        staleMessage: null,
        listChangePending: false,
        requestSeq: state.requestSeq + 1,
      };
    case "reset":
      return initialSimilarityState(action.identity);
    default:
      return state;
  }
}

function numberOrNull(value: string, integer = false): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed.replace(/,/g, ""));
  if (!Number.isFinite(parsed)) return null;
  return integer ? Math.trunc(parsed) : parsed;
}

function textOrNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed || null;
}

export function subjectFromDraft(draft: SimilaritySubjectDraft): SimilaritySubject {
  return {
    land_area: numberOrNull(draft.land_area),
    gross_area: numberOrNull(draft.gross_area),
    assessed_land_price: numberOrNull(draft.assessed_land_price, true),
    age: numberOrNull(draft.age),
    zone_type: textOrNull(draft.zone_type),
    road_width_label: textOrNull(draft.road_width_label),
    road_name: textOrNull(draft.road_name),
    building_use: textOrNull(draft.building_use),
    structure_group: textOrNull(draft.structure_group),
  };
}

export function buildSimilarityRequest(
  draft: SimilaritySubjectDraft,
  rows: BuiltTransactionRow[],
  filters: SimilarityFilters,
  weights: SimilarityWeightDraft,
): SimilarityRequest {
  const subject = subjectFromDraft(draft);
  const requestWeights: Partial<Record<SimilarityWeightKey, SimilarityWeight>> = {};
  for (const key of SIMILARITY_WEIGHT_KEYS) {
    const field = SUBJECT_FIELD_BY_WEIGHT[key];
    if (subject[field] != null && weights[key] !== 1) requestWeights[key] = weights[key];
  }
  return {
    subject,
    rows: similarityRowsFromItems(rows),
    filters: { ...filters },
    weights: requestWeights,
  };
}

export function similarityRowsFromItems(rows: BuiltTransactionRow[]): SimilarityRequest["rows"] {
  return rows.map((row) => ({
      id: row.id,
      assessed_land_price: row.assessed_land_price ?? null,
      land_area: row.land_area ?? null,
      gross_area: row.gross_area ?? null,
      building_age: row.building_age ?? null,
      approve_year: row.approve_year ?? null,
      contract_year: row.contract_year ?? null,
      road_width_label: row.road_width_label ?? null,
      building_use: row.building_use ?? null,
      structure_group: row.structure_group ?? null,
      road_name: row.road_name ?? null,
      zone_type: row.zone_type ?? null,
      is_partial_ownership: row.is_partial_ownership ?? null,
      match_tier: row.match_tier ?? null,
    }));
}

export function hashSimilarityRows(rows: BuiltTransactionRow[] | SimilarityRequest["rows"]): string {
  const serialized = JSON.stringify(
    rows.map((row) => [
      row.id,
      row.assessed_land_price ?? null,
      row.land_area ?? null,
      row.gross_area ?? null,
      row.building_age ?? null,
      row.approve_year ?? null,
      row.contract_year ?? null,
      row.road_width_label ?? null,
      row.building_use ?? null,
      row.structure_group ?? null,
      row.road_name ?? null,
      row.zone_type ?? null,
      row.is_partial_ownership ?? null,
      row.match_tier ?? null,
    ]),
  );
  let hash = 0xcbf29ce484222325n;
  for (const byte of new TextEncoder().encode(serialized)) {
    hash ^= BigInt(byte);
    hash = BigInt.asUintN(64, hash * 0x100000001b3n);
  }
  return hash.toString(16).padStart(16, "0");
}

export function similaritySnapshot(
  request: SimilarityRequest,
): NonNullable<SimilarityResponse["calculation_snapshot"]> {
  return {
    subject: { ...request.subject },
    filters: { ...request.filters },
    weights: { ...(request.weights ?? {}) },
    rows_hash: hashSimilarityRows(request.rows),
  };
}

export function similarityAge(row: Pick<BuiltTransactionRow, "building_age" | "approve_year" | "contract_year">): {
  value: number | null;
  fromLedger: boolean;
} {
  if (row.building_age != null && Number.isFinite(row.building_age)) {
    return { value: row.building_age, fromLedger: false };
  }
  if (
    row.approve_year != null &&
    row.contract_year != null &&
    row.approve_year >= 1900 &&
    row.approve_year <= 2100 &&
    row.approve_year <= row.contract_year
  ) {
    return { value: row.contract_year - row.approve_year, fromLedger: true };
  }
  return { value: null, fromLedger: false };
}

export function fillDraftFromRow(row: BuiltTransactionRow): SimilaritySubjectDraft {
  const age = similarityAge(row);
  const structure = SIMILARITY_STRUCTURES.includes(
    (row.structure_group ?? "").trim() as (typeof SIMILARITY_STRUCTURES)[number],
  )
    ? row.structure_group?.trim() ?? ""
    : "";
  return {
    land_area: row.land_area != null ? String(row.land_area) : "",
    gross_area: row.gross_area != null ? String(row.gross_area) : "",
    assessed_land_price: row.assessed_land_price != null ? String(Math.trunc(row.assessed_land_price)) : "",
    age: age.value != null ? String(age.value) : "",
    zone_type: row.zone_type?.trim() ?? "",
    road_width_label: row.road_width_label?.trim() ?? "",
    road_name: row.road_name?.trim() ?? "",
    building_use: row.building_use?.trim() ?? "",
    structure_group: structure,
  };
}

export function errorMapFromResponse(error: unknown): SimilarityErrorMap {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  const out: SimilarityErrorMap = { subject: {}, weights: {} };
  if (!Array.isArray(detail)) {
    out.general = "유사도 계산에 실패했습니다. 입력값을 확인하세요.";
    return out;
  }
  for (const issue of detail) {
    const loc = Array.isArray(issue?.loc) ? issue.loc.map(String) : [];
    const message = typeof issue?.msg === "string" ? issue.msg : "입력값을 확인하세요.";
    const root = loc[0] === "body" ? loc.slice(1) : loc;
    if (root[0] === "subject" && root[1] in EMPTY_SIMILARITY_DRAFT) {
      const field = root[1] as keyof SimilaritySubjectDraft;
      out.subject[field] = message;
    } else if (root[0] === "weights" && SIMILARITY_WEIGHT_KEYS.includes(root[1] as SimilarityWeightKey)) {
      out.weights[root[1] as SimilarityWeightKey] = message;
    } else {
      out.general = out.general ? `${out.general} ${message}` : message;
    }
  }
  return out;
}

export function formatWeightPercent(value: number): string {
  return `${(value * 100).toLocaleString("ko-KR", {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  })}%`;
}

export function resultOrder(result: SimilarityResponse | null): Map<number, number> {
  return new Map((result?.items ?? []).map((item, index) => [item.id, index]));
}

export function itemById(result: SimilarityResponse | null, id: number | null): SimilarityItem | null {
  if (id == null || !result) return null;
  return result.items.find((item) => item.id === id) ?? null;
}

export function similaritySummary(result: SimilarityResponse): string {
  const { counts } = result;
  return `일반 ${counts.normal} · 정보 부족 ${counts.low_coverage} · 조건 밖 ${counts.excluded} · 대장 미연결 ${counts.unlinked_candidates}건`;
}

export function similaritySubjectSummary(subject: Partial<SimilaritySubject>): string {
  const numericValues = [
    ["대지", subject.land_area, "㎡"],
    ["연면적", subject.gross_area, "㎡"],
    ["공시지가", subject.assessed_land_price, "원/㎡"],
    ["연식", subject.age, "년"],
  ]
    .filter(([, value]) => value != null)
    .map(([label, value, unit]) => `${label} ${Number(value).toLocaleString("ko-KR")}${unit}`);
  const structureLabels: Record<string, string> = {
    RC: "철콘",
    SRC: "철골철콘",
  };
  const categoryValues = [
    ["용도지역", subject.zone_type],
    ["도로 폭", subject.road_width_label],
    ["건물용도", subject.building_use],
    ["구조", subject.structure_group == null ? null : structureLabels[subject.structure_group] ?? subject.structure_group],
    ["도로명", subject.road_name],
  ]
    .filter(([, value]) => value != null && value !== "")
    .map(([label, value]) => `${label} ${value}`);
  const values = [...numericValues, ...categoryValues];
  return values.length ? values.join(" · ") : "입력값 없음";
}

export function similarityFilterSummary(result: SimilarityResponse): string[] {
  const labels: Record<keyof SimilarityFilters, string> = {
    same_zone: "용도지역 동일",
    land_ratio: "대지 0.5~2배",
    gross_ratio: "연면적 0.5~2배",
    exclude_partial: "지분거래 제외",
  };
  return (Object.keys(labels) as (keyof SimilarityFilters)[])
    .map((key) => {
      const state = result.filters_applied?.[key];
      if (!state) return null;
      if (state.applied) return `조건: ${labels[key]}`;
      if (state.reason === "not_input") {
        const subjectLabel = key === "same_zone" ? "용도지역" : key === "land_ratio" ? "대지" : "연면적";
        return `${labels[key]}: ${subjectLabel} 미입력으로 적용 안 함`;
      }
      return null;
    })
    .filter((value): value is string => value != null);
}
