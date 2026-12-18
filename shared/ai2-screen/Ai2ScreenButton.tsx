// @ts-nocheck — shared 패키지는 각 frontend의 node_modules에서 타입을 해석한다.
import { useEffect, useRef, useState, type ChangeEvent, type ClipboardEvent } from "react";
import type { AiContextPayload } from "../ai-assistant/aiClient";
import { renderAnswerMarkdown, type NumberSpan } from "./answerMarkdown";
import type { Ai2TransactionView } from "./transactionEvidence";

type Ai2Response = {
  answer: string;
  evidence?: {
    transactions?: { total?: number; sent?: number; screen_query?: number; fit?: number };
    images?: { count?: number };
    blocks?: Array<{ name?: string; count?: number; status?: string }>;
  };
  verification?: {
    status?: string;
    checked_numbers?: number;
    unsupported_numbers?: string[];
    number_spans?: NumberSpan[];
    items?: Array<{ message?: string; status?: string }>;
  };
  usage?: { prompt_tokens?: number; completion_tokens?: number; estimated_krw?: number; elapsed_ms?: number; budget_warning?: boolean };
  row_lookup?: Record<string, {
    contract_date?: string | null;
    price?: number | null;
    gross_area?: number | null;
    land_area?: number | null;
    building_use?: string | null;
    transaction_type?: string | null;
    region?: string | null;
    lot_number?: string | null;
    partial_ownership?: string | null;
  }>;
};

const MAX_IMAGES = 4;
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const API_TOKEN = (import.meta.env.VITE_API_TOKEN ?? "").trim();

export default function Ai2ScreenButton({
  context,
  queryScope,
  transactionView,
  intro = "복합 회귀 화면의 서버 근거와 거래 행을 사용합니다. 이미지는 저장하지 않습니다.",
  placeholder = "이상해 보이는 거래가 있어?",
  evidenceStatus,
  showRowTable = true,
  emptyNotice,
}: {
  context: AiContextPayload | null;
  queryScope: Record<string, unknown>;
  transactionView?: Ai2TransactionView | null;
  intro?: string;
  placeholder?: string;
  /** 답 아래 근거 상태 글. 없으면 복합 회귀 화면의 거래 행 상태. */
  evidenceStatus?: (answer: Ai2Response) => string;
  showRowTable?: boolean;
  /** 화면 근거가 아직 없을 때의 안내. 주면 근거가 생길 때까지 묻기를 막는다. */
  emptyNotice?: string;
}) {
  const [enabled, setEnabled] = useState(false);
  const [open, setOpen] = useState(false);
  const [question, setQuestion] = useState("");
  const [images, setImages] = useState<File[]>([]);
  const [answer, setAnswer] = useState<Ai2Response | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let active = true;
    void fetch("/api/lab/ai2/status", { headers: API_TOKEN ? { "X-Api-Token": API_TOKEN } : undefined })
      .then((response) => {
        if (active) setEnabled(response.ok);
      })
      .catch(() => {
        if (active) setEnabled(false);
      });
    return () => {
      active = false;
    };
  }, []);

  function addImages(next: File[]) {
    const valid = next.filter(
      (file) =>
        (file.type === "image/png" || file.type === "image/jpeg") &&
        file.size <= MAX_IMAGE_BYTES,
    );
    setImages((previous) => [...previous, ...valid].slice(0, MAX_IMAGES));
  }

  function onFileChange(event: ChangeEvent<HTMLInputElement>) {
    addImages(Array.from(event.target.files ?? []));
    event.target.value = "";
  }

  function onPaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    const pasted = Array.from(event.clipboardData.items)
      .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
      .map((item) => item.getAsFile())
      .filter((file): file is File => Boolean(file));
    if (pasted.length > 0) {
      event.preventDefault();
      addImages(pasted);
    }
  }

  async function ask() {
    if (!context || !question.trim()) return;
    setBusy(true);
    setError("");
    setAnswer(null);
    const body = new FormData();
    body.append("question", question.trim());
    body.append("context_json", JSON.stringify(context));
    body.append("query_scope_json", JSON.stringify(queryScope));
    images.forEach((file) => body.append("images", file, file.name));
    if (transactionView) {
      // AI2-009: 5,000건 상태는 폼 필드 1MB 상한을 넘을 수 있어 JSON 파일 파트로 보낸다.
      body.append("transaction_view", new Blob([JSON.stringify(transactionView)], { type: "application/json" }), "transaction_view.json");
    }
    try {
      const response = await fetch("/api/lab/ai2/ask", {
        method: "POST",
        headers: API_TOKEN ? { "X-Api-Token": API_TOKEN } : undefined,
        body,
      });
      if (!response.ok) throw new Error(await response.text());
      setAnswer((await response.json()) as Ai2Response);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "AI2 요청에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  }

  const comparisonRows = Object.entries(answer?.row_lookup ?? {});
  if (!enabled) return null;
  return (
    <>
      <button type="button" className="btn btn-ghost shrink-0" onClick={() => setOpen(true)}>
        AI2
      </button>
      {open ? (
        <div
          role="dialog"
          aria-label="AI2 화면 분석"
          // 셀 모달(z-130) 위에 보이고, 모달 껍데기가 이 패널 클릭을 바깥 클릭으로 보지 않게 운영 AI와 같은 표시를 단다.
          data-ch2-ai
          className="fixed right-4 top-20 z-[140] max-h-[calc(100vh-6rem)] w-[min(34rem,90vw)] min-w-[480px] max-[520px]:min-w-0 overflow-y-auto rounded border border-slate-200 bg-white p-3 text-sm shadow dark:border-slate-600 dark:bg-slate-800"
        >
          <div className="mb-2 flex items-center justify-between gap-2">
            <strong>AI2 화면 분석</strong>
            <button type="button" className="btn btn-ghost text-xs" onClick={() => setOpen(false)}>
              닫기
            </button>
          </div>
          <p className="mb-2 text-xs text-slate-500">
            {intro}
          </p>
          {emptyNotice && !context ? <p className="mb-2 text-xs text-amber-700">{emptyNotice}</p> : null}
          <textarea
            className="input mb-2 w-full"
            rows={3}
            value={question}
            placeholder={placeholder}
            onChange={(event) => setQuestion(event.target.value)}
            onPaste={onPaste}
          />
          <div className="mb-2 flex items-center gap-2">
            <input ref={inputRef} type="file" accept="image/png,image/jpeg" multiple hidden onChange={onFileChange} />
            <button type="button" className="btn btn-ghost text-xs" onClick={() => inputRef.current?.click()}>
              파일 선택
            </button>
            <span className="text-xs text-slate-500">{images.length}/4장</span>
            {images.length > 0 ? (
              <button type="button" className="btn btn-ghost text-xs" onClick={() => setImages([])}>
                첨부 지우기
              </button>
            ) : null}
          </div>
          <button type="button" className="btn btn-primary text-xs" disabled={busy || !question.trim() || (Boolean(emptyNotice) && !context)} onClick={() => void ask()}>
            {busy ? "분석 중" : "묻기"}
          </button>
          {error ? <pre className="mt-2 whitespace-pre-wrap text-xs text-red-600">{error}</pre> : null}
          {answer ? (
            <div className="mt-3 space-y-2 border-t border-slate-200 pt-2 dark:border-slate-600">
              {(answer.verification?.items ?? []).map((item, index) => (
                <p key={index} className="text-xs text-amber-700">
                  {item.message}
                </p>
              ))}
              <div>{renderAnswerMarkdown(answer.answer, answer.verification?.number_spans)}</div>
              <p className="text-xs text-slate-500">
                {evidenceStatus ? evidenceStatus(answer) : (
                  <>
                    [근거 상태] 거래 행 {answer.evidence?.transactions?.sent ?? 0}/{answer.evidence?.transactions?.total ?? 0}건 · 화면 조회{" "}
                    {answer.evidence?.transactions?.screen_query ?? "확인 불가"}건 · 적합{" "}
                    {answer.evidence?.transactions?.fit ?? "확인 불가"}건 · 이미지{" "}
                    {answer.evidence?.images?.count ?? 0}장 · 근거 일치 {answer.verification?.checked_numbers ?? 0}개 · 대조표 거래{" "}
                    {comparisonRows.length}건 · 근거 밖 {answer.verification?.unsupported_numbers?.length ?? 0}개 · 검증{" "}
                    {answer.verification?.status ?? "unknown"}
                  </>
                )}
              </p>
              <p className="text-xs text-slate-400">
                {answer.usage?.prompt_tokens ?? 0} tokens · {answer.usage?.estimated_krw ?? 0}원 ·{" "}
                {answer.usage?.elapsed_ms ?? 0}ms
              </p>
              {showRowTable ? (
              <details open className="rounded border border-slate-200 p-2 dark:border-slate-600">
                <summary className="cursor-pointer text-xs font-medium">
                  대조표 거래 {comparisonRows.length}건
                </summary>
                {comparisonRows.length > 0 ? (
                  <div className="mt-2 overflow-x-auto">
                    <table className="min-w-full text-xs">
                      <thead>
                        <tr className="text-left text-slate-500">
                          <th className="pr-2">번호</th>
                          <th className="pr-2">계약일</th>
                          <th className="pr-2">금액(만원)</th>
                          <th className="pr-2">연면적</th>
                          <th className="pr-2">대지면적</th>
                          <th className="pr-2">용도</th>
                          <th className="pr-2">거래유형</th>
                          <th className="pr-2">지분</th>
                          <th>소재지</th>
                        </tr>
                      </thead>
                      <tbody>
                        {comparisonRows.map(([rowNo, row]) => (
                          <tr key={rowNo} className="border-t border-slate-100 dark:border-slate-700">
                            <td className="pr-2">{rowNo}</td>
                            <td className="pr-2">{row.contract_date ?? "—"}</td>
                            <td className="pr-2">{row.price ?? "—"}</td>
                            <td className="pr-2">{row.gross_area ?? "—"}</td>
                            <td className="pr-2">{row.land_area ?? "—"}</td>
                            <td className="pr-2">{row.building_use ?? "—"}</td>
                            <td className="pr-2">{row.transaction_type ?? "—"}</td>
                            <td className="pr-2">{row.partial_ownership ?? "—"}</td>
                            <td>{[row.region, row.lot_number].filter(Boolean).join(" ") || "—"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="mt-2 text-xs text-slate-500">대조표에 표시할 거래가 없습니다.</p>
                )}
              </details>
              ) : null}
              {answer.usage?.budget_warning ? (
                <p className="text-xs text-amber-700">월 비용 5,000원 경고 구간입니다.</p>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </>
  );
}

