import type {
  SimilarityFilters, SimilarityResponse, SimilaritySubject, SimilarityWeights,
} from "../../frontend-built/src/types";

// AI2-009: 거래목록 모달 상태를 AI2 요청에 싣는 형식. 원장 id는 서버가 row_no로 바꾼 뒤 버린다.
// 도로명 값·검색어·대상 입력 원문(draft)·계산 스냅샷은 싣지 않는다.
export type Ai2SimilarityStatus = "not_calculated" | "calculating" | "failed" | "done" | "stale";
export type Ai2StaleReason = "subject" | "weights" | "filters" | "list";

export type Ai2TransactionView = {
  version: 1;
  list_total: number;
  list_loaded: number;
  list_truncated: boolean;
  selected_id: number | null;
  reviewed_ids: number[];
  // 현재 모달 목록에 없는 선택·검토는 id 없이 건수만 싣는다.
  selected_outside_list: boolean;
  reviewed_outside_list_count: number;
  reviewed_only: boolean;
  min_score: number | null;
  similarity: {
    status: Ai2SimilarityStatus;
    stale_reasons: Ai2StaleReason[];
    subject?: {
      land_area: number | null;
      gross_area: number | null;
      assessed_land_price: number | null;
      age: number | null;
      zone_type: string | null;
      road_width_label: string | null;
      building_use: string | null;
      structure_group: string | null;
      road_name_input: boolean;
    };
    variables_used?: string[];
    weights_applied?: Record<string, number>;
    weights_ignored?: string[];
    weights_customized?: boolean;
    filters_applied?: SimilarityResponse["filters_applied"];
    counts?: SimilarityResponse["counts"];
    items?: Array<{
      id: number;
      group: string;
      similarity: number | null;
      coverage: number;
      reasons: string[];
      distances: Record<string, number>;
    }>;
  };
};

export type Ai2TransactionViewInput = {
  total: number;
  loaded: number;
  truncated: boolean;
  // 현재 모달 목록의 거래 id와 목록 identity(유사물건 결과가 계산된 목록과 직접 비교한다).
  currentIds: ReadonlySet<number>;
  listIdentity: string;
  selectedRowId: number | null;
  reviewedRowIds: Iterable<number>;
  reviewedOnly: boolean;
  minScore: number | null;
  similarity: {
    result: SimilarityResponse | null;
    status: "idle" | "calculating" | "ready" | "error";
    staleMessage: string | null;
    listChangePending: boolean;
    listIdentity: string;
  };
  // 지금 입력창 값으로 만든 요청(계산 결과의 스냅샷과 비교해 무엇이 바뀌었는지만 본다).
  current: { subject: SimilaritySubject; filters: SimilarityFilters; weights: SimilarityWeights };
};

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

function staleReasons(input: Ai2TransactionViewInput): Ai2StaleReason[] {
  const snapshot = input.similarity.result?.calculation_snapshot;
  if (!input.similarity.result) return input.similarity.listChangePending ? ["list"] : [];
  if (!snapshot) return [];
  const reasons: Ai2StaleReason[] = [];
  if (!same(snapshot.subject, input.current.subject)) reasons.push("subject");
  if (!same(snapshot.weights, input.current.weights)) reasons.push("weights");
  if (!same(snapshot.filters, input.current.filters)) reasons.push("filters");
  return reasons;
}

// 유사물건 상태가 아직 현재 목록을 반영하지 않았다(목록이 바뀐 첫 렌더 등).
function listOutOfDate(input: Ai2TransactionViewInput): boolean {
  return input.similarity.listIdentity !== input.listIdentity;
}

function similarityStatus(input: Ai2TransactionViewInput): Ai2SimilarityStatus {
  const { result, status, staleMessage, listChangePending } = input.similarity;
  if (listOutOfDate(input)) {
    return result || listChangePending || status !== "idle" ? "stale" : "not_calculated";
  }
  if (status === "calculating") return "calculating";
  if (status === "error") return "failed";
  if (result) return staleMessage ? "stale" : "done";
  return listChangePending ? "stale" : "not_calculated";
}

export function buildAi2TransactionView(input: Ai2TransactionViewInput): Ai2TransactionView {
  const status = similarityStatus(input);
  const result = input.similarity.result;
  const similarity: Ai2TransactionView["similarity"] = {
    status,
    stale_reasons: status !== "stale" ? [] : listOutOfDate(input) ? ["list"] : staleReasons(input),
  };
  if (status === "done" && result) {
    const subject = result.calculation_snapshot?.subject;
    if (subject) {
      similarity.subject = {
        land_area: subject.land_area ?? null,
        gross_area: subject.gross_area ?? null,
        assessed_land_price: subject.assessed_land_price ?? null,
        age: subject.age ?? null,
        zone_type: subject.zone_type ?? null,
        road_width_label: subject.road_width_label ?? null,
        building_use: subject.building_use ?? null,
        structure_group: subject.structure_group ?? null,
        road_name_input: subject.road_name != null && subject.road_name !== "",
      };
    }
    similarity.variables_used = [...result.variables_used];
    similarity.weights_applied = { ...result.weights_applied };
    similarity.weights_ignored = [...result.weights_ignored];
    similarity.weights_customized = result.weights_customized;
    similarity.filters_applied = result.filters_applied;
    similarity.counts = result.counts;
    similarity.items = result.items.filter((item) => input.currentIds.has(item.id)).map(({ id, group, similarity: score, coverage, reasons, distances }) => ({
      id, group, similarity: score, coverage, reasons: [...reasons], distances: { ...distances },
    }));
  }
  const selectedInList = input.selectedRowId != null && input.currentIds.has(input.selectedRowId);
  const reviewed = [...input.reviewedRowIds];
  const reviewedInList = reviewed.filter((id) => input.currentIds.has(id));
  return {
    version: 1,
    list_total: input.total,
    list_loaded: input.loaded,
    list_truncated: input.truncated,
    selected_id: selectedInList ? input.selectedRowId : null,
    reviewed_ids: reviewedInList,
    selected_outside_list: input.selectedRowId != null && !selectedInList,
    reviewed_outside_list_count: reviewed.length - reviewedInList.length,
    reviewed_only: input.reviewedOnly,
    min_score: input.minScore,
    similarity,
  };
}
