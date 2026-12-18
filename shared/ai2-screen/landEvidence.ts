import type { AiContextPayload } from "../ai-assistant/aiClient";
import type { FreeStatsV2Response, PaidAnalysisRequest } from "../../frontend/src/types";

/** 토지 매트릭스 화면이 AI2에 넘기는 것: 운영 AI와 같은 화면 근거 + 서버가 다시 조회할 조건. */
export type Ai2LandEvidence = {
  context: AiContextPayload;
  queryScope: Record<string, unknown>;
};

/** 열려 있는 셀 모달의 칸(용도지역 또는 용도군 × 지목 또는 지목군). 서버가 거래 행을 다시 조회한다. */
export type Ai2LandCell = { zoneType: string; landCategory: string };

/** 조회 조건에 셀을 합친다. 셀이 없으면 조건을 그대로 돌려준다. */
export function withAi2LandCell(
  queryScope: Record<string, unknown>,
  cell: Ai2LandCell | null,
): Record<string, unknown> {
  return cell ? { ...queryScope, cell: { zone_type: cell.zoneType, land_category: cell.landCategory } } : queryScope;
}

export const AI2_LAND_INTRO = "토지 기본통계 매트릭스를 서버가 다시 계산해 사용합니다. 이미지는 저장하지 않습니다.";
export const AI2_LAND_PLACEHOLDER = "이 지역에서 단가가 높은 분류는?";
export const AI2_LAND_EMPTY = "기본 통계나 필터 분석 결과가 화면에 나온 뒤 물을 수 있습니다.";

/** 기본통계: 화면이 부른 경로와 같은 경로. 기간·축은 버튼 상태가 아니라 응답 값이다. */
export function ai2LandBasicScope(
  data: Pick<FreeStatsV2Response, "window_years" | "as_of_month" | "matrix_mode" | "row_axis">,
  upper: { level: string; code: string } | null,
  resolvedCodes: readonly string[],
): Record<string, unknown> {
  return {
    kind: "basic",
    ...(upper
      ? { route: "upper", level: upper.level, region_codes: [upper.code] }
      : { route: resolvedCodes.length === 1 ? "single" : "bulk", region_codes: [...resolvedCodes] }),
    window_years: data.window_years,
    as_of_month: data.as_of_month,
    matrix_mode: data.matrix_mode ?? "category",
    row_axis: data.row_axis ?? "zone",
  };
}

/** 필터 결과: 서버가 실행한 요청. 같은 지역이 두 번 담기지 않게 코드 목록만 보낸다. */
export function ai2LandFilteredScope(executed: PaidAnalysisRequest): Record<string, unknown> {
  const { region_selections: _selections, ...request } = executed;
  return { kind: "filtered", request };
}

type Ai2LandAnswer = {
  evidence?: {
    images?: { count?: number };
    blocks?: Array<{ name?: string; count?: number; status?: string; total?: number; sent?: number }>;
  };
  verification?: { status?: string; checked_numbers?: number; unsupported_numbers?: string[] };
};

const COMPARISON_LABEL: Record<string, string> = {
  match: "일치",
  mismatch: "불일치",
  unavailable: "대조 못 함",
};

const CELL_REASON: Record<string, string> = {
  absent: "서버 매트릭스에 없는 셀",
  big: "거래가 많아 붙이지 않음",
  timeout: "조회 시간 초과",
  failed: "조회 실패",
  empty: "셀 거래 0건",
};

/** 셀 모달이 열린 요청의 근거 상태 글. 셀이 없던 요청이면 빈 글. */
export function ai2LandCellStatus(answer: Ai2LandAnswer): string {
  const cell = answer.evidence?.blocks?.find((item) => item.name === "cell");
  if (!cell) return "";
  if (cell.status === "rows") return `셀 거래 ${(cell.sent ?? 0).toLocaleString()}/${(cell.total ?? 0).toLocaleString()}행`;
  return `셀 행 없음(${CELL_REASON[cell.status ?? ""] ?? "사유 확인 불가"})`;
}

export function ai2LandEvidenceStatus(answer: Ai2LandAnswer): string {
  const block = (name: string) => answer.evidence?.blocks?.find((item) => item.name === name);
  const cellStatus = ai2LandCellStatus(answer);
  return [
    `[근거 상태] 매트릭스 셀 ${block("matrix_cells")?.count ?? 0}개(서버 재계산)`,
    ...(cellStatus ? [cellStatus] : []),
    `화면 대조 ${COMPARISON_LABEL[block("comparison")?.status ?? ""] ?? "확인 불가"}`,
    `이미지 ${answer.evidence?.images?.count ?? 0}장`,
    `근거 일치 ${answer.verification?.checked_numbers ?? 0}개`,
    `근거 밖 ${answer.verification?.unsupported_numbers?.length ?? 0}개`,
    `검증 ${answer.verification?.status ?? "unknown"}`,
  ].join(" · ");
}
