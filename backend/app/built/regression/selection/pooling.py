"""Local vs Twin Pooling 실측 비교 (V2 — hard gate + 복수 pool 조합).

CH2 Macro 철학("후보는 제안하고 Validation이 선택한다")을 API에서 구현한다.
검증(candidate validation)을 통과한 Twin 후보에 두 가지 hard gate를 추가로
적용한 뒤, 통과한 Twin들로 pool 조합(상위 1개 / 상위 3개 / 전체)을 만들어
Local과 **동일 변수블록**으로 함께 적합·비교한다.

Hard gate (D-066):
- 인접성: anchor와 같은 시도이거나 인접 시도 — 우주 제한.
- 거래가격·㎡당 중위는 선정 문이 아님. 붙인 뒤 탐색/확인 CV와 계수 안정으로 검증.

V1.5(단일 pool, hard gate 없음)의 후속이며, `PoolingEvaluation.candidates`가
Local 포함 N개 후보를 모두 담는다는 점이 이전 버전과의 주요 차이다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import pandas as pd

from app.built.regression.candidates.adjacency import is_adjacent_region
from app.built.regression.candidates.base import MIN_REGION_N, CandidateSpec
from app.built.regression.candidates.factory import (
    fetch_candidate_rows,
    postprocess_candidate_rows,
    region_counts_from_frame,
    region_price_levels_from_db,
    select_candidate_regions,
)
from app.built.regression.region_features import (
    attach_region_features,
    is_region_block,
    normalize_region_feature_tier,
    region_blocks_for_asset,
)
from app.recommendation.built_pool import filter_pool_by_coverage
from app.built.regression.selection.blocks import BlockId, spec_from_blocks
from app.built.regression.selection.context import SelectionContext, with_complete_case
from app.built.regression.price_index import TimeAdjuster, last_complete_year
from app.built.regression.selection.fit import BlockFitResult, fit_best_scale, fit_block_subset
from app.built.regression.selection.best_subset import run_group_best_subset
from app.built.regression.signature import BUILT_REGRESSION_SIGNATURE_EXCLUDE_PREFIX
from app.built.schemas import (
    DecisionConfidence,
    PoolingCandidateMetrics,
    PoolRefit,
    PoolingEvaluation,
    RegressionSelectionRequest,
    ResponseScale,
    TwinGateResult,
)
from app.recommendation.twin_structure import key_coefficients_from_fit

PRICE_RATIO_MIN = 0.5
PRICE_RATIO_MAX = 2.0
PoolingMode = Literal["diagnose", "optimize"]


@dataclass(frozen=True)
class AnchorSampleCheck:
    code: str
    status: Literal["ok", "thin", "empty_by_filter", "error"]
    raw_count: int | None
    effective_count: int | None
    reason: str | None = None
    local_count: int | None = None


@dataclass
class PoolSampleAudit:
    anchor_codes: tuple[str, ...]
    raw_counts: dict[str, int]
    anchors: list[AnchorSampleCheck] = field(default_factory=list)
    fitted_twins: tuple[str, ...] = ()
    fitted_counts: dict[str, int] = field(default_factory=dict)
    refit: PoolRefit | None = None

    def record_fit(self, local_ctx, pool_ctx, pool_codes, twin_codes, fit, req, region_col) -> None:
        fitted_rows = pool_ctx.df.loc[fit.x_const.index]
        self.check_anchors(local_ctx, fitted_rows, pool_codes)
        self.fitted_twins = twin_codes
        self.fitted_counts = region_counts_from_frame(fitted_rows, admin_level=pool_ctx.admin_level)
        self.refit = _pool_refit_contract(pool_ctx, fit, req, region_col)

    def below_minimum(self) -> dict[str, int]:
        return {
            code: self.fitted_counts.get(code, 0)
            for code in self.fitted_twins
            if self.fitted_counts.get(code, 0) < MIN_REGION_N
        }

    def lookup_failed(self) -> None:
        self.anchors = [
            AnchorSampleCheck(code, "error", self.raw_counts.get(code), None, "lookup_failed")
            for code in self.anchor_codes
        ]

    @property
    def has_error(self) -> bool:
        return any(item.status == "error" for item in self.anchors)

    def check_anchors(self, local_ctx, df, pool_codes: tuple[str, ...]) -> None:
        level = local_ctx.admin_level
        local_counts = region_counts_from_frame(local_ctx.df, admin_level=level)
        pool_counts = region_counts_from_frame(df, admin_level=level)
        self.anchors = []
        for code in dict.fromkeys((*self.anchor_codes, *local_counts)):
            raw = self.raw_counts.get(code, 0)
            n = pool_counts.get(code, 0)
            reason = None
            if code not in pool_codes:
                status, reason = "error", "missing_from_query"
            elif not n and local_counts.get(code, 0):
                status, reason = "error", "local_rows_missing"
            elif n >= MIN_REGION_N:
                status = "ok"
            elif n:
                status = "thin"
            elif raw:
                status = "empty_by_filter"
            else:
                status, reason = "error", "not_found_in_ledger"
            self.anchors.append(AnchorSampleCheck(code, status, raw, n, reason, local_counts.get(code, 0)))


def accepted_twin_region_codes(
    accepted: tuple[CandidateSpec, ...],
    anchor_codes: tuple[str, ...],
) -> tuple[str, ...]:
    """검증을 통과한 Twin 후보들의 지역코드 합집합 — anchor 자체는 제외."""
    twin_codes: set[str] = set()
    for spec in accepted:
        if spec.provider_id == "profile_twin":
            twin_codes.update(spec.region_codes)
    twin_codes.difference_update(anchor_codes)
    return tuple(sorted(twin_codes))


def _ordered_twin_rows(
    profile_twin_neighbors: list[dict[str, object]] | None,
    structurally_accepted: set[str],
) -> list[tuple[str, float | None]]:
    """요청에 담긴 순위 순서를 보존하며 구조 검증을 통과한 Twin만 남긴다."""
    out: list[tuple[str, float | None]] = []
    seen: set[str] = set()
    for row in profile_twin_neighbors or []:
        code = str(row.get("region_code") or row.get("twin_region_code") or "").strip()
        if not code or code not in structurally_accepted or code in seen:
            continue
        seen.add(code)
        score = row.get("similarity_score")
        out.append((code, float(score) if isinstance(score, (int, float)) else None))
    return out


def _combine_anchor_price(price_levels: dict[str, float], anchor_codes: tuple[str, ...]) -> float | None:
    values = [price_levels[c] for c in anchor_codes if c in price_levels]
    if not values:
        return None
    return sum(values) / len(values)


def _apply_hard_gates(
    ordered_twins: list[tuple[str, float | None]],
    *,
    anchor_region_codes: tuple[str, ...],
    price_levels: dict[str, float],
) -> list[TwinGateResult]:
    anchor_price = _combine_anchor_price(price_levels, anchor_region_codes)
    gates: list[TwinGateResult] = []
    for rank, (code, similarity) in enumerate(ordered_twins, start=1):
        reasons: list[str] = []
        adjacency_ok = is_adjacent_region(anchor_region_codes, code)
        if not adjacency_ok:
            reasons.append("인접성 gate 실패 — anchor와 같거나 인접한 시도가 아님")

        price_ratio: float | None = None
        price_gate: bool | None = None
        twin_price = price_levels.get(code)
        if anchor_price and twin_price is not None:
            price_ratio = round(twin_price / anchor_price, 3)
            price_gate = PRICE_RATIO_MIN <= price_ratio <= PRICE_RATIO_MAX
            if not price_gate:
                reasons.append(
                    f"㎡당 중위 비율 {price_ratio:.2f} (참고, 선정 제외 아님)"
                )
        else:
            reasons.append("가격수준 표본 부족으로 gate 생략")

        # 거래가격·㎡당 중위는 후보 선정 문이 아니다 (D-066). 인접만 하드 컷.
        if price_ratio is not None:
            reasons.append("가격 비율은 참고만 — 선정 기준으로 쓰지 않음")
        accepted = adjacency_ok
        gates.append(
            TwinGateResult(
                region_code=code,
                rank=rank,
                similarity_score=similarity,
                price_ratio=price_ratio,
                price_gate=price_gate,
                adjacency_gate=adjacency_ok,
                accepted=accepted,
                reasons=reasons,
            )
        )
    return gates


def research_full_twin_pool(
    conn,
    *,
    local_ctx: SelectionContext,
    req: RegressionSelectionRequest,
    search_pool: list[BlockId] | list[str],
    anchor_region_codes: tuple[str, ...],
    twin_region_codes: tuple[str, ...],
    admin_level: str,
    region_col: str | None,
    local_fit: BlockFitResult | None = None,
    force_region_leaf: bool = False,
    forced_region_col: str | None = None,
    gate_anchor_region_codes: tuple[str, ...] | None = None,
    source_rows: pd.DataFrame | None = None,
    sample_audit: PoolSampleAudit | None = None,
) -> PoolingCandidateMetrics | None:
    """통과한 선택 지역을 모두 합쳐 Stage1과 같은 예측형 풀로 식을 다시 고른다."""
    _gates, passed = filter_twins_by_hard_gates(
        conn,
        req=req,
        anchor_region_codes=(
            anchor_region_codes if gate_anchor_region_codes is None else gate_anchor_region_codes
        ),
        twin_region_codes=twin_region_codes,
        admin_level=admin_level,
    )
    if not passed:
        return None
    selected = tuple(passed)
    return _research_pool_variant(
        conn,
        local_ctx=local_ctx,
        req=req,
        search_pool=search_pool,
        variant_id="twin_research",
        label="Local + 선택 지역 · 재탐색",
        anchor_region_codes=anchor_region_codes,
        twin_codes=selected,
        admin_level=admin_level,
        region_col=region_col,
        prefix_k=len(selected),
        local_fit=local_fit,
        local_region_col=region_col,
        force_region_leaf=force_region_leaf,
        forced_region_col=forced_region_col,
        source_rows=source_rows,
        sample_audit=sample_audit,
    )


def filter_twins_by_hard_gates(
    conn,
    *,
    req: RegressionSelectionRequest,
    anchor_region_codes: tuple[str, ...],
    twin_region_codes: tuple[str, ...],
    admin_level: str,
) -> tuple[list[TwinGateResult], list[str]]:
    """Twin hard gate만 적용 — 통과 region_code 목록(순위 유지)을 반환한다."""
    ordered_twins = _ordered_twin_rows(req.profile_twin_neighbors, set(twin_region_codes))
    if not ordered_twins:
        return [], []

    twin_codes = tuple(code for code, _ in ordered_twins)
    price_levels = region_price_levels_from_db(
        conn,
        admin_level=admin_level,
        region_codes=tuple(dict.fromkeys((*anchor_region_codes, *twin_codes))),
        asset_type=req.asset_type,
        contract_year_from=req.contract_year_from,
        contract_year_to=req.contract_year_to,
        as_of_month=req.as_of_month,
        window_years=req.window_years,
        include_partial=bool(getattr(req, "include_partial", False)),
    )
    gates = _apply_hard_gates(
        ordered_twins,
        anchor_region_codes=anchor_region_codes,
        price_levels=price_levels,
    )
    passed = [g.region_code for g in gates if g.accepted]
    return gates, passed


def _selected_pool_variant(
    gate_passed_codes: list[str],
) -> list[tuple[str, str, tuple[str, ...], int]]:
    """사용자가 고른 지역만 한 표본으로 합친다."""
    codes = tuple(gate_passed_codes)
    label = "Local + 선택 지역" if len(codes) > 1 else "Local + 선택 1곳"
    return [("twin_selected", label, codes, len(codes))]


def _pool_variants(gate_passed_codes: list[str]) -> list[tuple[str, str, tuple[str, ...], int]]:
    """구조 순위 접두만 실험 — 1위, 1·2위, … (조합 검색 없음)."""
    out: list[tuple[str, str, tuple[str, ...], int]] = []
    for k in range(1, len(gate_passed_codes) + 1):
        codes = tuple(gate_passed_codes[:k])
        if k == 1:
            label = "Local + Twin 1위"
        else:
            nums = "·".join(str(i) for i in range(1, k + 1))
            label = f"Local + Twin {nums}위"
        out.append((f"twin_prefix_k{k}", label, codes, k))
    return out


def _metrics_from_fit(
    candidate_id: str,
    label: str,
    fit: BlockFitResult,
    region_codes: tuple[str, ...],
    *,
    blocks: list[BlockId] | list[str] | None = None,
    prefix_k: int = 0,
    sample_lock_blocks: list[str] | None = None,
) -> PoolingCandidateMetrics:
    block_list = list(blocks) if blocks is not None else []
    lock = list(sample_lock_blocks) if sample_lock_blocks is not None else block_list
    return PoolingCandidateMetrics(
        candidate_id=candidate_id,
        label=label,
        n=fit.n,
        region_codes=list(region_codes),
        adj_r_squared=fit.adj_r_squared,
        mape=fit.mape,
        cv_mape=fit.cv_mape,
        cv_folds=fit.cv_folds,
        confirm_cv_mape=fit.confirm_cv_mape,
        confirm_cv_folds=fit.confirm_cv_folds,
        aic=fit.aic,
        bic=fit.bic,
        joint_f_tests=fit.joint_f_tests,
        blocks=block_list,
        response_scale=fit.response_scale,
        prefix_k=prefix_k,
        key_coefficients=key_coefficients_from_fit(fit),
        sample_lock_blocks=lock,
    )


def _pool_adjuster(
    local_ctx: SelectionContext, pooled_rows, req_as_of: str | None = None
) -> TimeAdjuster | None:
    """pool 후보의 시점 보정 지수원.

    pool은 anchor + Twin이라 여러 시군구가 섞이므로 anchor의 시군구 지수를 그대로 쓸 수
    없다. 대신 pool 자기 표본에서 지수를 세운다. Local은 시군구 지수, pool은 pool 지수로
    각자 창의 **같은 마지막 연도**까지 환산하므로 두 CV-MAPE는 계속 비교 가능하다.
    한쪽만 보정하면 Twin 판정이 보정 효과를 모형 차이로 잘못 읽는다.
    """
    if local_ctx.time_adjuster is None:
        return None
    return TimeAdjuster(pooled_rows, max_complete_year=last_complete_year(req_as_of))


def _cv_phases(
    df,
    blocks,
    response_scale,
    *,
    unified: bool,
    region_col: str | None,
    time_adjuster: TimeAdjuster | None = None,
    score_ids: set | None = None,
):
    from app.built.regression.selection.fit import _rolling_time_cv_mape

    mask = None
    if score_ids is not None and "transaction_id" in df.columns:
        mask = df["transaction_id"].isin(score_ids)
    return _rolling_time_cv_mape(
        df,
        spec_from_blocks(blocks),
        unified=unified,
        response_scale=response_scale,
        region_col=region_col,
        holdout_last_year=True,
        time_adjuster=time_adjuster,
        score_mask=mask,
    )


def _attach_search_confirm_cv(
    metrics: PoolingCandidateMetrics,
    df,
    *,
    unified: bool,
    region_col: str | None,
    time_adjuster: TimeAdjuster | None = None,
    score_ids: set | None = None,
) -> PoolingCandidateMetrics:
    if not metrics.blocks or metrics.response_scale is None:
        return metrics
    from app.built.regression.selection.fit import search_evaluation_complete

    search, confirm = _cv_phases(
        df,
        metrics.blocks,
        metrics.response_scale,
        unified=unified,
        region_col=region_col,
        time_adjuster=time_adjuster,
        score_ids=score_ids,
    )
    if search_evaluation_complete(search):
        metrics.cv_mape = search.mape
        metrics.cv_folds = search.folds
    else:
        metrics.cv_mape = None
        metrics.cv_folds = search.folds
    metrics.confirm_cv_mape = confirm.mape
    metrics.confirm_cv_folds = confirm.folds
    metrics.search_eval_n = int(search.n_trades) if search.mape is not None else None
    metrics.confirm_eval_n = int(confirm.n_trades) if confirm.mape is not None else None
    return metrics


def _anchor_common_ids(local_df, pooled_df) -> set | None:
    """두 표본 모두에 남은 내 지역 거래 id. 한쪽에 id 열이 없으면 None (기존 채점).

    id 열은 있는데 공통 거래가 0건이면 **빈 집합**을 돌려준다. 이때 전체 Twin 거래로
    채점하면 Local과 다른 거래를 비교하게 되므로, 호출 측이 「계산 불가」로 둔다 (T-2 보완).
    """
    if "transaction_id" not in getattr(local_df, "columns", ()) or "transaction_id" not in getattr(
        pooled_df, "columns", ()
    ):
        return None
    local_ids = set(local_df["transaction_id"].dropna().tolist())
    pooled_ids = set(pooled_df["transaction_id"].dropna().tolist())
    return local_ids & pooled_ids


def _attach_paired_anchor_cv(
    metrics: PoolingCandidateMetrics,
    *,
    local_ctx: SelectionContext,
    local_fit: BlockFitResult | None,
    local_region_col: str | None,
    pooled_ctx: SelectionContext,
    twin_region_col: str | None,
) -> PoolingCandidateMetrics:
    """T-2: Local·Twin을 **같은 내 지역 검증거래**로 채점한다.

    학습: Local = 내 지역, Twin = 내 지역 + 쌍둥이 (둘 다 연도 < t 만).
    채점: 두 표본에 공통으로 남은 내 지역 거래만. 확인 CV도 같은 원칙.
    시점 보정 지수는 각자의 것을 쓴다 — 제품 기본 time_adjust=False(D-075)라 기본 경로 영향 없음.
    """
    common = _anchor_common_ids(local_ctx.df, pooled_ctx.df)
    if common is not None and not common:
        # 공통 내 지역 거래 0건 — 전체 Twin 거래로 채점하는 fallback 없이 탐색·확인 CV 모두
        # 계산 불가로 둔다. Twin 판단은 판정 보류(T-1·T-5) 경로로 간다.
        metrics.cv_mape = None
        metrics.cv_folds = 0
        metrics.confirm_cv_mape = None
        metrics.confirm_cv_folds = 0
        metrics.search_eval_n = 0
        metrics.confirm_eval_n = 0
        metrics.scored_on = "anchor_common"
        metrics.paired_local_cv_mape = None
        metrics.paired_local_confirm_cv_mape = None
        metrics.paired_local_search_eval_n = 0
        metrics.paired_local_confirm_eval_n = 0
        return metrics
    metrics = _attach_search_confirm_cv(
        metrics,
        pooled_ctx.df,
        unified=local_ctx.unified,
        region_col=twin_region_col,
        time_adjuster=pooled_ctx.time_adjuster,
        score_ids=common,
    )
    if common is None or local_fit is None:
        return metrics
    from app.built.regression.selection.fit import search_evaluation_complete

    l_search, l_confirm = _cv_phases(
        local_ctx.df,
        list(local_fit.blocks),
        local_fit.response_scale,
        unified=local_ctx.unified,
        region_col=local_region_col,
        time_adjuster=local_ctx.time_adjuster,
        score_ids=common,
    )
    metrics.scored_on = "anchor_common"
    metrics.paired_local_cv_mape = l_search.mape if search_evaluation_complete(l_search) else None
    metrics.paired_local_confirm_cv_mape = l_confirm.mape
    metrics.paired_local_search_eval_n = int(l_search.n_trades) if l_search.mape is not None else None
    metrics.paired_local_confirm_eval_n = int(l_confirm.n_trades) if l_confirm.mape is not None else None
    return metrics


def fetch_pool_source_rows(
    conn, req: RegressionSelectionRequest, admin_level: str, region_codes: tuple[str, ...]
) -> pd.DataFrame:
    """Fetch once before the price IQR and enrichment age filter are applied."""
    return fetch_candidate_rows(
        conn,
        admin_level=admin_level,
        region_codes=region_codes,
        asset_type=req.asset_type,
        contract_year_from=req.contract_year_from,
        contract_year_to=req.contract_year_to,
        as_of_month=req.as_of_month,
        window_years=req.window_years,
        include_partial=req.include_partial,
        enrich=req.enrich,
        req=req,
        defer_postprocessing=True,
    )


def build_pool_frame(
    source_rows: pd.DataFrame,
    *,
    req: RegressionSelectionRequest,
    local_ctx: SelectionContext,
    region_codes: tuple[str, ...] | None,
    blocks: list[BlockId] | list[str],
    region_col: str | None,
    scope_label: str = "",
    search: bool = False,
) -> tuple[SelectionContext, list[BlockId] | list[str]]:
    """Select one pool, then apply its IQR, enrichments and complete-case lock."""
    admin_level = local_ctx.admin_level
    rows = source_rows
    if region_codes is not None:
        rows = select_candidate_regions(rows, admin_level=admin_level, region_codes=region_codes)
    rows = postprocess_candidate_rows(rows, enrich=req.enrich, req=req)
    if "transaction_id" in rows.columns:
        # The same pool may be returned in a different SQL order on a later request.
        rows = rows.sort_values("transaction_id", kind="stable")
    if req.include_region_features or any(is_region_block(str(b)) for b in blocks):
        pv = (req.profile_version or "v2.1-national").strip() or "v2.1-national"
        wy = int(req.profile_window_years or req.window_years or 3)
        tier = normalize_region_feature_tier(req.region_feature_tier)
        rows = attach_region_features(
            rows, profile_version=pv, window_years=wy,
            block_ids=region_blocks_for_asset(req.asset_type, tier=tier),
        )

    ctx = SelectionContext(
        df=rows,
        scope_label=scope_label,
        admin_level=admin_level,
        addr4_city=local_ctx.addr4_city,
        mode=local_ctx.mode,
        unified=local_ctx.unified,
        time_adjuster=_pool_adjuster(local_ctx, rows, req.as_of_month) if not rows.empty else None,
    )
    if search:
        blocks, _ = filter_pool_by_coverage(ctx, list(blocks))
    return with_complete_case(ctx, list(blocks), region_col=region_col), blocks


def _pool_refit_contract(
    pool_ctx: SelectionContext, fit: BlockFitResult, req: RegressionSelectionRequest, region_col: str | None
) -> PoolRefit | None:
    if pool_ctx.admin_level not in ("eupmyeondong", "beopjungri"):
        return None
    from app.built.regression.price_index import deflate_prices
    from app.regression_contracts import build_analysis_context

    rows = pool_ctx.df
    if pool_ctx.time_adjuster is not None:
        rows = deflate_prices(rows, pool_ctx.time_adjuster.full())
    analysis = build_analysis_context(
        request={}, rows=rows.loc[fit.x_const.index],
        coefficients=[dict(name=str(name), estimate=float(value)) for name, value in fit.model.params.items()],
        observation_unit="transaction", target="price", target_unit="만원",
        response_scale=fit.response_scale, fit_n=fit.n,
        signature_exclude_prefix=BUILT_REGRESSION_SIGNATURE_EXCLUDE_PREFIX,
    )
    return PoolRefit(
        admin_level=pool_ctx.admin_level,
        region_column=region_col if fit.variables.region_leaf_dummy else None,
        model_signature=analysis.model_signature,
        profile_version=req.profile_version,
        profile_window_years=req.profile_window_years,
        include_region_features=req.include_region_features,
        region_feature_tier=req.region_feature_tier,
    )


def _fit_pool_variant(
    conn,
    *,
    local_ctx: SelectionContext,
    req: RegressionSelectionRequest,
    blocks: list[BlockId] | list[str],
    variant_id: str,
    label: str,
    anchor_region_codes: tuple[str, ...],
    twin_codes: tuple[str, ...],
    admin_level: str,
    region_col: str | None,
    response_scale: ResponseScale | None = None,
    prefix_k: int = 0,
    local_fit: BlockFitResult | None = None,
    local_region_col: str | None = None,
    source_rows: pd.DataFrame | None = None,
    sample_audit: PoolSampleAudit | None = None,
) -> PoolingCandidateMetrics | None:
    pool_codes = tuple(dict.fromkeys((*anchor_region_codes, *twin_codes)))
    subset_codes = pool_codes if source_rows is not None else None
    if source_rows is None:
        source_rows = fetch_pool_source_rows(conn, req, admin_level, pool_codes)
    pooled_ctx, _ = build_pool_frame(
        source_rows, req=req, local_ctx=local_ctx, region_codes=subset_codes,
        blocks=blocks, region_col=region_col, scope_label=variant_id,
    )
    if sample_audit is not None:
        sample_audit.check_anchors(local_ctx, pooled_ctx.df, pool_codes)
        if sample_audit.has_error:
            return None
    if pooled_ctx.df.empty or pooled_ctx.selection_n < local_ctx.selection_n:
        # pool은 anchor를 포함하므로 정상적으로는 Local 표본 이상이어야 한다.
        return None

    if response_scale is not None:
        pooled_fit = fit_block_subset(
            pooled_ctx.df,
            blocks,
            unified=local_ctx.unified,
            response_scale=response_scale,
            region_col=region_col,
            admin_level=admin_level,
            time_adjuster=pooled_ctx.time_adjuster,
        )
        _cmp = None
    else:
        pooled_fit, _cmp = fit_best_scale(
            pooled_ctx.df,
            blocks,
            unified=local_ctx.unified,
            region_col=region_col,
            admin_level=admin_level,
            time_adjuster=pooled_ctx.time_adjuster,
        )
    if pooled_fit is None:
        return None
    if sample_audit is not None:
        sample_audit.record_fit(local_ctx, pooled_ctx, pool_codes, twin_codes, pooled_fit, req, region_col)
        if sample_audit.has_error:
            return None
    metrics = _metrics_from_fit(
        variant_id,
        label,
        pooled_fit,
        pool_codes,
        blocks=blocks,
        prefix_k=prefix_k,
    )
    return _attach_paired_anchor_cv(
        metrics,
        local_ctx=local_ctx,
        local_fit=local_fit,
        local_region_col=local_region_col,
        pooled_ctx=pooled_ctx,
        twin_region_col=region_col,
    )


def _research_pool_variant(
    conn,
    *,
    local_ctx: SelectionContext,
    req: RegressionSelectionRequest,
    search_pool: list[BlockId] | list[str],
    variant_id: str,
    label: str,
    anchor_region_codes: tuple[str, ...],
    twin_codes: tuple[str, ...],
    admin_level: str,
    region_col: str | None,
    prefix_k: int = 0,
    local_fit: BlockFitResult | None = None,
    local_region_col: str | None = None,
    force_region_leaf: bool = False,
    forced_region_col: str | None = None,
    source_rows: pd.DataFrame | None = None,
    sample_audit: PoolSampleAudit | None = None,
) -> PoolingCandidateMetrics | None:
    """확장 표본 위에서 stage1과 동일 SSOT 풀로 best-subset 재탐색.

    `force_region_leaf`(T-3, 제품 Twin2): 재탐색으로 고른 식에 Twin1과 같이 지역 더미를
    붙여 다시 적합한다. 지역마다 금액 수준이 다른데 공통 절편 하나로 섞이는 것을 막는다.
    재적합이 안 되거나 지역 더미가 식별되지 않으면 더미 없는 식을 두고 사유를 남긴다.
    """
    pool_codes = tuple(dict.fromkeys((*anchor_region_codes, *twin_codes)))
    subset_codes = pool_codes if source_rows is not None else None
    if source_rows is None:
        source_rows = fetch_pool_source_rows(conn, req, admin_level, pool_codes)
    leaf_col = forced_region_col if force_region_leaf and forced_region_col else region_col
    pooled_ctx, pool_blocks = build_pool_frame(
        source_rows, req=req, local_ctx=local_ctx, region_codes=subset_codes,
        blocks=search_pool, region_col=leaf_col, scope_label=variant_id, search=True,
    )
    if sample_audit is not None:
        sample_audit.check_anchors(local_ctx, pooled_ctx.df, pool_codes)
        if sample_audit.has_error:
            return None
    if not pool_blocks or pooled_ctx.df.empty or pooled_ctx.selection_n < local_ctx.selection_n:
        return None
    pool_spec = spec_from_blocks(pool_blocks)

    req_for_fit = req.model_copy(update={"variables": pool_spec})
    from app.recommendation.built_pool import fit_is_offerable

    result = run_group_best_subset(
        pooled_ctx, req_for_fit, pool_blocks, eligible=fit_is_offerable
    )
    if result is None:
        return None
    from app.recommendation.ranks import pick_primary_predictive

    primary = pick_primary_predictive(
        result.by_cv_mape, result.by_mape, result.by_aic, result.by_partial_cv
    )
    if primary is None:
        return None
    chosen_fit = primary.fit
    chosen_blocks = list(primary.blocks)
    dummy_note = None
    fit_region_col = region_col
    if force_region_leaf:
        dummy_note, chosen_fit, chosen_blocks, fit_region_col = _with_region_dummy(
            pooled_ctx,
            primary,
            unified=local_ctx.unified,
            admin_level=admin_level,
            region_col=leaf_col,
            fallback_region_col=region_col,
        )
    if sample_audit is not None:
        sample_audit.record_fit(local_ctx, pooled_ctx, pool_codes, twin_codes, chosen_fit, req, fit_region_col)
        if sample_audit.has_error:
            return None
    metrics = _metrics_from_fit(
        variant_id,
        label,
        chosen_fit,
        pool_codes,
        blocks=chosen_blocks,
        prefix_k=prefix_k,
        sample_lock_blocks=list(pool_blocks),
    )
    metrics.region_dummy_note = dummy_note
    return _attach_paired_anchor_cv(
        metrics,
        local_ctx=local_ctx,
        local_fit=local_fit,
        local_region_col=local_region_col,
        pooled_ctx=pooled_ctx,
        twin_region_col=fit_region_col,
    )


def _with_region_dummy(
    pooled_ctx: SelectionContext,
    primary,
    *,
    unified: bool,
    admin_level: str,
    region_col: str | None,
    fallback_region_col: str | None,
):
    """T-3: 재탐색 식 + region_leaf 재적합. 식별·적합이 안 되면 원래 식과 사유를 돌려준다."""
    blocks = list(primary.blocks)
    if "region_leaf" in blocks:
        return "지역 더미 포함 (재탐색 식에 이미 있음)", primary.fit, blocks, region_col
    if not region_col or region_col not in pooled_ctx.df.columns:
        return "지역 열이 없어 지역 더미를 적용하지 못했습니다.", primary.fit, blocks, fallback_region_col
    levels = pooled_ctx.df[region_col].dropna().astype(str).str.strip()
    if levels[levels != ""].nunique() < 2:
        return "확장 표본의 지역이 하나뿐이라 지역 더미를 적용하지 않았습니다.", primary.fit, blocks, fallback_region_col
    with_leaf = [*blocks, "region_leaf"]
    try:
        fit = fit_block_subset(
            pooled_ctx.df,
            with_leaf,
            unified=unified,
            response_scale=primary.fit.response_scale,
            region_col=region_col,
            admin_level=admin_level,
            time_adjuster=pooled_ctx.time_adjuster,
        )
    except Exception:  # noqa: BLE001 — 더미 재적합 실패가 Twin2를 막으면 안 된다
        fit = None
    if fit is None:
        return "지역 더미를 넣은 식을 적합하지 못해 더미 없는 재탐색 식을 표시합니다.", primary.fit, blocks, fallback_region_col
    model = getattr(fit, "model", None)
    if model is not None:
        from app.built.regression.engine import nonidentifiable_columns

        names = [str(c) for c in model.params.index]
        bad = [c for c in nonidentifiable_columns(model.model.exog, names) if c.startswith("loc_")]
        if bad:
            return (
                "지역 더미가 다른 변수와 겹쳐 식별되지 않아 더미 없는 재탐색 식을 표시합니다.",
                primary.fit,
                blocks,
                fallback_region_col,
            )
    return "지역 더미 포함 (재탐색 식 + 지역 더미, Twin1과 같은 처리)", fit, with_leaf, region_col


def _primary_value(c: PoolingCandidateMetrics) -> float | None:
    """Twin 판정에 쓰는 유일한 지표 — 탐색 CV-MAPE.

    예전에는 CV가 없을 때 AIC로 대체했는데, AIC는 표본이 다르면 비교할 수 없다.
    로그우도가 n에 따라 커지므로 pool(n이 큼)이 구조적으로 불리해지고, CV-MAPE(%)와
    AIC를 한 정렬 키에 섞어 쓰기도 했다. D-073의 「예측력으로 판정, n만으로 채택 금지」에
    따라 예측력 지표가 없으면 판정하지 않는다 (Local 유지).
    """
    return c.cv_mape


def _rank_candidates(candidates: list[PoolingCandidateMetrics]) -> list[PoolingCandidateMetrics]:
    scored = [(c, v) for c in candidates if (v := _primary_value(c)) is not None]
    scored.sort(key=lambda pair: pair[1])
    return [c for c, _ in scored] or list(candidates[:1])


def _decision_confidence(a: float, b: float) -> DecisionConfidence:
    """1·2위 후보 간 상대 격차 기반 별점 — CANDIDATE_EVALUATION_DESIGN §5.4 1차 구현.

    임계값은 초기 휴리스틱이며 운영 데이터로 재보정할 계획이다 (`[현재]`).
    """
    top, second = sorted((a, b))
    gap = second - top
    rel_gap = gap / top if top else 0.0
    if rel_gap >= 0.30:
        stars, grade = 5, "A"
    elif rel_gap >= 0.15:
        stars, grade = 4, "B"
    elif rel_gap >= 0.07:
        stars, grade = 3, "C"
    elif rel_gap >= 0.02:
        stars, grade = 2, "D"
    else:
        stars, grade = 1, "E"
    return DecisionConfidence(
        stars=stars,
        grade=grade,
        metric_gap_pct=round(rel_gap * 100, 1),
        note=f"1위·2위 후보 간 격차 {rel_gap * 100:.1f}%p 기준 (V1 휴리스틱)",
    )


def _decision_reason(ranked: list[PoolingCandidateMetrics]) -> str:
    winner = ranked[0]
    winner_value = _primary_value(winner)
    if len(ranked) < 2 or winner_value is None:
        return f"{winner.label}만 적합 가능해 선택합니다."
    runner = ranked[1]
    runner_value = _primary_value(runner)
    return (
        f"CV-MAPE 기준 {winner.label}({winner_value:.2f}%)이 "
        f"{runner.label}({runner_value:.2f}%)보다 우수해 선택합니다. "
        f"(Local + Twin Pooling {len(ranked) - 1}개 조합 중 비교)"
    )


def evaluate_pooling_candidates(
    conn,
    *,
    local_ctx: SelectionContext,
    req: RegressionSelectionRequest,
    blocks: list[BlockId] | list[str],
    local_fit: BlockFitResult,
    anchor_region_codes: tuple[str, ...],
    twin_region_codes: tuple[str, ...],
    admin_level: str,
    region_col: str | None,
    fixed_response_scale: ResponseScale | None = None,
    mode: PoolingMode = "diagnose",
    twin_blocks: list[BlockId] | list[str] | None = None,
    twin_region_col: str | None = None,
    pool_mode: str = "prefix",
    source_rows: pd.DataFrame | None = None,
    gate_anchor_region_codes: tuple[str, ...] | None = None,
    sample_audit: PoolSampleAudit | None = None,
) -> PoolingEvaluation:
    """Local과 Twin 접두 표본을 실측 비교한다.

    mode=diagnose (제품 Stage2): Twin 적합은 twin_blocks(없으면 Local 식)와 척도를
    고정하고 Twin n만 보탠다. Local 후보는 local_fit 그대로.
    mode=optimize: 확장 표본에서 best-subset 재탐색 — 관리자 Lab 전용.
    """
    frozen_blocks = list(local_fit.blocks or blocks)
    diagnose_blocks = list(twin_blocks) if twin_blocks is not None else frozen_blocks
    diagnose_region_col = region_col if twin_region_col is None else twin_region_col
    local_metrics = _metrics_from_fit(
        "local",
        "현재 지역만 (Local)",
        local_fit,
        anchor_region_codes,
        blocks=frozen_blocks,
        prefix_k=0,
    )
    local_metrics = _attach_search_confirm_cv(
        local_metrics,
        local_ctx.df,
        unified=local_ctx.unified,
        region_col=region_col,
        time_adjuster=local_ctx.time_adjuster,
    )

    gates, gate_passed_codes = filter_twins_by_hard_gates(
        conn,
        req=req,
        anchor_region_codes=(
            anchor_region_codes if gate_anchor_region_codes is None else gate_anchor_region_codes
        ),
        twin_region_codes=twin_region_codes,
        admin_level=admin_level,
    )
    if not twin_region_codes or not gates:
        return PoolingEvaluation(
            candidates=[local_metrics],
            decision="local",
            decision_reason="검증을 통과한 Twin 후보가 없어 Local만 사용합니다.",
            twin_gates=gates,
        )

    if not gate_passed_codes:
        return PoolingEvaluation(
            candidates=[local_metrics],
            decision="local",
            decision_reason="Twin 후보가 인접 시도 문에서 모두 제외되어 Local만 사용합니다.",
            twin_gates=gates,
        )

    all_candidates = [local_metrics]
    variants = (
        _selected_pool_variant(gate_passed_codes)
        if pool_mode == "selected"
        else _pool_variants(gate_passed_codes)
    )
    for variant_id, label, codes, prefix_k in variants:
        if mode == "optimize":
            metrics = _research_pool_variant(
                conn,
                local_ctx=local_ctx,
                req=req,
                search_pool=blocks,
                variant_id=variant_id,
                label=label,
                anchor_region_codes=anchor_region_codes,
                twin_codes=codes,
                admin_level=admin_level,
                region_col=region_col,
                prefix_k=prefix_k,
                local_fit=local_fit,
                local_region_col=region_col,
            )
        else:
            metrics = _fit_pool_variant(
                conn,
                local_ctx=local_ctx,
                req=req,
                blocks=diagnose_blocks,
                variant_id=variant_id,
                label=label,
                anchor_region_codes=anchor_region_codes,
                twin_codes=codes,
                admin_level=admin_level,
                region_col=diagnose_region_col,
                response_scale=fixed_response_scale or getattr(local_fit, "response_scale", None),
                prefix_k=prefix_k,
                local_fit=local_fit,
                local_region_col=region_col,
                **({"source_rows": source_rows} if source_rows is not None else {}),
                **({"sample_audit": sample_audit} if sample_audit is not None else {}),
            )
        if metrics is not None:
            all_candidates.append(metrics)

    if len(all_candidates) == 1:
        return PoolingEvaluation(
            candidates=all_candidates,
            decision="local",
            decision_reason="gate를 통과한 Twin으로 pool을 적합할 수 없어 Local만 사용합니다.",
            twin_gates=gates,
        )

    ranked = _rank_candidates(all_candidates)
    ranked_values = [c for c in ranked if _primary_value(c) is not None]
    if len(ranked_values) < 2:
        # 양쪽 탐색 CV가 있어야 예측력을 견줄 수 있다. 마지막 연도를 홀드아웃하면
        # 얇은 Local은 fold를 못 만들 수 있고(D-074), 그때는 판정하지 않는다.
        missing = [c.label for c in all_candidates if _primary_value(c) is None]
        return PoolingEvaluation(
            candidates=all_candidates,
            decision="local",
            decision_reason=(
                f"{', '.join(missing)}의 탐색 CV를 낼 수 없어(표본·연도 부족) "
                "Twin 채택 여부를 판정하지 않고 Local을 유지합니다."
            ),
            twin_gates=gates,
        )

    confidence = _decision_confidence(
        _primary_value(ranked_values[0]), _primary_value(ranked_values[1])
    )

    return PoolingEvaluation(
        candidates=all_candidates,
        decision=ranked[0].candidate_id,
        decision_reason=_decision_reason(ranked),
        decision_confidence=confidence,
        twin_gates=gates,
    )
