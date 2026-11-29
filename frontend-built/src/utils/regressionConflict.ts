/** 409 서명 불일치만 서버 문구로 바꾼다. 다른 상태 코드는 건드리지 않는다. */

export const RERUN_REGRESSION_HINT = "모형 탐색을 다시 실행하세요.";

type ConflictError = {
  response?: { status?: number; data?: { detail?: unknown } };
};

export function conflictDetail(error: unknown): string | null {
  const response = (error as ConflictError | null)?.response;
  if (response?.status !== 409) return null;
  const detail = response.data?.detail;
  return typeof detail === "string" && detail.trim() ? detail : null;
}
