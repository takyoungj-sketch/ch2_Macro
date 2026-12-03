import { useEffect, useMemo, useRef, useState } from "react";
import AnalysisSummary, { primaryCaution } from "../../../shared/regression-ui/AnalysisSummary";
import { DetailAnalysis, SummaryHeading } from "../../../shared/regression-ui/ReadingLayout";
import ValidationStatus from "../../../shared/regression-ui/ValidationStatus";
import { contentSignature } from "../../../shared/regression-ui/signature";
import { formatProbability, formatStatistic } from "../../../shared/regression-ui/format";
import { PublishAiContext } from "@ch2/ai-assistant/ActiveAiView";
import { buildRegionalRegressionContext } from "../api/aiContext";
import { useMutation, useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import {
  fetchAptTwins,
  predictRegionalRegression,
  runRegionalRegression,
  type AptTwinPlace,
  type FunnelStep,
  type RegionalRegressionPredictInputs,
  type RegionalRegressionRunRequest,
  type RegionalRegressionVariables,
  type SampleBreakdown,
  type FittedBuildingRow,
  type NewBuildAge0Gap,
} from "../api/regionalRegressionClient";
import type { StatsWindowYears } from "./StatsWindowToggle";
import CollectiveRegressionEquation from "./CollectiveRegressionEquation";
import ZoneCaution from "./ZoneCaution";
import CollectiveModelRecommend from "./CollectiveModelRecommend";
import DraggableModalShell from "./DraggableModalShell";
import {
  collectiveIntervalReading,
  outsideIntervalPhrase,
  ESTIMATE_COPY,
  LINEAR_INTERVAL_WARNING,
  MetricWithHelp,
  StatisticalEstimateCaption,
  StatisticalEstimateRangeRow,
} from "@ch2/stats-glossary";
import AnalysisHelpPanel from "./AnalysisHelpPanel";
import { ASSET_LABELS } from "../types";
import { parseResidentialAssetKinds } from "../utils/residentialAssetTypes";
import { countSignificantCoefficients } from "../utils/collectiveRegressionFormat";
import {
  shouldAcceptIntervalResponse,
  shouldRequestIntervalPrediction,
} from "../utils/collectiveHelpPresentation";
import { APT_TWIN_REGION_HELP } from "../utils/residentialAnalysisHelp";
import { FLAT_SIDO_ADDR2_TOKEN } from "../utils/flatSidoRegion";
import CollectiveIntervalHelp from "./CollectiveIntervalHelp";

type Props = {
  addr1: string;
  addr2: string;
  hasIntermediate: boolean;
  guList: string[];
  leafList: string[];
  regionCodes?: string[];
  regionCodeLevel?: "eupmyeondong" | "beopjungri";
  regionAddrs?: string[];
  windowYears: StatsWindowYears;
  assetType: string;
  onClose: () => void;
};

function regressionKinds(assetType: string) {
  return parseResidentialAssetKinds(assetType).filter((k) => k !== "presale");
}

const VIRTUAL_KEY = "__virtual__";
const INTERVAL_LEVELS = [0.7, 0.8, 0.95] as const;
type IntervalLevel = (typeof INTERVAL_LEVELS)[number];
type RegionalPredictionWithSignature = Awaited<ReturnType<typeof predictRegionalRegression>> & { inputSignature: string };

function emptyPredictInputs(): RegionalRegressionPredictInputs {
  return {};
}

function inputsFromFitted(row: FittedBuildingRow): RegionalRegressionPredictInputs {
  return {
    households: row.households ?? undefined,
    max_floor: row.max_floor ?? undefined,
    building_age: row.building_age ?? undefined,
    parking_per_household: row.parking_per_household ?? undefined,
    assessed_land_price: row.assessed_land_price ?? undefined,
    asset_type: row.asset_type ?? undefined,
    structure_group: row.structure_group ?? undefined,
    builder_group: row.builder_group ?? undefined,
    region_group: row.region_group ?? undefined,
  };
}

const CORE_VARS: Array<[keyof RegionalRegressionVariables, string]> = [
  ["households", "세대수"],
  ["max_floor", "최고층"],
  ["building_age", "연식"],
  ["parking", "세대당 주차"],
];
const WEAK_VARS: Array<[keyof RegionalRegressionVariables, string, string]> = [
  ["structure", "구조", "결측은 미상 더미 · 실측에서 예측 개선 없음"],
  ["builder", "시공사", "결측은 미상 더미 · 단지를 빼지 않음"],
];
const LAND_VAR: [keyof RegionalRegressionVariables, string] = [
  "assessed_land_price",
  "개별공시지가",
];

const MIN_TX_OPTIONS = [5, 3, 2] as const;
type MinTx = (typeof MIN_TX_OPTIONS)[number];

const VAR_DROP_TO_KEY: Record<string, keyof RegionalRegressionVariables> = {
  households_flag: "households",
  households_missing: "households",
  max_floor_flag: "max_floor",
  max_floor_missing: "max_floor",
  building_age_missing: "building_age",
  parking_flag: "parking",
  parking_missing: "parking",
  assessed_land_price_missing: "assessed_land_price",
};

const VAR_KEY_LABEL: Partial<Record<keyof RegionalRegressionVariables, string>> = {
  households: "세대수",
  max_floor: "최고층",
  building_age: "연식",
  parking: "세대당 주차",
  assessed_land_price: "개별공시지가",
};

function funnelStep(sample: SampleBreakdown, code: string): FunnelStep | undefined {
  return (sample.funnel ?? []).find((s) => s.code === code);
}

function missingVarsStillOn(
  vars: RegionalRegressionVariables,
  sample: SampleBreakdown,
): Array<keyof RegionalRegressionVariables> {
  const step = funnelStep(sample, "var_drop");
  if (!step?.n) return [];
  const keys = new Set<keyof RegionalRegressionVariables>();
  for (const r of step.reasons) {
    const k = VAR_DROP_TO_KEY[r.code];
    if (k && vars[k]) keys.add(k);
  }
  return [...keys];
}

function turnOffVars(
  vars: RegionalRegressionVariables,
  keys: Array<keyof RegionalRegressionVariables>,
): RegionalRegressionVariables {
  return { ...vars, ...Object.fromEntries(keys.map((k) => [k, false])) };
}

function fmt(n: number | null | undefined, d = 2) {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toLocaleString("ko-KR", { maximumFractionDigits: d });
}

function fmtFixed(n: number | null | undefined, digits = 5) {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(digits);
}

function fittedKey(row: { building_key: string; asset_type?: string | null }) {
  return row.asset_type ? `${row.building_key}|${row.asset_type}` : row.building_key;
}

function signedPct(n: number) {
  const abs = Math.abs(n).toLocaleString("ko-KR", { maximumFractionDigits: 1 });
  if (n > 0) return `+${abs}%`;
  if (n < 0) return `−${abs}%`;
  return "0%";
}

function NewBuildAge0GapNote({ gap }: { gap: NewBuildAge0Gap }) {
  if (gap.n_0_3 <= 0) {
    return (
      <p>
        이 식 표본에 준공 0~3년 단지가 없어, 연식=0과 실제 신축의 격차율을 계산하지
        못했습니다.
      </p>
    );
  }
  const med = gap.median_residual_pct;
  const dir =
    med == null
      ? ""
      : med > 0
        ? "실제가 더 높음(과소예측)"
        : med < 0
          ? "실제가 더 낮음(과대예측)"
          : "중앙은 일치";
  return (
    <>
      <div>
        같은 식·이 표본의 준공 0~3년 {gap.n_0_3.toLocaleString("ko-KR")}단지
        {gap.n_0_1 > 0 ? ` (0~1년 ${gap.n_0_1.toLocaleString("ko-KR")})` : ""}에 연식만
        0으로 넣으면 실제 대비{" "}
        <MetricWithHelp
          label="중앙 잔차"
          termId="newbuild_age0_gap"
          value={med == null ? "—" : signedPct(med)}
        />
        {dir ? ` · ${dir}` : ""}
        {gap.underpred_share_pct != null
          ? ` · 과소예측 비율 ${fmt(gap.underpred_share_pct, 0)}%`
          : ""}
        {gap.thin ? " · 표본이 적어 참고입니다" : ""}
        .
      </div>
      <p>예측값에 더하는 보정이 아닙니다. 단지마다 편차가 큽니다.</p>
    </>
  );
}

function regionParams(p: Props): Pick<
  RegionalRegressionRunRequest,
  "addr3_list" | "addr4_list" | "region_codes" | "region_code_level" | "region_addrs"
> {
  const addr = p.hasIntermediate
    ? {
        addr3_list: p.guList.length ? p.guList : undefined,
        addr4_list: p.leafList.length ? p.leafList : undefined,
      }
    : { addr3_list: p.leafList.length ? p.leafList : undefined };
  return {
    ...addr,
    region_codes: p.regionCodes?.length ? p.regionCodes : undefined,
    region_code_level: p.regionCodeLevel,
    region_addrs: p.regionAddrs?.length ? p.regionAddrs : undefined,
  };
}

type AnchorChoice = { key: string; code?: string; label: string };

function anchorChoices(p: Props): AnchorChoice[] {
  const addrs = (p.regionAddrs ?? []).map((s) => s.trim()).filter(Boolean);
  const codes = p.regionCodes ?? [];
  if (addrs.length) {
    return addrs.map((key, i) => ({
      key,
      code: codes.length === addrs.length ? codes[i] : undefined,
      label: key
        .split("|")
        .map((part) => part.trim())
        .filter((part) => part && part !== FLAT_SIDO_ADDR2_TOKEN)
        .join(" "),
    }));
  }
  if (p.leafList.length) {
    return p.leafList.map((leaf) => ({
      key: `${p.addr1}|${p.addr2}|${leaf}`,
      label: [p.addr2 === FLAT_SIDO_ADDR2_TOKEN ? p.addr1 : p.addr2, leaf].filter(Boolean).join(" "),
    }));
  }
  return [];
}

function josaEun(word: string): "은" | "는" {
  const last = [...word].pop() ?? "";
  const code = last.charCodeAt(0);
  if (code >= 0xac00 && code <= 0xd7a3) return (code - 0xac00) % 28 === 0 ? "는" : "은";
  return "은";
}

function splitAddrKey(key: string): { addr1: string; addr2: string; addr4: string } | null {
  const parts = key.split("|").map((s) => s.trim());
  if (parts.length < 3 || !parts[0] || !parts[2]) return null;
  return { addr1: parts[0], addr2: parts[1] ?? "", addr4: parts[2] };
}

/** 순위 기준 읍면동을 앞에 두고, 이미 고른 읍면동과 체크한 쌍둥이를 중복 없이 붙인다. */
export function twinPoolRegionAddrs(selected: string[], anchor: string, twins: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const push = (raw: string) => {
    const key = raw.trim();
    if (!key || seen.has(key)) return;
    seen.add(key);
    out.push(key);
  };
  push(anchor);
  for (const key of selected) push(key);
  for (const key of twins) push(key);
  return out;
}

function TwinRegionPanel(props: {
  windowYears: number;
  extraTypeLabel: string;
  choices: AnchorChoice[];
  anchorKey: string;
  onAnchorKey: (key: string) => void;
  scopeAnchors: AptTwinPlace[];
  scopeKey: string;
  onScopeKey: (key: string) => void;
  scopeLoading: boolean;
  scopeError: string | null;
  listLoading: boolean;
  listError: string | null;
  asOfLabel: string;
  anchorLabel: string;
  twins: AptTwinPlace[];
  checked: string[];
  onToggle: (regionAddr: string) => void;
  regionDummy: boolean;
  onRegionDummy: (on: boolean) => void;
  canRun: boolean;
  pending: boolean;
  onRun: () => void;
}) {
  return (
    <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-2">
      <div className="flex flex-wrap items-center gap-1">
        <p className="text-xs font-semibold">쌍둥이 지역</p>
        <AnalysisHelpPanel explain={APT_TWIN_REGION_HELP} />
      </div>
      <p className="text-[11px] text-slate-600 dark:text-slate-300 leading-snug">
        기준 읍면동의 아파트 재고 구성과 아파트 가격분포로 1위부터 5위까지 골랐습니다.
        {props.asOfLabel ? ` 목록 기준은 ${props.asOfLabel}의 3년 창입니다.` : " 목록은 최근 3년 창입니다."}
        {props.windowYears === 3
          ? " 식의 통계 창도 3년입니다."
          : ` 식은 이 화면의 ${props.windowYears}년 창으로 맞춥니다.`}
        {" "}
        변수, 모형, 최소 거래수는 기본회귀 탭과 같습니다.
      </p>
      {props.extraTypeLabel && (
        <p className="text-[11px] text-slate-600 dark:text-slate-300 leading-snug">
          {`${props.extraTypeLabel}${josaEun(props.extraTypeLabel)} 순위에 쓰지 않았습니다. 통합회귀를 실행하면 고른 지역의 ${props.extraTypeLabel} 단지도 같은 식에 들어갑니다.`}
        </p>
      )}
      <p className="text-[11px] text-slate-600 dark:text-slate-300 leading-snug">
        이 식은 이미 고른 읍면동 전부와 체크한 쌍둥이 지역의 단지를 한 식으로 합칩니다. 쌍둥이 순위만 기준
        읍면동으로 고릅니다. 미래 가격의 정답을 보장하지 않습니다. 그 지역만의 식은 기본회귀 탭에 있습니다.
      </p>

      {props.choices.length > 1 && (
        <label className="block space-y-1">
          <span className="text-[11px] text-slate-500">기준 읍면동</span>
          <select
            className="input"
            value={props.anchorKey}
            onChange={(e) => props.onAnchorKey(e.target.value)}
          >
            {props.choices.map((choice) => (
              <option key={choice.key} value={choice.key}>
                {choice.label}
              </option>
            ))}
          </select>
        </label>
      )}
      {props.choices.length === 0 && (
        <label className="block space-y-1">
          <span className="text-[11px] text-slate-500">기준 읍면동</span>
          <select
            className="input"
            value={props.scopeKey}
            onChange={(e) => props.onScopeKey(e.target.value)}
            disabled={props.scopeLoading || props.scopeAnchors.length === 0}
          >
            {props.scopeAnchors.length === 0 && <option value="">읍면동을 찾는 중…</option>}
            {props.scopeAnchors.map((row) => (
              <option key={row.region_addr} value={row.region_addr}>
                {row.label}
              </option>
            ))}
          </select>
        </label>
      )}
      {props.scopeError && <p className="text-red-600">{props.scopeError}</p>}
      {props.listError && <p className="text-red-600">{props.listError}</p>}
      {props.listLoading && (
        <p className="text-[11px] text-slate-500">전국 아파트 단지를 읽어 순위를 계산하고 있습니다.</p>
      )}
      {!props.listLoading && props.anchorLabel && (
        <p className="text-[11px] text-slate-500">기준: {props.anchorLabel}</p>
      )}
      {!props.listLoading && !props.listError && props.twins.length > 0 && (
        <div className="modal-table-wrap">
          <table className="data w-full text-[11px]">
            <thead>
              <tr>
                <th className="text-left w-8">선택</th>
                <th className="text-right">순위</th>
                <th className="text-left">지역</th>
                <th className="text-right" title="순위 계산에 쓴 아파트 적격 단지 수">
                  아파트 단지 수
                </th>
              </tr>
            </thead>
            <tbody>
              {props.twins.map((row) => (
                <tr key={row.region_addr}>
                  <td>
                    <input
                      type="checkbox"
                      checked={props.checked.includes(row.region_addr)}
                      onChange={() => props.onToggle(row.region_addr)}
                      aria-label={`${row.rank}위 ${row.label}`}
                    />
                  </td>
                  <td className="text-right tabular-nums">{row.rank}</td>
                  <td>{row.label}</td>
                  <td className="text-right tabular-nums">{row.n_complexes.toLocaleString("ko-KR")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!props.listLoading && !props.listError && props.anchorLabel && props.twins.length === 0 && (
        <p className="text-[11px] text-slate-500">가격분포로 남길 아파트 후보가 없습니다.</p>
      )}
      <label className="flex items-start gap-1.5">
        <input
          type="checkbox"
          className="mt-0.5"
          checked={props.regionDummy}
          onChange={(e) => props.onRegionDummy(e.target.checked)}
        />
        <span>
          지역 더미
          <span className="block text-[10px] text-slate-500 leading-snug">
            기울기는 지역이 공유하고, 절편만 지역마다 나눕니다. 기준은 이 읍면동입니다. 가상단지 예측도 그
            절편을 씁니다. 기본은 꺼져 있습니다.
          </span>
        </span>
      </label>
      <button type="button" className="btn btn-primary" disabled={!props.canRun || props.pending} onClick={props.onRun}>
        {props.pending ? "적합 중…" : "통합회귀 실행"}
      </button>
    </section>
  );
}

export default function RegionalRegressionModal(props: Props) {
  const kinds = regressionKinds(props.assetType);
  const unified = kinds.length >= 2;
  const [vars, setVars] = useState<RegionalRegressionVariables>({
    households: true,
    max_floor: true,
    building_age: true,
    parking: !unified,
    structure: false,
    builder: false,
    asset_type_dummy: unified,
    assessed_land_price: false,
  });
  const [modelType, setModelType] = useState<"linear" | "log">("log");
  const [weightMode, setWeightMode] = useState<"equal" | "tx">("equal");
  const [minTx, setMinTx] = useState<MinTx>(5);
  const [categoricalMissing, setCategoricalMissing] = useState<"keep_unknown" | "drop">("keep_unknown");
  const selectedBlocks = useMemo(
    () => (Object.keys(vars) as (keyof RegionalRegressionVariables)[]).filter((key) => Boolean(vars[key])),
    [vars],
  );
  const [pickKey, setPickKey] = useState(VIRTUAL_KEY);
  const [inputs, setInputs] = useState<RegionalRegressionPredictInputs>({});
  const [intervalLevel, setIntervalLevel] = useState<IntervalLevel>(0.8);
  const [pendingIntervalLevel, setPendingIntervalLevel] = useState<IntervalLevel | null>(null);
  const selectedIntervalLevelRef = useRef<IntervalLevel>(intervalLevel);
  const pendingIntervalLevelRef = useRef<IntervalLevel | null>(null);
  const [individualOpen, setIndividualOpen] = useState(false);

  const body = useMemo<RegionalRegressionRunRequest>(
    () => ({
      addr1: props.addr1,
      addr2: props.addr2,
      ...regionParams(props),
      window_years: props.windowYears,
      asset_type: props.assetType,
      variables: vars,
      model_type: modelType,
      categorical_missing: categoricalMissing,
      weight_mode: weightMode,
      min_tx: minTx,
    }),
    [
      props.addr1,
      props.addr2,
      props.hasIntermediate,
      props.guList,
      props.leafList,
      props.regionCodes,
      props.regionCodeLevel,
      props.regionAddrs,
      props.windowYears,
      props.assetType,
      vars,
      modelType,
      categoricalMissing,
      weightMode,
      minTx,
    ],
  );

  const showTwin = kinds.includes("apartment");
  const [tab, setTab] = useState<"local" | "twin">("local");
  const effectiveTab = showTwin && tab === "twin" ? "twin" : "local";
  const choices = useMemo(
    () => anchorChoices(props),
    [props.addr1, props.addr2, props.leafList, props.regionAddrs, props.regionCodes],
  );
  const choiceKey = choices.map((c) => `${c.key}\t${c.code ?? ""}`).join("\n");
  const [anchorKey, setAnchorKey] = useState("");
  const [scopeKey, setScopeKey] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  const [regionDummy, setRegionDummy] = useState(false);
  useEffect(() => {
    setAnchorKey(choices[0]?.key ?? "");
    setChecked([]);
  }, [choiceKey]);

  const explicit = choices.find((c) => c.key === anchorKey) ?? choices[0];
  const explicitParts = explicit ? splitAddrKey(explicit.key) : null;
  const scopeQ = useQuery({
    queryKey: ["apt-twin-scope", props.addr1, props.addr2],
    queryFn: () => fetchAptTwins({ addr1: props.addr1, addr2: props.addr2 }),
    enabled: showTwin && effectiveTab === "twin" && choices.length === 0,
    staleTime: 10 * 60 * 1000,
  });
  const scopeAnchors = scopeQ.data?.scope_anchors ?? [];
  useEffect(() => {
    const first = scopeQ.data?.scope_anchors?.[0]?.region_addr;
    if (choices.length > 0 || !first) return;
    setScopeKey((cur) => cur || first);
  }, [choices.length, scopeQ.data]);
  const scopePlace = scopeAnchors.find((row) => row.region_addr === scopeKey) ?? null;
  const twinQueryArgs = explicitParts
    ? {
        addr1: explicitParts.addr1,
        addr2: explicitParts.addr2,
        addr4: explicitParts.addr4,
        region_code: explicit?.code,
      }
    : scopePlace
      ? { addr1: scopePlace.addr1, addr2: scopePlace.addr2, addr4: scopePlace.addr4 }
      : null;
  const twinQ = useQuery({
    queryKey: ["apt-twin-list", twinQueryArgs],
    queryFn: () => fetchAptTwins(twinQueryArgs!),
    enabled: showTwin && effectiveTab === "twin" && twinQueryArgs != null && !!twinQueryArgs.addr4,
    staleTime: 10 * 60 * 1000,
  });
  const anchorAddr = twinQ.data?.anchor?.region_addr ?? "";
  useEffect(() => {
    setChecked([]);
  }, [anchorAddr]);

  const twinRequest = useMemo<RegionalRegressionRunRequest | null>(() => {
    const anchor = twinQ.data?.anchor;
    const pickedTwins = (twinQ.data?.twins ?? []).filter((row) => checked.includes(row.region_addr));
    if (!anchor || pickedTwins.length === 0) return null;
    return {
      addr1: anchor.addr1,
      addr2: anchor.addr2,
      window_years: props.windowYears,
      asset_type: props.assetType,
      variables: vars,
      model_type: modelType,
      categorical_missing: categoricalMissing,
      weight_mode: weightMode,
      min_tx: minTx,
      region_dummy: regionDummy,
      evaluation_region_addrs: choices.length ? choices.map(choice => choice.key) : [anchor.region_addr],
      region_addrs: twinPoolRegionAddrs(
        choices.map((choice) => choice.key),
        anchor.region_addr,
        pickedTwins.map((row) => row.region_addr),
      ),
    };
  }, [twinQ.data, checked, choices, regionDummy, props.windowYears, props.assetType, vars, modelType, categoricalMissing, weightMode, minTx]);

  const runM = useMutation({
    mutationFn: async (req: RegionalRegressionRunRequest) => ({
      ...await runRegionalRegression(req), requestSignature: contentSignature(req),
    }),
  });
  const twinRun = useMutation({
    mutationFn: async (req: RegionalRegressionRunRequest) => ({
      ...await runRegionalRegression(req), requestSignature: contentSignature(req),
    }),
  });
  const runShown = effectiveTab === "twin" ? twinRun : runM;
  const currentRequest = effectiveTab === "twin" ? twinRequest : body;
  const data = runShown.data;
  const conditionsChanged = Boolean(data && data.requestSignature !== contentSignature(currentRequest));
  const predictionSignature = contentSignature({
    request: currentRequest,
    inputs,
    model: data?.analysis?.model_signature,
  });
  const predM = useMutation({
    mutationFn: async ({ req, requestedLevel }: { req: RegionalRegressionRunRequest; requestedLevel?: IntervalLevel }) => {
      if (conditionsChanged) throw new Error("분석 조건이 바뀌었습니다. 아래 결과는 이전 조건으로 계산했습니다.");
      const level = requestedLevel ?? intervalLevel;
      const signature = contentSignature({
        request: req,
        inputs,
        model: data?.analysis?.model_signature,
      });
      return {
        ...await predictRegionalRegression({
          ...req,
          inputs,
          expected_model_signature: data?.analysis?.model_signature,
          interval_level: level,
        }),
        inputSignature: signature,
      };
    },
  });
  const [lastPrediction, setLastPrediction] = useState<RegionalPredictionWithSignature>();
  const requestPrediction = (requestedLevel?: IntervalLevel) => {
    const req = effectiveTab === "twin" && twinRequest ? twinRequest : body;
    if (!req) return;
    const level = requestedLevel ?? selectedIntervalLevelRef.current;
    pendingIntervalLevelRef.current = level;
    setPendingIntervalLevel(level);
    predM.mutate({ req, requestedLevel: level });
  };
  useEffect(() => {
    const response = predM.data;
    if (!response) return;
    const selectedLevel = selectedIntervalLevelRef.current;
    if (!shouldAcceptIntervalResponse(response.interval_level, selectedLevel)) {
      if (pendingIntervalLevelRef.current !== selectedLevel && currentRequest) {
        pendingIntervalLevelRef.current = selectedLevel;
        setPendingIntervalLevel(selectedLevel);
        predM.mutate({ req: currentRequest, requestedLevel: selectedLevel });
      }
      return;
    }
    pendingIntervalLevelRef.current = null;
    setPendingIntervalLevel(null);
    setLastPrediction(response);
  }, [predM.data]);
  // 입력·적합 모형이 바뀌면 이전 요청의 오류와 진행 상태도 무효화한다.
  const resetPrediction = predM.reset;
  useEffect(() => {
    resetPrediction();
    pendingIntervalLevelRef.current = null;
    setPendingIntervalLevel(null);
    setLastPrediction(undefined);
  }, [predictionSignature, resetPrediction]);
  const currentPrediction = !conditionsChanged && !runShown.isPending
    && lastPrediction?.inputSignature === predictionSignature ? lastPrediction : undefined;
  const appliedPredictionLevel = currentPrediction?.interval_level ?? intervalLevel;
  const picked = pickKey !== VIRTUAL_KEY ? data?.fitted.find((r) => fittedKey(r) === pickKey) : undefined;
  const regionalAiContext = useMemo(() => {
    const regionLabel = data?.scope_label ?? [props.addr1, props.addr2].filter(Boolean).join(" ");
    if (!data) {
      return {
        app: "collective" as const,
        panel: "RegionalRegressionModal",
        purpose: "statistics" as const,
        scope: { region_label: regionLabel, asset_type: props.assetType },
        facts: {
          screen: "regional_regression",
          ran: false,
          tab: effectiveTab,
          window_years: props.windowYears,
        },
      };
    }
    const context = buildRegionalRegressionContext(data, {
      regionLabel,
      assetType: props.assetType,
      tab: effectiveTab,
      prediction: currentPrediction ?? null,
    });
    context.facts = { ...context.facts, conditions_changed: conditionsChanged,
      result_state: conditionsChanged ? "previous_conditions" : "current" };
    return context;
  }, [data, effectiveTab, props.addr1, props.addr2, props.assetType, props.windowYears, currentPrediction, conditionsChanged]);

  function applyTarget(key: string) {
    if (key === VIRTUAL_KEY || !key) {
      setPickKey(VIRTUAL_KEY);
      setInputs(emptyPredictInputs());
      predM.reset();
      return;
    }
    const row = data?.fitted.find((r) => fittedKey(r) === key);
    if (!row) return;
    setPickKey(key);
    setInputs(inputsFromFitted(row));
    predM.reset();
  }

  return (
    <DraggableModalShell
      open
      onClose={props.onClose}
      titleId="regional-regression-title"
      title="지역회귀"
      subtitle={`한 행 = 단지 · 값이 있으면 출처와 무관하게 포함 · 거래 ${minTx}건 미만은 제외`}
      allowFullscreen
      allowFontScale
      resizable
      defaultWidth={920}
      defaultHeight={700}
      minWidth={640}
      minHeight={480}
    >
      <div className="text-xs text-slate-700 dark:text-slate-200 space-y-3">
        <PublishAiContext context={regionalAiContext} />
        {conditionsChanged && <p className="text-xs text-amber-700 dark:text-amber-300" role="status">
          분석 조건이 바뀌었습니다. 아래 결과는 이전 조건으로 계산했습니다.
        </p>}
        <p className="text-[11px] text-slate-500">
          {data?.scope_label ?? `${props.addr1} · ${props.addr2} · ${props.windowYears}년 창`}
          {data?.as_of_month ? ` · 기준 ${data.as_of_month.slice(0, 7)}` : ""}
        </p>

        {showTwin && (
          <div className="flex flex-wrap gap-0.5 rounded-md border modal-tab-bar p-0.5" role="tablist">
            {(
              [
                ["local", "기본회귀"],
                ["twin", "쌍둥이 확장"],
              ] as const
            ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={effectiveTab === id}
              className={clsx(
                "px-3 py-1.5 text-sm font-medium rounded transition-colors whitespace-nowrap",
                effectiveTab === id ? "modal-tab-active" : "modal-tab-idle",
              )}
              onClick={() => {
                setTab(id);
                setPickKey(VIRTUAL_KEY);
                setInputs(emptyPredictInputs());
                predM.reset();
              }}
            >
              {label}
            </button>
            ))}
          </div>
        )}

        <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-2">
          <p className="text-xs font-semibold">1. 변수 선택</p>
          <div className="flex flex-wrap gap-x-3 gap-y-1.5">
            {CORE_VARS.map(([key, label]) => (
              <label
                key={key}
                className="flex items-center gap-1"
                title={
                  key === "parking"
                    ? "표제부 단지에는 주차 값이 없어 켜면 빠집니다"
                    : undefined
                }
              >
                <input
                  type="checkbox"
                  checked={vars[key]}
                  onChange={(e) => setVars((v) => ({ ...v, [key]: e.target.checked }))}
                />
                {label}
              </label>
            ))}
          </div>
          <div className="flex flex-wrap gap-x-3 gap-y-1.5 pt-1 border-t border-slate-100 dark:border-slate-700">
            {WEAK_VARS.map(([key, label, hint]) => (
              <label key={key} className="flex items-center gap-1" title={hint}>
                <input
                  type="checkbox"
                  checked={vars[key]}
                  onChange={(e) => setVars((v) => ({ ...v, [key]: e.target.checked }))}
                />
                {label}
                <span className="text-[10px] text-amber-700 dark:text-amber-400">약한 변수</span>
              </label>
            ))}
          </div>
          {unified && (
            <label className="flex items-center gap-1 pt-1" title="기준은 아파트(있으면). 계수는 같은 규모·연식에서 아파트 대비 단가 수준입니다.">
              <input
                type="checkbox"
                checked={vars.asset_type_dummy}
                onChange={(e) => setVars((v) => ({ ...v, asset_type_dummy: e.target.checked }))}
              />
              유형 더미
              <span className="text-[10px] text-slate-500">기준 아파트 · 교차항 없음</span>
            </label>
          )}
          <label
            className="flex items-center gap-1 pt-1 border-t border-slate-100 dark:border-slate-700"
            title="기본 통계에 연결된 최신 대표 필지의 개별공시지가(원/㎡)를 원값으로 사용합니다."
          >
            <input
              type="checkbox"
              checked={vars[LAND_VAR[0]]}
              onChange={(e) => setVars((v) => ({ ...v, [LAND_VAR[0]]: e.target.checked }))}
            />
            {LAND_VAR[1]}
            <span className="text-[10px] text-slate-500">최신 대표 필지 · 원값</span>
          </label>
        </section>

        <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-1.5">
          <p className="text-xs font-semibold">2. 회귀모형 선택</p>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={modelType === "linear"} onChange={() => setModelType("linear")} />
            선형 — 단가(만원/㎡) ~ 변수
          </label>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={modelType === "log"} onChange={() => setModelType("log")} />
            log — log(단가) ~ 변수 (% 해석)
            <span className="text-[10px] text-slate-500">단가만 로그. 세대수·연식 등 변수는 그대로.</span>
          </label>
        </section>

        <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-1.5">
          <p className="text-xs font-semibold">3. 결측치 처리</p>
          <p className="text-[11px] text-slate-500 dark:text-slate-400">선택한 범주형 변수에 적용</p>
          <label className="flex items-center gap-1.5">
            <input
              type="radio"
              checked={categoricalMissing === "keep_unknown"}
              onChange={() => setCategoricalMissing("keep_unknown")}
            />
            미상 범주 유지 (기본값)
          </label>
          <label className="flex items-center gap-1.5">
            <input
              type="radio"
              checked={categoricalMissing === "drop"}
              onChange={() => setCategoricalMissing("drop")}
            />
            결측 단지 제외
          </label>
        </section>

        <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-1.5">
          <p className="text-xs font-semibold">4. 관측치 처리</p>
          <p className="text-[11px] text-slate-600 dark:text-slate-300">
            최소 거래수 — 창 중앙값을 단지 시세로 보기 어려운 단지를 제외합니다. 기본은 5건입니다.
          </p>
          <div className="flex flex-wrap gap-x-3 gap-y-1">
            {MIN_TX_OPTIONS.map((n) => (
              <label key={n} className="flex items-center gap-1.5">
                <input type="radio" checked={minTx === n} onChange={() => setMinTx(n)} />
                {n}건 미만 제외{n === 5 ? " (기본)" : ""}
              </label>
            ))}
          </div>
          {minTx < 5 && (
            <p className="text-[11px] text-amber-800 dark:text-amber-300 leading-snug">
              {minTx}건까지 넣으면 시세가 얇은 단지가 들어갑니다. 거래수 가중을 권합니다.
            </p>
          )}
          <p className="text-[11px] text-slate-600 dark:text-slate-300">
            세대수·층·연식·주차·공시지가에 값이 없으면 그 단지는 숫자 결측으로 빠집니다. 구조·시공사 결측은 위의 결측치 처리를 따릅니다.
          </p>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={weightMode === "equal"} onChange={() => setWeightMode("equal")} />
            단지 균등
          </label>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={weightMode === "tx"} onChange={() => setWeightMode("tx")} />
            거래수 가중
          </label>
          <p className="text-[10px] text-slate-500 leading-snug">
            거래수 가중은 거래가 많은 단지의 대표가격에 더 높은 신뢰도를 부여합니다.
          </p>
        </section>

        {effectiveTab === "local" && (
          <button
            type="button"
            className="btn btn-primary"
            disabled={runM.isPending}
            onClick={() => {
              setPickKey(VIRTUAL_KEY);
              setInputs(emptyPredictInputs());
              predM.reset();
              runM.mutate(body);
            }}
          >
            {runM.isPending ? "적합 중…" : "회귀 실행"}
          </button>
        )}

        {effectiveTab === "twin" && (
          <TwinRegionPanel
            windowYears={props.windowYears}
            extraTypeLabel={kinds
              .filter((k) => k !== "apartment")
              .map((k) => ASSET_LABELS[k] ?? k)
              .join("·")}
            choices={choices}
            anchorKey={anchorKey}
            onAnchorKey={(key) => {
              setAnchorKey(key);
              setChecked([]);
            }}
            scopeAnchors={scopeAnchors}
            scopeKey={scopeKey}
            onScopeKey={(key) => {
              setScopeKey(key);
              setChecked([]);
            }}
            scopeLoading={scopeQ.isFetching}
            scopeError={
              scopeQ.isError
                ? ((scopeQ.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
                  "기준 읍면동을 불러오지 못했습니다.")
                : null
            }
            listLoading={twinQ.isFetching}
            listError={
              twinQ.isError
                ? ((twinQ.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
                  "쌍둥이 지역을 계산하지 못했습니다.")
                : null
            }
            asOfLabel={twinQ.data?.as_of_label ?? ""}
            anchorLabel={twinQ.data?.anchor?.label ?? ""}
            twins={twinQ.data?.twins ?? []}
            checked={checked}
            onToggle={(regionAddr) =>
              setChecked((cur) =>
                cur.includes(regionAddr) ? cur.filter((k) => k !== regionAddr) : [...cur, regionAddr],
              )
            }
            regionDummy={regionDummy}
            onRegionDummy={setRegionDummy}
            canRun={twinRequest != null}
            pending={twinRun.isPending}
            onRun={() => {
              if (!twinRequest) return;
              setPickKey(VIRTUAL_KEY);
              setInputs(emptyPredictInputs());
              predM.reset();
              twinRun.mutate(twinRequest);
            }}
          />
        )}

        {runShown.isError && (
          <p className="text-red-600">
            {(runShown.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
              "지역회귀를 실행하지 못했습니다."}
          </p>
        )}

        {data && (
          <>
            {data.warnings.map((w) => (
              <p key={w} className="text-[11px] text-amber-700 dark:text-amber-300 leading-snug">
                {w}
              </p>
            ))}

            {data.n < 20 && (
              <LowSampleHint
                n={data.n}
                vars={vars}
                sample={data.sample}
                minTx={minTx}
                pending={runShown.isPending}
                onTurnOffMissing={(keys) => {
                  const nextVars = turnOffVars(vars, keys);
                  const base = effectiveTab === "twin" ? twinRequest : body;
                  if (!base) return;
                  setVars(nextVars);
                  setPickKey(VIRTUAL_KEY);
                  setInputs(emptyPredictInputs());
                  predM.reset();
                  runShown.mutate({ ...base, variables: nextVars });
                }}
              />
            )}

            <section className="space-y-2" aria-label="결과 요약">
              <SummaryHeading />
              <p className="text-[11px] text-slate-600 dark:text-slate-300">추정 대상은 단지 중앙단가입니다. 아래 학습 수는 거래 건수가 아니라 단지 수입니다.</p>
              {primaryCaution(data.analysis) && (
                <p className="text-[11px] leading-snug text-amber-800 dark:text-amber-300">{primaryCaution(data.analysis)}</p>
              )}
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                <MetricWithHelp label={data.model_type === "log" ? "R² (로그)" : "R²"} termId="r_squared" value={fmtFixed(data.r_squared)} />
                <MetricWithHelp label={data.model_type === "log" ? "조정 R² (로그)" : "조정 R²"} termId="adj_r_squared" value={fmtFixed(data.model_adj_r_squared)} />
                <MetricWithHelp
                  label="학습 MAPE"
                  termId="mape"
                  value={data.mape != null ? `${fmt(data.mape, 1)}%` : "—"}
                  title="학습 표본에서 계산한 오차. 교차검증 CV-MAPE가 아닙니다."
                />
                <div>
                  <div className="text-[10px] text-slate-500">유의 계수 (p&lt;0.1, 절편 제외)</div>
                  <div className="tabular-nums">{countSignificantCoefficients(data.coefficients)}개</div>
                </div>
                <MetricWithHelp label="F p" termId="f_p_value" value={formatProbability(data.f_p_value)} />
                <MetricWithHelp
                  label="학습 n"
                  termId="fit_n"
                  value={data.n.toLocaleString("ko-KR")}
                  title="최종 분석 표본 중 학습에 쓴 단지입니다. 분리 검증 단지는 탈락 표본이 아닙니다."
                />
                <div>
                  <div className="text-[10px] text-slate-500">분리 검증 단지 수</div>
                  <div className="tabular-nums">
                    {data.sample.n_hold > 0 ? data.sample.n_hold.toLocaleString("ko-KR") : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-slate-500">분리 검증 MAPE</div>
                  <div className="tabular-nums">{data.hold_mape != null ? `${fmt(data.hold_mape, 1)}%` : "—"}</div>
                </div>
                {data.weight_mode === "tx" && data.n_effective != null && (
                  <div>
                    <div className="text-[10px] text-slate-500">유효 단지</div>
                    <div className="tabular-nums">{fmt(data.n_effective, 1)}</div>
                  </div>
                )}
              </div>
              <ValidationStatus report={data.analysis?.metrics.find(metric => metric.role !== "training")?.validation} />
            </section>

            <DetailAnalysis>
            <SampleFunnel sample={data.sample} />
            {data.extension_comparison && <section className="rounded border border-slate-200 dark:border-slate-600 p-3 space-y-1 text-xs">
              <p className="font-semibold">기존 지역의 같은 단지로 확장 전후 비교</p>
              {data.extension_comparison.status === "available" || data.extension_comparison.status === "partial" ? <>
                <p>검증 {data.extension_comparison.evaluation_n}곳 · 확장 전 학습 {data.extension_comparison.fit_before_n}곳 · 확장 후 학습 {data.extension_comparison.fit_after_n}곳</p>
                <p>선정용 검증 MAPE: 확장 전 {fmt(data.extension_comparison.mape_before, 1)}% → 확장 후 {fmt(data.extension_comparison.mape_after, 1)}%</p>
                {data.extension_comparison.status === "partial" && data.extension_comparison.reason && <p className="text-amber-800 dark:text-amber-300">{data.extension_comparison.reason}</p>}
                <p className="text-slate-500 dark:text-slate-400">양쪽 모두 같은 검증 단지를 학습에서 제외한 별도 비교입니다. 아래 전체 범위 모형의 분할과 다르며, 확장 선택에 참고하는 수치로 독립 확인 결과는 아닙니다.</p>
              </> : <p>{data.extension_comparison.reason ?? "동일 대상 비교를 제공하지 않습니다."}</p>}
            </section>}
            <AnalysisSummary analysis={data.analysis} />

            {data.blocks.length > 0 && (
              <div className="rounded-md border border-slate-200 dark:border-slate-600 overflow-hidden">
                <table className="data w-full text-[11px]">
                  <thead>
                    <tr>
                      <th className="text-left">블록</th>
                      <th className="text-right">분리 검증 MAPE</th>
                      <th className="text-right">핵심 대비</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.blocks.map((b) => (
                      <tr key={b.block} className={clsx(b.weak && "text-amber-800 dark:text-amber-300")}>
                        <td>
                          {b.label}
                          {b.weak ? " (약함)" : ""}
                        </td>
                        <td className="text-right tabular-nums">
                          {b.hold_mape == null ? "—" : `${fmt(b.hold_mape, 1)}%`}
                        </td>
                        <td className="text-right tabular-nums">
                          {b.delta_mape_vs_core == null
                            ? "—"
                            : `${b.delta_mape_vs_core > 0 ? "+" : ""}${fmt(b.delta_mape_vs_core, 1)}%p`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {data.blocks
                  .filter((b) => b.note)
                  .map((b) => (
                    <p key={`${b.block}-n`} className="px-2 py-1 text-[10px] text-slate-500">
                      {b.note}
                    </p>
                  ))}
              </div>
            )}

            {data.missing_treatment_label && (
              <p className="text-[11px] text-slate-500">{data.missing_treatment_label}</p>
            )}

            {data.equation && (
              <div className="space-y-1">
                <div className="text-xs font-semibold">회귀식과 계수</div>
                <CollectiveRegressionEquation
                  targetLabel="단지 중앙단가" targetUnit="만원/㎡"
                  coefficients={data.coefficients}
                  modelType={data.model_type}
                  equation={data.equation}
                />
                {data.model_type === "log" && (
                  <p className="text-[11px] leading-snug text-slate-500">
                    단가만 로그입니다. 세대수·연식 등 변수는 그대로입니다.
                  </p>
                )}
                <p className="text-[10px] text-slate-500">
                  적합: {data.weight_mode === "tx" ? "거래수 가중" : "단지 균등"}
                  {data.model_type === "log" ? " · log 단가" : " · 선형 단가"}
                </p>
                <ReferenceCategoriesLine refs={data.reference_categories} />
              </div>
            )}

            {data.coefficients.length > 0 && (
              <details>
                <summary className="cursor-pointer text-slate-600 dark:text-slate-400 font-medium">
                  계수 상세
                </summary>
                <div tabIndex={0} role="region" aria-label="회귀 계수 상세 표" className="table-wrap max-h-48 mt-1 overflow-auto">
                  <table className="data w-full text-[11px]">
                    <thead>
                      <tr>
                        <th className="text-left">변수</th>
                        <th className="text-right">β</th>
                        <th className="text-left">효과 해석</th>
                        <th className="text-right">SE</th>
                        <th className="text-right">t</th>
                        <th className="text-right">p</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.coefficients.map((c) => (
                        <tr key={c.name}>
                          <td>{c.label}</td>
                          <td className="text-right tabular-nums">{formatStatistic(c.coef, 4)}</td>
                          <td>{c.effect_plain ?? "—"}</td>
                          <td className="text-right tabular-nums">{formatStatistic(c.se)}</td>
                          <td className="text-right tabular-nums">{formatStatistic(c.t)}</td>
                          <td className="text-right tabular-nums">{formatProbability(c.p)}</td>
                        </tr>
                      ))}
                      {referenceRows(data.reference_categories).map((r) => (
                        <tr key={r.key} className="bg-slate-50 dark:bg-slate-800/40">
                          <td>
                            {r.label}
                            <span className="ml-1 text-[10px] text-indigo-700 dark:text-indigo-300">기준</span>
                          </td>
                          <td className="text-right tabular-nums">—</td>
                          <td>기준 범주입니다. 다른 {r.kind} 계수는 이 범주와의 차이입니다.</td>
                          <td className="text-right tabular-nums">—</td>
                          <td className="text-right tabular-nums">—</td>
                          <td className="text-right tabular-nums">—</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
            {data.coefficients.length > 0 && <ZoneCaution />}

            {data.fitted.length > 0 && <details className="rounded border border-slate-200 dark:border-slate-600 p-2.5 text-xs">
              <summary className="cursor-pointer font-semibold">학습 단지별 거래수·적합 결과 ({data.fitted.length}/{data.n}곳 표시)</summary>
              <p className="my-2 text-slate-600 dark:text-slate-300">학습에 사용한 단지입니다. 별도 평가 단지는 포함하지 않습니다. 거래수는 단지 중앙단가를 계산한 거래 건수이며 회귀 관측 수와 다릅니다. 표시 한도를 넘은 단지는 생략됩니다.</p>
              <div className="max-h-64 overflow-auto" tabIndex={0} aria-label="학습 단지별 결과 표">
                <table className="w-full text-left tabular-nums">
                  <thead><tr><th className="p-1">단지</th><th className="p-1 text-right">거래수</th><th className="p-1 text-right">중앙단가</th><th className="p-1 text-right">적합 단가</th></tr></thead>
                  <tbody>{data.fitted.map(r => <tr key={fittedKey(r)} className="border-t border-slate-200 dark:border-slate-700">
                    <td className="p-1">{r.display_name}{(r.address || r.region_group) && <span className="block text-slate-600 dark:text-slate-300">{r.address || r.region_group}</span>}</td>
                    <td className="p-1 text-right">{r.transaction_n ?? "—"}건</td>
                    <td className="p-1 text-right">{fmt(r.y, 1)}</td><td className="p-1 text-right">{fmt(r.y_hat, 1)}</td>
                  </tr>)}</tbody>
                </table>
              </div>
              <p className="mt-1">단가 단위: 만원/㎡. 적합값과의 차이는 학습 오차이며 검증 오차가 아닙니다.</p>
            </details>}
            </DetailAnalysis>
            {data.n >= 20 && (
              <section className="rounded-lg border border-slate-200 dark:border-slate-600 p-2.5 space-y-2">
                <p className="text-xs font-semibold">조건별 추정 · 단지 중앙단가 (만원/㎡)</p>
                {data.fitted.length > 0 && (
                  <label className="block space-y-1">
                    <span className="text-slate-500">예측 대상</span>
                    <select
                      className="input"
                      value={pickKey}
                      onChange={(e) => applyTarget(e.target.value)}
                    >
                      <option value={VIRTUAL_KEY}>가상단지 — 변수를 직접 입력</option>
                      {data.fitted.map((r) => (
                        <option key={fittedKey(r)} value={fittedKey(r)}>
                          {r.display_name}
                          {r.asset_type ? ` · ${ASSET_LABELS[r.asset_type as keyof typeof ASSET_LABELS] ?? r.asset_type}` : ""}
                          {" "}
                          (단지 중앙값 {fmt(r.y, 0)} · 적합값 {fmt(r.y_hat, 0)}
                          {r.ape != null ? ` · 오차 ${fmt(r.ape, 1)}%` : ""})
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {pickKey === VIRTUAL_KEY && (
                  <p className="text-[11px] text-slate-500">
                    가상단지입니다. 세대수·최고층·연식 등을 직접 넣은 뒤 예측합니다.
                  </p>
                )}
                {picked && (
                  <p className="text-[11px] text-slate-500">
                    단지 중앙값 {fmt(picked.y, 0)} · 적합값 {fmt(picked.y_hat, 0)}
                    {picked.ape != null ? ` · 오차 ${fmt(picked.ape, 1)}%` : ""}
                    {" "}
                    · 아래 칸은 이 단지 값입니다. 바꿔서 what-if 할 수 있습니다.
                  </p>
                )}
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                  <NumField
                    label="세대수"
                    value={inputs.households}
                    onChange={(n) => setInputs((s) => ({ ...s, households: n }))}
                    disabled={!vars.households}
                  />
                  <NumField
                    label="최고층"
                    value={inputs.max_floor}
                    onChange={(n) => setInputs((s) => ({ ...s, max_floor: n }))}
                    disabled={!vars.max_floor}
                  />
                  <NumField
                    label="연식"
                    value={inputs.building_age}
                    onChange={(n) => setInputs((s) => ({ ...s, building_age: n }))}
                    disabled={!vars.building_age}
                  />
                  <NumField
                    label="세대당 주차"
                    value={inputs.parking_per_household}
                    onChange={(n) => setInputs((s) => ({ ...s, parking_per_household: n }))}
                    disabled={!vars.parking}
                    step="0.1"
                  />
                  {vars.assessed_land_price && (
                    <NumField
                      label="개별공시지가 (원/㎡)"
                      value={inputs.assessed_land_price}
                      onChange={(n) => setInputs((s) => ({ ...s, assessed_land_price: n }))}
                      step="1"
                    />
                  )}
                </div>
                {vars.structure && (data.predict_options.structure_group ?? []).length > 0 && (
                  <DummySelect
                    label="구조"
                    value={inputs.structure_group ?? ""}
                    options={data.predict_options.structure_group ?? []}
                    reference={data.reference_categories?.structure_group}
                    onChange={(g) => setInputs((s) => ({ ...s, structure_group: g }))}
                  />
                )}
                {vars.builder && (data.predict_options.builder_group ?? []).length > 0 && (
                  <DummySelect
                    label="시공사"
                    value={inputs.builder_group ?? ""}
                    options={data.predict_options.builder_group ?? []}
                    reference={data.reference_categories?.builder_group}
                    onChange={(g) => setInputs((s) => ({ ...s, builder_group: g }))}
                  />
                )}
                {vars.asset_type_dummy && (data.predict_options.asset_type ?? []).length > 0 && (
                  <DummySelect
                    label="유형"
                    value={inputs.asset_type ?? ""}
                    options={data.predict_options.asset_type ?? []}
                    reference={data.reference_categories?.asset_type}
                    optionLabel={(g) => ASSET_LABELS[g as keyof typeof ASSET_LABELS] ?? g}
                    onChange={(g) => setInputs((s) => ({ ...s, asset_type: g }))}
                  />
                )}
                <button
                  type="button"
                  className="btn"
                  disabled={predM.isPending || runShown.isPending || conditionsChanged || (effectiveTab === "twin" && !twinRequest)}
                  onClick={() => requestPrediction()}
                >
                  {predM.isPending ? "계산 중…" : "추정값 계산"}
                </button>
                {predM.isError && (
                  <p className="text-red-600">
                    {(predM.error as { response?: { data?: { detail?: string } } })?.response?.data
                      ?.detail ?? "예측에 실패했습니다."}
                  </p>
                )}
                {currentPrediction?.warnings.map((warning) => (
                  <p key={`prediction-warning-${warning}`} className="text-[10px] text-amber-700 dark:text-amber-300">
                    {warning}
                  </p>
                ))}
                    {currentPrediction && (
                  <div className="rounded-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-600 p-3 space-y-2">
                    <div>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-slate-500 dark:text-slate-400 text-[10px]">
                          {ESTIMATE_COPY.valueLabel}
                          {currentPrediction.model_type === "log" ? " · 로그" : " · 선형"}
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
                                const appliedLevel = currentPrediction?.interval_level ?? intervalLevel;
                                selectedIntervalLevelRef.current = level;
                                setIntervalLevel(level);
                                if (shouldRequestIntervalPrediction(level, appliedLevel, pendingIntervalLevel)) {
                                  requestPrediction(level);
                                }
                              }}
                            >
                              {Math.round(level * 100)}
                            </button>
                          ))}
                          <CollectiveIntervalHelp
                            explain={APT_TWIN_REGION_HELP}
                            level={appliedPredictionLevel}
                            unit="단지"
                          />
                        </div>
                      </div>
                      <div className="text-lg font-bold text-slate-800 dark:text-slate-100 tabular-nums">
                        {fmt(currentPrediction.y_hat, 0)} {currentPrediction.unit}
                      </div>
                      <StatisticalEstimateCaption compact />
                    </div>
                    {currentPrediction.ci_lower != null && currentPrediction.ci_upper != null && (
                      <div className="text-[11px] space-y-1.5 text-slate-700 dark:text-slate-300">
                        <StatisticalEstimateRangeRow kind="mean" level={appliedPredictionLevel} compact>
                          <span className="tabular-nums">
                            {fmt(currentPrediction.ci_lower, 0)} ~ {fmt(currentPrediction.ci_upper, 0)} {currentPrediction.unit}
                          </span>
                        </StatisticalEstimateRangeRow>
                        <p className="text-[10px] text-slate-500 dark:text-slate-400">이 조건 단지들의 평균 중앙단가 범위입니다. 개별 단지의 중앙단가 범위가 아닙니다.</p>
                        {currentPrediction.pi_lower != null && currentPrediction.pi_upper != null && (
                          <details open={individualOpen} onToggle={(event) => setIndividualOpen(event.currentTarget.open)}>
                            <summary className="cursor-pointer text-slate-500 dark:text-slate-400">
                              개별 단지 중앙단가 예측범위 보기 (평균 범위보다 넓습니다)
                            </summary>
                            <div className="pt-1">
                              <StatisticalEstimateRangeRow kind="individual" subject="단지" level={appliedPredictionLevel} compact>
                                <span className="tabular-nums">
                                  {fmt(currentPrediction.pi_lower, 0)} ~ {fmt(currentPrediction.pi_upper, 0)} {currentPrediction.unit}
                                </span>
                              </StatisticalEstimateRangeRow>
                              <p className="text-[10px] text-slate-500 dark:text-slate-400">{outsideIntervalPhrase(appliedPredictionLevel, "단지")}</p>
                            </div>
                          </details>
                        )}
                      </div>
                    )}
                    {currentPrediction.model_type === "linear" && <p className="text-[10px] text-amber-700 dark:text-amber-300">{LINEAR_INTERVAL_WARNING}</p>}
                    <p className="text-[10px] text-slate-500 dark:text-slate-400">회귀모형의 통계적 참고값이며 감정평가액이 아닙니다.</p>
                    <details>
                      <summary className="cursor-pointer text-[10px] text-slate-500 dark:text-slate-400">범위를 읽는 법 · 상세 주의사항</summary>
                      <ul className="mt-1 list-disc space-y-1 pl-4 text-[10px] text-slate-500 dark:text-slate-400">
                        {collectiveIntervalReading("단지").map((item) => <li key={item}>{item}</li>)}
                        {currentPrediction.warnings.map((warning) => <li key={`server-${warning}`}>{warning}</li>)}
                      </ul>
                    </details>
              <p className="text-[10px] text-slate-500">
                      단일 정답이 아닙니다. 식을 바꿔 가며 비교하세요.
                    </p>
                    {vars.building_age && inputs.building_age != null && inputs.building_age <= 0 && (
                      <div className="text-[11px] text-slate-600 dark:text-slate-300 space-y-1 leading-snug">
                        <p>
                          연식 0은 기존 재고 식의 선형 연식을 연장한 값입니다. 신축 전용 모형이
                          아니며, 신축 시세가 아닙니다.
                        </p>
                        {data.newbuild_age0_gap ? (
                          <NewBuildAge0GapNote gap={data.newbuild_age0_gap} />
                        ) : (
                          <p>연식 변수가 이 식에 없어 격차율을 계산하지 않았습니다.</p>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </section>
            )}

            {data.model_candidates && data.model_candidates.length > 0 && (
              <>
                <CollectiveModelRecommend
                  candidates={data.model_candidates}
                  selectedType={modelType}
                  selectedBlocks={selectedBlocks}
                  datasetNote={
                    effectiveTab === "twin"
                      ? "고른 읍면동과 체크한 쌍둥이 지역의 단지를 사용합니다."
                      : "지금 고른 읍면동의 단지를 사용합니다."
                  }
                  samplePhrase="고른 지역의 단지에서"
                  outcomeNoun="단가"
                  applyNote="적용은 위의 변수 체크와 선형·로그 선택을 바꿉니다. 식과 예측 단가는 회귀를 다시 실행해야 바뀝니다."
                  blockLabels={{
                    households: "세대수",
                    max_floor: "최고층",
                    parking: "세대당 주차",
                    builder: "시공사",
                    assessed_land_price: "개별공시지가",
                    asset_type_dummy: "유형",
                  }}
                  onAdopt={(pick) => {
                    setModelType(pick.modelType);
                    setVars((prev) => {
                      const next = { ...prev };
                      (Object.keys(next) as (keyof RegionalRegressionVariables)[]).forEach((key) => {
                        next[key] = pick.blocks.includes(key);
                      });
                      return next;
                    });
                  }}
                />
              </>
            )}

          </>
        )}
      </div>
    </DraggableModalShell>
  );
}

function LowSampleHint({
  n,
  vars,
  sample,
  minTx,
  pending,
  onTurnOffMissing,
}: {
  n: number;
  vars: RegionalRegressionVariables;
  sample: SampleBreakdown;
  minTx: MinTx;
  pending: boolean;
  onTurnOffMissing: (keys: Array<keyof RegionalRegressionVariables>) => void;
}) {
  const dropKeys = missingVarsStillOn(vars, sample);
  const dropLabels = dropKeys.map((k) => VAR_KEY_LABEL[k] ?? k);
  const thinN = funnelStep(sample, "thin_tx")?.n ?? 0;

  return (
    <div className="rounded-md border border-amber-200 bg-amber-50/70 px-2.5 py-2 text-[11px] text-amber-900 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200 space-y-1.5">
      <p>적합 단지가 {n.toLocaleString("ko-KR")}곳으로, 최소 20곳이 필요합니다. 같은 지역에서 먼저 표본을 늘려 보세요.</p>
      <ol className="list-decimal pl-4 space-y-1 leading-snug">
        <li>
          {dropKeys.length > 0 ? (
            <div className="space-y-1.5">
              <p>
                결측으로 단지가 빠진 연속변수({dropLabels.join("·")})를 끄고 다시 실행하세요. 식의 의미가
                바뀝니다.
              </p>
              <button
                type="button"
                className="btn btn-primary text-[11px] px-3 py-1.5"
                disabled={pending}
                onClick={() => onTurnOffMissing(dropKeys)}
              >
                {dropLabels.join("·")} 끄고 다시 실행
              </button>
            </div>
          ) : (
            <>결측으로 빠지는 연속변수가 없거나 이미 꺼져 있습니다.</>
          )}
        </li>
        <li>
          {thinN > 0 && minTx > 2
            ? `거래 ${minTx}건 미만으로 ${thinN.toLocaleString("ko-KR")}단지가 빠졌습니다. 위의 최소 거래수를 3 또는 2로 낮춘 뒤 다시 실행하세요. 낮추면 거래수 가중을 권합니다.`
            : minTx === 2
              ? "최소 거래수는 이미 2건입니다. 1건 단지는 창 중앙값이 아니라 그 거래 하나라서 넣지 않습니다."
              : "거래가 적은 단지를 더 넣으려면 위의 최소 거래수를 3 또는 2로 낮출 수 있습니다. 기본 5건은 유지하는 편이 안전합니다."}
        </li>
        <li>
          그래도 부족하면 이 창을 닫고 지도에서 같은 시군구의 인접 읍·면·동을 추가한 뒤 다시
          실행하거나, 쌍둥이 확장 탭에서 지역을 고르고 통합회귀를 실행해 보세요. 3·5·7년 창과
          선택한 유형은 그대로 유지됩니다.
        </li>
      </ol>
    </div>
  );
}

function SampleFunnel({ sample }: { sample: SampleBreakdown }) {
  const steps = sample.funnel ?? [];
  const [detailStep, setDetailStep] = useState<FunnelStep | null>(null);
  if (!steps.length) {
    return (
      <section className="space-y-1">
        <p className="text-xs font-semibold">회귀분석 표본 구성</p>
        <p className="text-[11px] text-slate-500">
          원본 {sample.n_pool} · 속성 연결 {sample.n_usable_tier} · 최종 {sample.n_fit}
          {sample.n_hold ? ` · 분리 검증 ${sample.n_hold}곳` : ""}
        </p>
      </section>
    );
  }

  const byCode = new Map(steps.map((s) => [s.code, s]));
  const pool = byCode.get("pool");
  const usable = byCode.get("usable");
  const matchDrop = byCode.get("match_drop");
  const grouped = Boolean(pool && usable && matchDrop);
  const matchHeader = "매칭";
  const rest = grouped
    ? steps.filter((s) => s.code !== "pool" && s.code !== "usable" && s.code !== "match_drop")
    : steps;

  return (
    <section className="space-y-1.5">
      <p className="text-xs font-semibold">회귀분석 표본 구성</p>
      <div className="rounded-md border border-slate-200 dark:border-slate-600 overflow-hidden">
        <ul className="list-none divide-y divide-slate-100 dark:divide-slate-700">
          {grouped ? (
            <>
              <FunnelRow step={pool!} onOpenDetail={setDetailStep} />
              <li>
                <div className="px-2.5 py-1 text-[10px] font-medium text-slate-500 dark:text-slate-400">
                  {matchHeader}
                </div>
                <ul className="list-none">
                  <FunnelRow step={usable!} tree="branch" onOpenDetail={setDetailStep} />
                  <FunnelRow step={matchDrop!} tree="end" onOpenDetail={setDetailStep} />
                </ul>
              </li>
              {rest.map((step) => (
                <FunnelRow key={step.code} step={step} onOpenDetail={setDetailStep} />
              ))}
            </>
          ) : (
            steps.map((step) => (
              <FunnelRow key={step.code} step={step} onOpenDetail={setDetailStep} />
            ))
          )}
        </ul>
      </div>
      {detailStep && (
        <DraggableModalShell
          open
          onClose={() => setDetailStep(null)}
          titleId="sample-funnel-detail-title"
          title={`${detailStep.label} 상세`}
          subtitle="적합 표본에 들어가지 않은 단지의 첫 번째 탈락 사유"
          maxWidthClass="max-w-md"
          resizable
          defaultWidth={460}
          defaultHeight={360}
          minWidth={360}
          minHeight={240}
        >
          <div className="space-y-3 text-xs">
            <div className="rounded-md bg-slate-50 p-3 dark:bg-slate-800/60">
              <p className="text-slate-500 dark:text-slate-400">{detailStep.label}</p>
              <p className="mt-1 text-lg font-semibold tabular-nums">
                {detailStep.n.toLocaleString("ko-KR")}곳
              </p>
            </div>
            {detailStep.note && (
              <p className="text-[11px] text-slate-600 dark:text-slate-300">
                {detailStep.note}
              </p>
            )}
            <ul className="list-none divide-y divide-slate-100 rounded-md border border-slate-200 dark:divide-slate-700 dark:border-slate-600">
              {detailStep.reasons.map((reason) => (
                <li key={reason.code} className="flex justify-between gap-3 px-3 py-2">
                  <span>{reason.label}</span>
                  <span className="tabular-nums">{reason.n.toLocaleString("ko-KR")}곳</span>
                </li>
              ))}
            </ul>
            <p className="text-[10px] text-slate-400">
              한 단지가 여러 조건에 해당해도 깔때기에서는 첫 번째 사유 하나로만 집계합니다.
            </p>
          </div>
        </DraggableModalShell>
      )}
    </section>
  );
}

function FunnelRow({
  step,
  tree,
  onOpenDetail,
}: {
  step: FunnelStep;
  tree?: "branch" | "end";
  onOpenDetail: (step: FunnelStep) => void;
}) {
  const count = step.n.toLocaleString("ko-KR");
  const prefix = tree === "branch" ? "├─ " : tree === "end" ? "└─ " : "";
  const label = `${prefix}${step.label}`;
  const muted = (step.kind === "drop" || step.kind === "split") && step.n === 0;
  const rowClass = clsx(
    "flex items-center justify-between gap-3 px-2.5 py-1.5 text-[11px]",
    tree && "pl-4",
    step.kind === "split" && !tree && "pl-6 text-slate-600 dark:text-slate-300",
    muted && "text-slate-400",
  );

  if (step.kind === "drop" && step.n > 0 && step.reasons.length > 0) {
    return (
      <li>
        <button
          type="button"
          className={clsx(rowClass, "w-full cursor-pointer text-left")}
          onClick={() => onOpenDetail(step)}
        >
          <span>
            {label}
            <span className="ml-1 font-normal text-[10px] text-slate-400">상세 보기</span>
          </span>
          <span className="tabular-nums">{count}</span>
        </button>
      </li>
    );
  }

  return (
    <li className={rowClass}>
      <span className={clsx(step.kind === "remain" && !tree && "font-medium")}>{label}</span>
      <span className="tabular-nums">{count}</span>
    </li>
  );
}

function referenceRows(refs?: Record<string, string>) {
  if (!refs) return [];
  const order: Array<[string, string]> = [
    ["region", "지역"],
    ["asset_type", "유형"],
    ["structure_group", "구조"],
    ["builder_group", "시공사"],
  ];
  return order
    .filter(([key]) => refs[key])
    .map(([key, kind]) => ({
      key,
      kind,
      label: `${kind} ${labelRef(refs[key])}`,
    }));
}

function ReferenceCategoriesLine({ refs }: { refs?: Record<string, string> }) {
  const parts = referenceRows(refs);
  if (!parts.length) return null;
  return (
    <p className="text-[10px] text-slate-500 dark:text-slate-400 leading-snug">
      기준 범주: {parts.map((p) => `${p.kind}=${labelRef(refs?.[p.key])}`).join(" · ")}.
      {refs?.region
        ? " 지역 더미의 기준은 이 읍면동입니다. 다른 지역 계수는 이 절편 대비이고, 가상단지 예측도 이 절편을 씁니다."
        : ""}
      {parts.some((p) => p.key !== "region")
        ? " 유형·시공사·구조 계수는 이 표본에서 가장 많은 범주 대비입니다."
        : ""}
    </p>
  );
}

function labelRef(code?: string) {
  if (!code) return "";
  return ASSET_LABELS[code as keyof typeof ASSET_LABELS] ?? code;
}

function DummySelect({
  label,
  value,
  options,
  reference,
  optionLabel,
  onChange,
}: {
  label: string;
  value: string;
  options: string[];
  reference?: string;
  optionLabel?: (g: string) => string;
  onChange: (g: string | null) => void;
}) {
  const current = value || reference || "";
  const text = optionLabel ?? ((g: string) => g);
  return (
    <label className="block space-y-1">
      <span className="text-slate-500">
        {label}
        {reference ? ` · 기준 ${text(reference)}` : ""}
      </span>
      <select
        className="input"
        value={current}
        onChange={(e) => onChange(e.target.value || null)}
      >
        {reference && (
          <option value={reference}>
            {text(reference)} (기준)
          </option>
        )}
        {options
          .filter((g) => g !== reference)
          .map((g) => (
            <option key={g} value={g}>
              {text(g)}
            </option>
          ))}
      </select>
    </label>
  );
}

function NumField({
  label,
  value,
  onChange,
  disabled,
  step = "1",
}: {
  label: string;
  value?: number | null;
  onChange: (n: number | undefined) => void;
  disabled?: boolean;
  step?: string;
}) {
  return (
    <label className={clsx("block space-y-0.5", disabled && "opacity-40")}>
      <span className="text-slate-500">{label}</span>
      <input
        className="input"
        type="number"
        step={step}
        disabled={disabled}
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))}
      />
    </label>
  );
}
