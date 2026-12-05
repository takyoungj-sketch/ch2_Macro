import clsx from "clsx";
import type {
  BuiltTransactionRow,
  SimilarityItem,
  SimilarityResponse,
  SimilaritySubject,
  SimilarityWeightKey,
} from "../types";
import {
  SUBJECT_FIELD_BY_WEIGHT,
  formatWeightPercent,
} from "../utils/similarity";

const LABELS: Record<SimilarityWeightKey, string> = {
  land_area: "대지면적",
  gross_area: "연면적",
  land_price: "개별공시지가",
  age: "경과연수",
  zone: "용도지역",
  road_grade: "도로 폭",
  use: "건물용도",
  structure: "구조",
  road_name: "도로명",
};

function candidateValue(row: BuiltTransactionRow, item: SimilarityItem, key: SimilarityWeightKey): string | number | null {
  if (key === "land_area") return row.land_area ?? null;
  if (key === "gross_area") return row.gross_area ?? null;
  if (key === "land_price") return row.assessed_land_price ?? null;
  if (key === "age") return item.age;
  if (key === "zone") return row.zone_type?.trim() || null;
  if (key === "road_grade") return row.road_width_label?.trim() || null;
  if (key === "use") return row.building_use?.trim() || null;
  if (key === "structure") return row.structure_group?.trim() || null;
  return row.road_name?.trim() || null;
}

function displayValue(value: string | number | null, key: SimilarityWeightKey): string {
  if (value == null || value === "") return "자료 없음";
  if (typeof value === "number") {
    return `${value.toLocaleString("ko-KR", { maximumFractionDigits: 1 })}${key === "age" ? "년" : key === "land_price" ? "원/㎡" : "㎡"}`;
  }
  return value;
}

function differenceText(
  key: SimilarityWeightKey,
  subject: string | number | null,
  candidate: string | number | null,
  distance: number,
): string {
  if (key === "age" && typeof subject === "number" && typeof candidate === "number") {
    return `대상 ${subject.toLocaleString("ko-KR")}년 / 거래 당시 ${candidate.toLocaleString("ko-KR")}년`;
  }
  if ((key === "land_area" || key === "gross_area" || key === "land_price") &&
      typeof subject === "number" && typeof candidate === "number" &&
      subject > 0 && candidate > 0) {
    const ratio = Math.max(subject, candidate) / Math.min(subject, candidate);
    return `차이 ${ratio.toFixed(2)}배`;
  }
  if (key === "road_grade") return distance === 0 ? "같음" : `${Math.round(distance * 3)}단계 차이`;
  if (key === "zone") {
    return distance === 0 ? "같음" : distance < 1 ? "같은 대분류" : "다름";
  }
  if (key === "use" || key === "structure" || key === "road_name") {
    return distance === 0 ? "같음" : distance < 1 ? "비슷한 묶음" : "다름";
  }
  return `차이 ${Math.round(distance * 100)}%`;
}

export default function SimilarityPopover({
  row,
  item,
  response,
  onClose,
}: {
  row: BuiltTransactionRow;
  item: SimilarityItem;
  response: SimilarityResponse;
  onClose: () => void;
}) {
  const subject: Partial<SimilaritySubject> = response.calculation_snapshot?.subject ?? {};
  const variables = response.variables_used;
  const comparable = Object.keys(item.distances).length;
  const weightTotal = variables.reduce((sum, key) => sum + (response.weights_requested[key] ?? 1), 0);
  const comparableWeight = variables.reduce(
    (sum, key) => sum + (item.distances[key] != null ? response.weights_requested[key] ?? 1 : 0),
    0,
  );
  return (
    <div
      className="fixed inset-0 z-[150] flex items-start justify-end bg-slate-950/10 p-4"
      role="dialog"
      aria-label="유사도 비교 상세"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="mt-14 max-h-[calc(100vh-7rem)] w-[min(31rem,calc(100vw-2rem))] overflow-y-auto rounded-xl border border-slate-200 bg-white p-4 text-slate-700 shadow-2xl dark:border-slate-600 dark:bg-slate-900 dark:text-slate-200">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold">유사도 비교 상세 · 거래 {row.id}</h2>
            <p className="mt-1 text-[11px] text-slate-500">
              {item.similarity == null ? "점수 없음" : `유사도 ${item.similarity}점`} · {item.group === "normal" ? "일반" : item.group === "low_coverage" ? "정보 부족" : "조건 밖"}
            </p>
          </div>
          <button type="button" onClick={onClose} className="text-lg leading-none text-slate-400" aria-label="닫기">×</button>
        </div>

        <div className="mt-3 rounded-lg bg-slate-50 p-2 text-[11px] dark:bg-slate-800/70">
          비교 충족률 {comparable}/{variables.length} 항목(가중 {formatWeightPercent(weightTotal ? comparableWeight / weightTotal : 0)})
          {item.age_from_ledger && <span className="ml-2 text-slate-500">연식 보강: 대장 사용승인연도로 계산</span>}
          {row.assessed_land_price != null && (
            <span className="ml-2 text-slate-500">
              공시지가: {row.assessed_land_price_year ?? "기준연도 미제공"}년 공시지가
            </span>
          )}
        </div>

        <div className="mt-3 space-y-2">
          {variables.map((key) => {
            const distance = item.distances[key];
            const subjectValue = subject[SUBJECT_FIELD_BY_WEIGHT[key]];
            const rowValue = candidateValue(row, item, key);
            return (
              <div key={key} className="rounded-lg border border-slate-100 p-2 text-[11px] dark:border-slate-700">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium">{LABELS[key]}</span>
                  <span className="text-slate-400">{formatWeightPercent(response.weights_applied[key] ?? 0)}</span>
                </div>
                <div className="mt-1 grid grid-cols-[1fr_auto] gap-x-2 gap-y-0.5">
                  <span>대상 {displayValue(subjectValue as string | number | null, key)}</span>
                  <span>거래 {displayValue(rowValue, key)}</span>
                  {distance == null ? (
                    <span className="col-span-2 text-slate-400">비교할 거래값이 없어 이 항목은 점수에 반영하지 않았습니다.</span>
                  ) : (
                    <>
                      <span className="col-span-2 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-700">
                        <span className={clsx("block h-full rounded-full", distance <= 0.2 ? "bg-emerald-500" : distance <= 0.4 ? "bg-amber-400" : "bg-slate-400")} style={{ width: `${Math.max(0, Math.min(100, (1 - distance) * 100))}%` }} />
                      </span>
                      <span className="col-span-2 text-[10px] text-slate-400">
                        {differenceText(key, subjectValue as string | number | null, rowValue, distance)}
                      </span>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        {item.reasons.length > 0 && (
          <p className="mt-3 text-[11px] text-slate-500">
            {item.group === "excluded" ? "조건 밖" : "결측 이유"}: {item.reasons.join(", ")}
          </p>
        )}
        {!row.match_tier?.trim() && <p className="mt-1 text-[11px] text-slate-500">대장 미연결 후보입니다.</p>}
        <p className="mt-3 border-t border-slate-100 pt-2 text-[11px] leading-4 text-slate-500 dark:border-slate-700">
          유사도는 입력한 항목이 얼마나 비슷한지 보여 주는 참고 점수입니다. 가격이 적정한지를 뜻하지 않습니다.
        </p>
      </div>
    </div>
  );
}
