import { useEffect, useMemo, useRef, useState } from "react";
import { contentSignature } from "../../../shared/regression-ui/signature";
import { reconcileListedInputs } from "../../../shared/regression-ui/inputs";
import { useMutation } from "@tanstack/react-query";
import { predictCommercialRegression, runCommercialCohortRegression, runCommercialRegression, predictCommercialCohortRegression } from "../api/commercialClient";
import { buildCommercialRegressionContext } from "../api/aiContext";
import type {
  CommercialAssetType,
  CommercialPredictOptions,
  CommercialRegressionPredictInputs,
  CommercialRegressionPredictResponse,
  CommercialRegressionResponse,
  RegressionModelType,
} from "../types";
import type { CommercialModalScope } from "./CommercialClusterDetailModal";
import { CollectiveRegressionResults } from "./CollectiveRegressionResults";
import type { FloorMode } from "../utils/collectiveRegressionTypes";
import AnalysisHelpPanel from "./AnalysisHelpPanel";
import {
  collectiveIntervalReading,
  outsideIntervalPhrase,
  ESTIMATE_COPY,
  LINEAR_INTERVAL_WARNING,
  StatisticalEstimateCaption,
  StatisticalEstimateRangeRow,
  StatsGlossaryHelp,
} from "@ch2/stats-glossary";
import { PublishAiContext } from "@ch2/ai-assistant/ActiveAiView";
import { recordAnalysisHistory } from "@ch2/ai-assistant/aiClient";
import {
  CH2_AI_ACTION_EVENT,
  notifyAiEngineReady,
  type AiScreenAction,
} from "@ch2/ai-assistant/aiActions";
import { COMMERCIAL_REGRESSION_HELP } from "../utils/residentialAnalysisHelp";
import {
  canRunRegression,
  isRegressionRecommended,
  regressionRunLabel,
} from "../utils/analysisGates";
import RegressionSampleHint from "./RegressionSampleHint";
import CollectiveModelRecommend from "./CollectiveModelRecommend";
import CollectiveIntervalHelp from "./CollectiveIntervalHelp";
import {
  collectiveWarningText,
  shouldAcceptIntervalResponse,
  shouldRequestIntervalPrediction,
} from "../utils/collectiveHelpPresentation";

function regionParams(scope: CommercialModalScope) {
  return scope.hasIntermediate
    ? {
        addr1: scope.addr1,
        addr2: scope.addr2,
        addr3_list: scope.guList.length ? scope.guList : undefined,
        addr4_list: scope.leafList.length ? scope.leafList : undefined,
      }
    : {
        addr1: scope.addr1,
        addr2: scope.addr2,
        addr3_list: scope.leafList.length ? scope.leafList : undefined,
      };
}

function toResultsData(data: CommercialRegressionResponse) {
  return {
    analysis: data.analysis,
    warnings: data.warnings,
    model_type: data.model_type ?? ("linear" as RegressionModelType),
    n: data.n,
    r_squared: data.r_squared,
    adj_r_squared: data.adj_r_squared,
    mape: data.mape,
    in_sample_mape: data.in_sample_mape,
    cv_mape: data.cv_mape,
    metric_basis: data.metric_basis,
    f_p_value: data.f_p_value,
    significant_count: data.significant_count,
    equation: data.equation,
    coefficients: data.coefficients,
    predict_options: data.predict_options,
    time_reference: data.time_reference,
  };
}

type CommercialVars = {
  gross_area: boolean;
  building_age: boolean;
  floor: boolean;
  zone_type: boolean;
  building_use: boolean;
  road_width: boolean;
  road_code: boolean;
  contract_period: boolean;
};

function defaultCommercialPredictInputs(
  opts: CommercialPredictOptions | null | undefined,
  vars: CommercialVars,
  isShop: boolean,
): CommercialRegressionPredictInputs {
  if (!opts) return {};
  return {
    contract_period: opts.contract_period_reference ?? undefined,
    road_code: undefined,
    zone_type: vars.zone_type ? opts.zone_type_reference ?? opts.zone_types?.[0] : undefined,
    building_use: vars.building_use ? opts.building_use_reference ?? opts.building_uses?.[0] : undefined,
    road_width_label: isShop && vars.road_width
      ? opts.road_width_reference ?? opts.road_width_labels?.[0]
      : undefined,
  };
}

function fmtInt(v: number | null | undefined) {
  if (v == null) return "—";
  return Math.round(v).toLocaleString("ko-KR");
}

function fmt(v: number | null | undefined) {
  if (v == null) return "—";
  return v.toLocaleString(undefined, { maximumFractionDigits: 1 });
}

const INTERVAL_LEVELS = [0.7, 0.8, 0.95] as const;
type IntervalLevel = (typeof INTERVAL_LEVELS)[number];
type PredictionWithSignature = CommercialRegressionPredictResponse & { inputSignature: string };

function CommercialPredictPanel({
  opts,
  vars,
  floorMode,
  isShop,
  inputs,
  setInputs,
  onPredict,
  intervalLevel,
  onIntervalLevel,
  pendingIntervalLevel,
  individualOpen,
  setIndividualOpen,
  pending,
  disabled,
  result,
  error,
}: {
  opts: CommercialPredictOptions;
  vars: CommercialVars;
  floorMode: FloorMode;
  isShop: boolean;
  inputs: CommercialRegressionPredictInputs;
  setInputs: React.Dispatch<React.SetStateAction<CommercialRegressionPredictInputs>>;
  onPredict: (level?: IntervalLevel) => void;
  intervalLevel: IntervalLevel;
  onIntervalLevel: (level: IntervalLevel) => void;
  pendingIntervalLevel?: IntervalLevel | null;
  individualOpen: boolean;
  setIndividualOpen: (open: boolean) => void;
  pending: boolean;
  disabled: boolean;
  result?: CommercialRegressionPredictResponse;
  error?: string;
}) {
  const appliedIntervalLevel = result?.interval_level ?? intervalLevel;
  return (
    <div className="rounded-lg border border-slate-200 dark:border-slate-600 bg-slate-50/50 dark:bg-slate-800/40 p-3 space-y-3">
      <p className="text-[11px] font-medium text-slate-700 dark:text-slate-200">조건별 추정 · 거래금액</p>
      <p className="text-[10px] text-slate-500 dark:text-slate-400">
        입력한 조건에서 모형이 추정한 금액입니다. 개별 물건의 적정가격을 뜻하지는 않습니다.
      </p>
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
        {opts.contract_periods && opts.contract_periods.length > 0 && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">거래시점(반기)</span>
            <select className="w-full border rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.contract_period ?? opts.contract_period_reference ?? ""}
              onChange={(e) => setInputs((p) => ({ ...p, contract_period: e.target.value }))}>
              {opts.contract_periods.map((period) => (
                <option key={period} value={period}>{period}{period === opts.contract_period_reference ? " (기준)" : ""}</option>
              ))}
            </select>
          </label>
        )}
        {vars.gross_area && opts.gross_area && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">연면적(㎡)</span>
            <input
              type="number"
              className="w-full border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.gross_area ?? ""}
              onChange={(e) =>
                setInputs((p) => ({ ...p, gross_area: e.target.value ? Number(e.target.value) : undefined }))
              }
            />
          </label>
        )}
        {vars.building_age && opts.building_age && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">연식(년)</span>
            <input
              type="number"
              className="w-full border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.building_age ?? ""}
              onChange={(e) =>
                setInputs((p) => ({ ...p, building_age: e.target.value ? Number(e.target.value) : undefined }))
              }
            />
          </label>
        )}
        {vars.floor && opts.floor && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">
              층{floorMode === "relative" && opts.max_floor != null ? ` (max ${opts.max_floor}층)` : ""}
            </span>
            <input
              type="number"
              className="w-full border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.floor ?? ""}
              onChange={(e) =>
                setInputs((p) => ({ ...p, floor: e.target.value ? Number(e.target.value) : undefined }))
              }
            />
          </label>
        )}
        {!isShop && vars.road_code && opts.road_code && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">도로폭(m)</span>
            <input
              type="number"
              className="w-full border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.road_code ?? ""}
              onChange={(e) =>
                setInputs((p) => ({ ...p, road_code: e.target.value ? Number(e.target.value) : undefined }))
              }
            />
          </label>
        )}
        {vars.zone_type && (opts.zone_types?.length ?? 0) > 0 && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">용도지역</span>
            <select
              className="w-full border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.zone_type ?? ""}
              onChange={(e) => setInputs((p) => ({ ...p, zone_type: e.target.value || undefined }))}
            >
              {opts.zone_types!.map((d) => (
                <option key={d} value={d}>
                  {d}
                  {d === opts.zone_type_reference ? " (기준)" : ""}
                </option>
              ))}
            </select>
          </label>
        )}
        {vars.building_use && (opts.building_uses?.length ?? 0) > 0 && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">건축물용도</span>
            <select
              className="w-full border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.building_use ?? ""}
              onChange={(e) => setInputs((p) => ({ ...p, building_use: e.target.value || undefined }))}
            >
              {opts.building_uses!.map((d) => (
                <option key={d} value={d}>
                  {d}
                  {d === opts.building_use_reference ? " (기준)" : ""}
                </option>
              ))}
            </select>
          </label>
        )}
        {isShop && vars.road_width && (opts.road_width_labels?.length ?? 0) > 0 && (
          <label className="space-y-0.5">
            <span className="text-slate-500 dark:text-slate-400">도로폭</span>
            <select
              className="w-full border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900"
              value={inputs.road_width_label ?? ""}
              onChange={(e) => setInputs((p) => ({ ...p, road_width_label: e.target.value || undefined }))}
            >
              {opts.road_width_labels!.map((d) => (
                <option key={d} value={d}>
                  {d}
                  {d === opts.road_width_reference ? " (기준)" : ""}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      <button type="button" className="btn btn-primary text-xs" disabled={pending || disabled} onClick={() => onPredict()}>
        {pending ? "계산 중…" : "추정값 계산"}
      </button>

      {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}

      {result && (
        <div className="rounded-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-600 p-3 space-y-2">
          {result.applied_contract_period && <p className="text-xs">적용 거래시점: {result.applied_contract_period}</p>}
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-slate-500 dark:text-slate-400 text-[10px]">
                {ESTIMATE_COPY.valueLabel}
                {result.model_type ? ` · ${result.model_type === "log" ? "로그" : "선형"}` : ""}
              </span>
              <div className="flex items-center gap-1" aria-label="범위 수준 선택">
                <span className="text-[10px] text-slate-500 dark:text-slate-400">범위 수준</span>
                {INTERVAL_LEVELS.map((level) => (
                  <button
                    key={level}
                    type="button"
                    className={`rounded border px-1.5 py-0.5 text-[10px] ${
                      intervalLevel === level
                        ? "border-indigo-500 bg-indigo-50 text-indigo-700 dark:bg-indigo-950/50 dark:text-indigo-200"
                        : "border-slate-300 text-slate-600 dark:border-slate-600 dark:text-slate-300"
                    }`}
                    aria-pressed={intervalLevel === level}
                    title={level === 0.8 ? "처음 선택은 80%입니다." : undefined}
                    onClick={() => {
                      onIntervalLevel(level);
                      if (shouldRequestIntervalPrediction(level, appliedIntervalLevel, pendingIntervalLevel)) {
                        onPredict(level);
                      }
                    }}
                  >
                    {Math.round(level * 100)}
                  </button>
                ))}
                <CollectiveIntervalHelp
                  explain={COMMERCIAL_REGRESSION_HELP}
                  level={appliedIntervalLevel}
                  unit="거래"
                />
              </div>
            </div>
            <div className="text-lg font-bold text-slate-800 dark:text-slate-100">{fmtInt(result.y_hat)}만원</div>
            <StatisticalEstimateCaption compact />
            {result.unit_price_hat != null && (
              <div className="text-[11px] text-slate-500 dark:text-slate-400">
                ㎡당 약 {fmt(result.unit_price_hat)} 만원/㎡
              </div>
            )}
          </div>
          <div className="text-[11px] space-y-1.5 text-slate-700 dark:text-slate-300">
            <StatisticalEstimateRangeRow kind="mean" level={appliedIntervalLevel} compact>
              {fmtInt(result.ci_lower)} ~ {fmtInt(result.ci_upper)}만원
            </StatisticalEstimateRangeRow>
            <p className="text-[10px] text-slate-500 dark:text-slate-400">이 조건 거래들의 평균 가격 수준 범위입니다. 개별 거래가격 범위가 아닙니다.</p>
            <details open={individualOpen} onToggle={(event) => setIndividualOpen(event.currentTarget.open)}>
              <summary className="cursor-pointer text-slate-500 dark:text-slate-400">
                개별 거래 예측범위 보기 (평균 범위보다 넓습니다)
              </summary>
              <div className="pt-1">
                <StatisticalEstimateRangeRow kind="individual" level={appliedIntervalLevel} compact>
                  {fmtInt(result.pi_lower)} ~ {fmtInt(result.pi_upper)}만원
                </StatisticalEstimateRangeRow>
                <p className="text-[10px] text-slate-500 dark:text-slate-400">{outsideIntervalPhrase(appliedIntervalLevel, "거래")}</p>
              </div>
            </details>
          </div>
          {result.model_type === "linear" && <p className="text-[10px] text-amber-700 dark:text-amber-300">{LINEAR_INTERVAL_WARNING}</p>}
          {result.warnings.map((w) => (
            <p key={w} className="text-[10px] text-amber-700 dark:text-amber-300">
              {collectiveWarningText(w)}
            </p>
          ))}
          <p className="text-[10px] text-slate-500 dark:text-slate-400">회귀모형의 통계적 참고값이며 감정평가액이 아닙니다.</p>
          <details>
            <summary className="cursor-pointer text-[10px] text-slate-500 dark:text-slate-400">범위를 읽는 법 · 상세 주의사항</summary>
            <ul className="mt-1 list-disc space-y-1 pl-4 text-[10px] text-slate-500 dark:text-slate-400">
              {collectiveIntervalReading("거래").map((item) => <li key={item}>{item}</li>)}
              {result.warnings.map((w) => <li key={`server-${w}`}>{collectiveWarningText(w)}</li>)}
            </ul>
          </details>
        </div>
      )}
    </div>
  );
}

export default function CommercialRegressionPanel({
  clusterKey,
  scope,
  isShop,
  count,
  cohortKeys,
  analysisPeriod,
}: {
  clusterKey: string;
  scope: CommercialModalScope;
  isShop: boolean;
  count: number;
  cohortKeys?: string[];
  analysisPeriod?: {
    contract_year_from?: number;
    contract_year_to?: number;
    contract_date_from?: string;
    contract_date_to?: string;
  };
}) {
  const useCohort = (cohortKeys?.length ?? 0) > 1;
  const keys = useCohort ? cohortKeys! : [clusterKey];
  const canRun = useCohort || canRunRegression(count);
  const recommended = useCohort || isRegressionRecommended(count);
  const [excludeOutliers, setExcludeOutliers] = useState(false);
  const [floorMode, setFloorMode] = useState<FloorMode>(isShop ? "shop" : "factory");
  const [floorAdvanced, setFloorAdvanced] = useState(false);
  const [modelType, setModelType] = useState<RegressionModelType>("linear");
  const [vars, setVars] = useState<CommercialVars>({
    gross_area: true,
    building_age: true,
    floor: true,
    zone_type: true,
    building_use: true,
    road_width: isShop,
    road_code: !isShop,
    contract_period: true,
  });
  const [predictInputs, setPredictInputs] = useState<CommercialRegressionPredictInputs>({});
  const [intervalLevel, setIntervalLevel] = useState<IntervalLevel>(0.8);
  const [pendingIntervalLevel, setPendingIntervalLevel] = useState<IntervalLevel | null>(null);
  const selectedIntervalLevelRef = useRef<IntervalLevel>(intervalLevel);
  const pendingIntervalLevelRef = useRef<IntervalLevel | null>(null);
  const [individualOpen, setIndividualOpen] = useState(false);
  const selectedBlocks = useMemo(
    () => (Object.keys(vars) as (keyof CommercialVars)[]).filter((key) => Boolean(vars[key])),
    [vars],
  );

  const regressionBody = useMemo(
    () => ({
      ...regionParams(scope),
      contract_year_from: scope.yearFrom === "" ? undefined : scope.yearFrom,
      contract_year_to: scope.yearTo === "" ? undefined : scope.yearTo,
      ...(analysisPeriod ?? {}),
      exclude_outliers_iqr: excludeOutliers,
      model_type: modelType,
      variables: { ...vars, floor_mode: floorMode },
    }),
    [scope, analysisPeriod, excludeOutliers, modelType, vars, floorMode],
  );

  const requestSignature = contentSignature({ body: regressionBody, keys, assetType: scope.assetType });
  const regM = useMutation({
    mutationFn: async () => {
      const signature = requestSignature;
      const data = await (useCohort
        ? runCommercialCohortRegression({
            cluster_keys: keys,
            asset_type:
              scope.assetType === "all" || scope.assetType.includes(",")
                ? undefined
                : (scope.assetType as CommercialAssetType),
            ...regressionBody,
          })
        : runCommercialRegression(clusterKey, regressionBody));
      return { ...data, requestSignature: signature };
    },
  });

  const conditionsChanged = Boolean(regM.data && regM.data.requestSignature !== requestSignature);
  const predictionSignature = contentSignature({
    requestSignature,
    inputs: predictInputs,
    model: regM.data?.analysis?.model_signature,
  });
  const predictM = useMutation({
    mutationFn: async (requestedLevel?: IntervalLevel) => {
      if (conditionsChanged) throw new Error("분석 조건이 바뀌었습니다. 아래 결과는 이전 조건으로 계산했습니다.");
      const level = requestedLevel ?? intervalLevel;
      const signature = contentSignature({
        requestSignature,
        inputs: predictInputs,
        model: regM.data?.analysis?.model_signature,
      });
      const body = {
        ...regressionBody,
        expected_model_signature: regM.data?.analysis?.model_signature,
        model_type: regM.data?.model_type ?? modelType,
        inputs: predictInputs,
        interval_level: level,
      };
      const data = await (useCohort
        ? predictCommercialCohortRegression({
            cluster_keys: keys,
            asset_type:
              scope.assetType === "all" || scope.assetType.includes(",")
                ? undefined
                : (scope.assetType as CommercialAssetType),
            ...body,
          })
        : predictCommercialRegression(clusterKey, body));
      return { ...data, inputSignature: signature };
    },
  });
  const [lastPrediction, setLastPrediction] = useState<PredictionWithSignature>();
  const requestPrediction = (requestedLevel?: IntervalLevel) => {
    const level = requestedLevel ?? selectedIntervalLevelRef.current;
    pendingIntervalLevelRef.current = level;
    setPendingIntervalLevel(level);
    predictM.mutate(level);
  };
  useEffect(() => {
    const response = predictM.data;
    if (!response) return;
    const selectedLevel = selectedIntervalLevelRef.current;
    if (!shouldAcceptIntervalResponse(response.interval_level, selectedLevel)) {
      if (pendingIntervalLevelRef.current !== selectedLevel) {
        pendingIntervalLevelRef.current = selectedLevel;
        setPendingIntervalLevel(selectedLevel);
        predictM.mutate(selectedLevel);
      }
      return;
    }
    pendingIntervalLevelRef.current = null;
    setPendingIntervalLevel(null);
    setLastPrediction(response);
  }, [predictM.data]);

  // 입력·적합 모형이 바뀌면 이전 요청의 오류와 진행 상태도 무효화한다.
  const resetPrediction = predictM.reset;
  useEffect(() => {
    resetPrediction();
    pendingIntervalLevelRef.current = null;
    setPendingIntervalLevel(null);
    setLastPrediction(undefined);
  }, [predictionSignature, resetPrediction]);
  const cohortKeySig = keys.join("|");
  useEffect(() => {
    regM.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- cluster 구성이 바뀌면 이전 식은 무효
  }, [cohortKeySig]);

  useEffect(() => {
    predictM.reset();
    if (regM.data?.predict_options) {
      const defaults = defaultCommercialPredictInputs(regM.data.predict_options, vars, isShop);
      const opts = regM.data.predict_options;
      setPredictInputs(current => reconcileListedInputs(defaults, current, {
        contract_period: opts.contract_periods ?? [], zone_type: opts.zone_types ?? [],
        building_use: opts.building_uses ?? [], road_width_label: opts.road_width_labels ?? [],
      }));
    }
  }, [regM.data]);

  const aiRegressionContext = useMemo(() => {
    if (!regM.data) return null;
    const context = buildCommercialRegressionContext(regM.data, {
      regionLabel: regM.data.display_label,
      assetType: isShop ? "collective_shop" : "collective_factory",
      cohort: useCohort,
    });
    context.facts = { ...context.facts, conditions_changed: conditionsChanged,
      result_state: conditionsChanged ? "previous_conditions" : "current" };
    return context;
  }, [regM.data, isShop, useCohort, conditionsChanged]);

  const publishedAiContext = useMemo(
    () =>
      aiRegressionContext ?? {
        app: "collective" as const,
        panel: "CommercialRegressionPanel",
        purpose: "statistics" as const,
        scope: { asset_type: isShop ? "collective_shop" : "collective_factory" },
        facts: { cohort: (cohortKeys?.length ?? 0) > 1 },
      },
    [aiRegressionContext, isShop, cohortKeys],
  );

  useEffect(() => {
    if (!aiRegressionContext) return;
    notifyAiEngineReady(recordAnalysisHistory(aiRegressionContext));
  }, [aiRegressionContext]);

  useEffect(() => {
    const on = (e: Event) => {
      const a = (e as CustomEvent<AiScreenAction>).detail;
      if (a?.kind !== "run_engine") return;
      if (!canRun) return;
      regM.mutate();
    };
    window.addEventListener(CH2_AI_ACTION_EVENT, on);
    return () => window.removeEventListener(CH2_AI_ACTION_EVENT, on);
  }, [canRun]);

  const varOptions = (
    [
      ["gross_area", "연면적"],
      ["building_age", "연식"],
      ["floor", "층"],
      ["zone_type", "용도지역"],
      ["building_use", "건축물용도"],
      ...(isShop ? ([["road_width", "도로폭"]] as const) : ([["road_code", "도로폭(m)"]] as const)),
      ["contract_period", "거래시점(반기)"],
    ] as const
  );

  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-2">
        <p className="text-[11px] font-medium text-slate-700 dark:text-slate-200">회귀 분석</p>
        <div className="flex items-center gap-2 shrink-0">
          <PublishAiContext context={publishedAiContext} />
          {regM.data?.explain ? (
            <AnalysisHelpPanel explain={regM.data.explain} />
          ) : (
            <AnalysisHelpPanel explain={COMMERCIAL_REGRESSION_HELP} />
          )}
        </div>
      </div>

      {useCohort && (
        <p className="text-[10px] text-indigo-700 dark:text-indigo-300 bg-indigo-50 dark:bg-indigo-950/40 border border-indigo-100 dark:border-indigo-900 rounded px-2 py-1.5">
          {keys.length}개 cluster 통합. 변수를 고른 뒤 「
          {regM.data ? "통합 회귀 다시 실행" : "통합 회귀 실행"}」을 누르세요.
        </p>
      )}

      <RegressionSampleHint useCohort={useCohort} countTotal={count} />

      <p className="text-[10px] text-slate-500 dark:text-slate-400">
        변수가 시세에 어떤 방향·크기로 작용하는지 탐색합니다. 기본은 선형(만원). % 해석은 로그 옵션.
        거래시점(반기)은 기본으로 켜 두고 끌 수 있습니다. 층 % 지수는 「효용지수」 탭을 참고하세요.
        도로(cluster) 내 거래만 사용합니다.
      </p>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        {varOptions.map(([key, label]) => (
          <label key={key} className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={vars[key as keyof CommercialVars]}
              onChange={(e) => setVars((v) => ({ ...v, [key]: e.target.checked }))}
            />
            {label}
          </label>
        ))}
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={modelType === "log"}
            onChange={(e) => setModelType(e.target.checked ? "log" : "linear")}
          />
          <span className="inline-flex items-center gap-0.5">
            로그(% 해석)
            <StatsGlossaryHelp termId="log_model" size="xs" />
            <span className="text-[10px] text-slate-500">금액만 로그. 연면적은 그대로.</span>
          </span>
        </label>
      </div>

      {vars.floor && (
        <div className="text-xs space-y-1">
          <span className="text-slate-600 dark:text-slate-400 font-medium">
            {isShop ? "층 구간 · 상가(지하·1·2·저·중·고·초고) 기본" : "층 구간 · 지하·1·2·3층 이상 기본"}
          </span>
          {!floorAdvanced ? (
            <button
              type="button"
              className="text-[11px] text-indigo-700 dark:text-indigo-400 underline"
              onClick={() => setFloorAdvanced(true)}
            >
              고급: 층 형식 변경
            </button>
          ) : (
            <select
              className="border border-slate-200 dark:border-slate-600 rounded px-2 py-1 bg-white dark:bg-slate-900 w-full max-w-md"
              value={floorMode}
              onChange={(e) => setFloorMode(e.target.value as FloorMode)}
            >
              {isShop ? (
                <option value="shop">상가 층 (지하·1·2·저·중·고·초고)</option>
              ) : (
                <option value="factory">공장·창고 (지하·1·2·3층 이상)</option>
              )}
              <option value="dummy">개별 층 더미</option>
              <option value="grouped">절대 구간 (1–5 / 6–15 / 16+)</option>
              <option value="linear">층 선형</option>
            </select>
          )}
        </div>
      )}

      <label className="flex items-center gap-2 text-xs">
        <input type="checkbox" checked={excludeOutliers} onChange={(e) => setExcludeOutliers(e.target.checked)} />
        IQR 이상치 제외
      </label>

      <button
        type="button"
        className="btn btn-primary text-xs"
        disabled={regM.isPending || !canRun}
        onClick={() => regM.mutate()}
      >
        {regressionRunLabel({
          pending: regM.isPending,
          useCohort,
          hasResult: Boolean(regM.data),
          canRun,
          recommended,
        })}
      </button>

      {regM.isError && (
        <p className="text-xs text-red-600">
          {(regM.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ?? "회귀 실패"}
        </p>
      )}
      {regM.data && conditionsChanged && (
        <p className="text-[10px] text-amber-700 dark:text-amber-300">
          분석 조건이 바뀌었습니다. 아래 결과는 이전 조건으로 계산했습니다.
        </p>
      )}
      {regM.data && (
        <CollectiveRegressionResults
          data={toResultsData(regM.data)}
          modelType={modelType}
          logNote="금액만 로그입니다. 연면적은 그대로입니다."
        />
      )}

      {regM.data?.predict_options && (
        <CommercialPredictPanel
          opts={regM.data.predict_options}
          vars={vars}
          floorMode={floorMode}
          isShop={isShop}
          inputs={predictInputs}
          setInputs={setPredictInputs}
          intervalLevel={intervalLevel}
          onPredict={requestPrediction}
          onIntervalLevel={(level) => {
            selectedIntervalLevelRef.current = level;
            setIntervalLevel(level);
          }}
          pendingIntervalLevel={pendingIntervalLevel}
          individualOpen={individualOpen}
          setIndividualOpen={setIndividualOpen}
          pending={predictM.isPending}
          disabled={conditionsChanged || regM.isPending}
          result={
            !conditionsChanged &&
            !regM.isPending &&
            lastPrediction?.inputSignature === predictionSignature
              ? lastPrediction
              : undefined
          }
          error={
            predictM.isError
              ? String(
                  (predictM.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
                    "예측 실패",
                )
              : undefined
          }
        />
      )}
      {regM.data && (
        <CollectiveModelRecommend
          candidates={regM.data.model_candidates}
          selectedType={modelType}
          selectedBlocks={selectedBlocks}
          selectionN={regM.data.n}
          datasetNote="이 도로와 추가한 cluster의 거래만 사용합니다."
          onAdopt={(pick) => {
            setModelType(pick.modelType);
            setVars((prev) => {
              const next = { ...prev };
              (Object.keys(next) as (keyof CommercialVars)[]).forEach((key) => {
                next[key] = pick.blocks.includes(key);
              });
              return next;
            });
          }}
        />
      )}
    </div>
  );
}
