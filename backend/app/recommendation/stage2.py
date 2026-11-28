"""R2 — stage2 Twin: 식 고정 표본 보강(diagnose) + 확인용 전체 풀 재탐색."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from sqlalchemy.exc import SQLAlchemyError

from app.built.regression.region_features import (
    is_region_block,
    normalize_region_feature_tier,
)
from app.built.regression.engine import _region_col_for_scatter
from app.built.regression.selection.blocks import BlockId, spec_from_blocks
from app.built.regression.selection.context import SelectionContext
from app.built.regression.selection.pooling import (
    PoolSampleAudit,
    evaluate_pooling_candidates,
    research_full_twin_pool,
)
from app.built.regression.selection.best_subset import CompareCandidate
from app.built.schemas import (
    PoolingCandidateMetrics,
    RecommendationPoolCandidate,
    RecommendationStage2,
    RegressionSelectionRequest,
    ResponseScale,
)
from app.recommendation.models import AnalysisScope
from app.recommendation.twin_structure import decide_twin_prefix, key_coefficients_from_fit
from app.recommendation.twin_validation import (
    build_twin_validation_verdict,
    hard_gate_summary,
    pool_anchor_codes,
    validate_recommend_twin_neighbors,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Stage2Input:
    ctx: SelectionContext
    req: RegressionSelectionRequest
    blocks: list[BlockId]
    primary_raw: CompareCandidate
    analysis_scope: AnalysisScope
    region_col: str | None


def _blocks_with_region_leaf(blocks: list[BlockId] | list[str]) -> list[BlockId]:
    """Twin1: Local 식에 지역 더미가 있든 없든 region_leaf를 붙인다."""
    out: list[BlockId] = []
    seen: set[str] = set()
    for b in (*blocks, "region_leaf"):
        key = str(b)
        if key in seen:
            continue
        seen.add(key)
        out.append(b)  # type: ignore[arg-type]
    return out


def _twin1_region_col(
    ctx: SelectionContext,
    blocks: list[BlockId],
    fallback: str | None,
) -> str | None:
    spec = spec_from_blocks(blocks)
    admin_level = getattr(ctx, "admin_level", None)
    addr4_city = bool(getattr(ctx, "addr4_city", False))
    return _region_col_for_scatter(spec, admin_level, addr4_city) or fallback


def _rank1_pool_rows(candidates: list[PoolingCandidateMetrics]) -> list[PoolingCandidateMetrics]:
    rank1 = [
        c
        for c in candidates
        if c.candidate_id != "local" and int(c.prefix_k or 0) == 1
    ]
    if rank1:
        return rank1
    others = [c for c in candidates if c.candidate_id != "local"]
    if not others:
        return []
    return [min(others, key=lambda c: int(c.prefix_k or 10**9))]


def _gate_anchor_codes(scope: AnalysisScope, req: RegressionSelectionRequest) -> tuple[str, ...]:
    if scope.anchor_unit and scope.anchor_unit.code:
        return (scope.anchor_unit.code,)
    codes = tuple(c for c in (req.region_codes or []) if str(c).strip())
    return codes


def _pool_candidate(
    m: PoolingCandidateMetrics,
    *,
    local_cv: float | None,
) -> RecommendationPoolCandidate:
    delta = None
    if local_cv is not None and m.cv_mape is not None:
        delta = round(local_cv - m.cv_mape, 2)
    variables = spec_from_blocks(m.blocks) if m.blocks else None
    return RecommendationPoolCandidate(
        candidate_id=m.candidate_id,
        label=m.label,
        n=m.n,
        region_codes=list(m.region_codes),
        adj_r_squared=m.adj_r_squared,
        mape=m.mape,
        cv_mape=m.cv_mape,
        cv_mape_delta=delta,
        confirm_cv_mape=m.confirm_cv_mape,
        blocks=list(m.blocks),
        response_scale=m.response_scale,
        variables=variables,
        prefix_k=int(m.prefix_k or 0),
        key_coefficients=dict(m.key_coefficients or {}),
        sample_lock_blocks=list(getattr(m, "sample_lock_blocks", None) or []),
        search_eval_n=m.search_eval_n,
        confirm_eval_n=m.confirm_eval_n,
        paired_local_cv_mape=m.paired_local_cv_mape,
        paired_local_confirm_cv_mape=m.paired_local_confirm_cv_mape,
        paired_local_search_eval_n=m.paired_local_search_eval_n,
        paired_local_confirm_eval_n=m.paired_local_confirm_eval_n,
        scored_on=m.scored_on,
        region_dummy_note=m.region_dummy_note,
    )


def run_stage2_twin(conn, inp: Stage2Input) -> RecommendationStage2:
    # Twin1: Local 식·척도 고정 + 쌍둥이 1위만 + 지역 더미(region_leaf) 강제.
    # region_* 프로파일 공변량을 풀에 다시 넣어 재탐색하지 않는다. Twin2(재탐색)는 별 버튼.
    region_tier = normalize_region_feature_tier(getattr(inp.req, "region_feature_tier", None))
    scale: ResponseScale = inp.primary_raw.fit.response_scale
    primary_blocks = list(inp.primary_raw.blocks)
    twin1_blocks = _blocks_with_region_leaf(primary_blocks)
    twin1_region_col = _twin1_region_col(inp.ctx, twin1_blocks, inp.region_col)
    region_candidates = [b for b in twin1_blocks if is_region_block(str(b))]
    local_cv = inp.primary_raw.fit.cv_mape
    gate_codes = _gate_anchor_codes(inp.analysis_scope, inp.req)
    anchor_codes = pool_anchor_codes(inp.req, inp.ctx.admin_level, inp.ctx.df)
    audit = PoolSampleAudit(anchor_codes, {})

    def skipped(reason: str) -> RecommendationStage2:
        return RecommendationStage2(
            ran=False,
            skipped_reason=reason,
            fixed_blocks=primary_blocks,
            recommended_blocks=primary_blocks,
            fixed_response_scale=scale,
            local_cv_mape=local_cv,
            region_candidate_blocks=region_candidates,
            region_feature_tier=region_tier if region_candidates else None,
            twin_validation=build_twin_validation_verdict(
                ran=False,
                skipped_reason=reason,
                local_cv_mape=local_cv,
                decision="local",
                primary=None,
                pools=[],
            ),
        )

    try:
        validated = validate_recommend_twin_neighbors(
            conn,
            req=inp.req,
            admin_level=inp.ctx.admin_level,
            search_pool=list(inp.blocks),
            anchor_df=inp.ctx.df,
            local_ctx=inp.ctx,
            fixed_blocks=twin1_blocks,
            region_col=twin1_region_col,
        )
    except SQLAlchemyError:
        logger.warning("Stage2 candidate sample lookup failed", exc_info=False)
        audit.lookup_failed()
        return skipped("본 지역 표본 조회 오류로 통합회귀를 중단했습니다.")

    audit.raw_counts = validated.raw_counts or {}
    chosen = [str(code).strip() for code in (inp.req.selected_twin_codes or []) if str(code).strip()]
    if chosen:
        chosen_set = set(chosen)
        twin_codes = tuple(code for code in validated.twin_codes if code in chosen_set)
        pool_mode = "selected"
    else:
        twin_codes = tuple(validated.twin_codes[:1])
        pool_mode = "prefix"
    req_for_pool = inp.req.model_copy(update={"profile_twin_neighbors": validated.neighbors})

    if not twin_codes:
        return skipped(validated.gate_summary or "Profile Twin 후보가 없습니다.")

    def evaluate(codes: tuple[str, ...], sample_audit: PoolSampleAudit):
        return evaluate_pooling_candidates(
            conn,
            local_ctx=inp.ctx,
            req=req_for_pool,
            blocks=primary_blocks,
            local_fit=inp.primary_raw.fit,
            anchor_region_codes=anchor_codes,
            twin_region_codes=codes,
            admin_level=inp.ctx.admin_level,
            region_col=inp.region_col,
            twin_blocks=twin1_blocks,
            twin_region_col=twin1_region_col,
            fixed_response_scale=scale,
            mode="diagnose",
            pool_mode=pool_mode,
            source_rows=validated.source_rows,
            sample_audit=sample_audit,
            gate_anchor_region_codes=gate_codes,
        )

    refit_excluded: dict[str, int] = {}
    twin1_failure = None
    try:
        pooling = evaluate(twin_codes, audit)
        initial_gates = list(pooling.twin_gates)
        if not audit.has_error:
            refit_excluded = audit.below_minimum()
            if refit_excluded:
                remaining = tuple(code for code in audit.fitted_twins if code not in refit_excluded)
                if not remaining:
                    twin1_failure = "최종 표본 기준을 충족한 쌍둥이 지역이 없어 Local을 유지합니다."
                else:
                    retry_audit = PoolSampleAudit(anchor_codes, audit.raw_counts)
                    pooling = evaluate(remaining, retry_audit)
                    audit = retry_audit
                    if audit.below_minimum() or not any(
                        candidate.candidate_id != "local" for candidate in pooling.candidates
                    ):
                        twin1_failure = "재계산 후에도 통합회귀 기준을 충족하지 못해 Local을 유지합니다."
    except SQLAlchemyError:
        logger.warning("Stage2 pool lookup failed")
        audit.lookup_failed()
        return skipped("본 지역 표본 조회 오류로 통합회귀를 중단했습니다.")
    if audit.has_error:
        return skipped("본 지역이 통합회귀 표본에서 누락되어 Local을 유지합니다.")

    gate_note = hard_gate_summary(initial_gates)
    skipped_parts = [p for p in (validated.gate_summary, gate_note, twin1_failure) if p]
    if refit_excluded and twin1_failure is None:
        skipped_parts.append("최종 표본이 5건 미만인 쌍둥이를 제외하고 한 번 다시 계산했습니다.")

    local_metrics = next((c for c in pooling.candidates if c.candidate_id == "local"), None)
    rank1_candidates = [] if twin1_failure else _rank1_pool_rows(list(pooling.candidates))
    prefix_rows = []
    for c in rank1_candidates:
        prefix_rows.append(
            {
                "candidate_id": c.candidate_id,
                "label": c.label,
                "prefix_k": int(c.prefix_k or 0),
                "region_codes": list(c.region_codes),
                "n": c.n,
                "search_cv_mape": c.cv_mape,
                "confirm_cv_mape": c.confirm_cv_mape,
                "key_coefficients": dict(c.key_coefficients or {}),
                "blocks": list(c.blocks),
                # T-2: 같은 내 지역 검증거래로 채점한 Local 값과 건수
                "scored_on": c.scored_on,
                "search_eval_n": c.search_eval_n,
                "confirm_eval_n": c.confirm_eval_n,
                "local_search_cv_mape": c.paired_local_cv_mape,
                "local_confirm_cv_mape": c.paired_local_confirm_cv_mape,
                "local_search_eval_n": c.paired_local_search_eval_n,
                "local_confirm_eval_n": c.paired_local_confirm_eval_n,
            }
        )

    local_search = local_metrics.cv_mape if local_metrics else local_cv
    local_confirm = local_metrics.confirm_cv_mape if local_metrics else None
    paired = next((c for c in rank1_candidates if c.scored_on == "anchor_common"), None)
    if paired is not None:
        # Local 표시값도 Twin과 같은 내 지역 검증거래로 잰 값으로 맞춘다 (T-2).
        local_search = paired.paired_local_cv_mape
        local_confirm = paired.paired_local_confirm_cv_mape
    local_n = int(local_metrics.n) if local_metrics else int(getattr(inp.primary_raw.fit, "n", 0) or 0)
    local_coeffs = dict(local_metrics.key_coefficients) if local_metrics else key_coefficients_from_fit(inp.primary_raw.fit)

    prefix_decision = decide_twin_prefix(
        local_n=local_n,
        local_search_cv=local_search,
        local_confirm_cv=local_confirm,
        local_coeffs=local_coeffs,
        local_blocks=primary_blocks,
        prefixes=prefix_rows,
    )

    twin_pools = [_pool_candidate(c, local_cv=local_search) for c in rank1_candidates]
    inspect_src = rank1_candidates[0] if rank1_candidates else None
    inspect_pool = _pool_candidate(inspect_src, local_cv=local_search) if inspect_src else None

    primary_pool: RecommendationPoolCandidate | None = None
    recommended_blocks = primary_blocks
    recommended_scale = scale
    if prefix_decision.decision != "local":
        for c in rank1_candidates:
            if c.candidate_id == prefix_decision.decision:
                primary_pool = _pool_candidate(c, local_cv=local_search)
                if c.blocks:
                    recommended_blocks = list(c.blocks)
                if c.response_scale:
                    recommended_scale = c.response_scale
                break

    decision_reason = prefix_decision.decision_reason
    if skipped_parts and decision_reason:
        decision_reason = "; ".join(skipped_parts) + " — " + decision_reason
    elif skipped_parts:
        decision_reason = "; ".join(skipped_parts)

    twin_validation = build_twin_validation_verdict(
        ran=True,
        skipped_reason=None,
        local_cv_mape=local_search,
        decision=prefix_decision.decision,
        primary=primary_pool,
        pools=twin_pools,
        prefix=prefix_decision,
    )

    research = None
    research_ran = False
    research_skipped_reason = None
    research_below_criteria = False
    if bool(getattr(inp.req, "run_stage2_research", False)):
        research_ran = True
        research_audit = PoolSampleAudit(anchor_codes, audit.raw_counts)
        try:
            research_metrics = research_full_twin_pool(
                conn,
                local_ctx=inp.ctx,
                req=req_for_pool,
                search_pool=list(inp.blocks),
                anchor_region_codes=anchor_codes,
                twin_region_codes=twin_codes,
                admin_level=inp.ctx.admin_level,
                region_col=inp.region_col,
                local_fit=inp.primary_raw.fit,
                # T-3: 제품 Twin2는 일반 사용자에게 보이므로 Twin1과 같이 지역 더미를 붙인다.
                force_region_leaf=True,
                forced_region_col=twin1_region_col,
                gate_anchor_region_codes=gate_codes,
                source_rows=validated.source_rows,
                sample_audit=research_audit,
            )
        except SQLAlchemyError:
            logger.warning("Stage2 Twin2 sample lookup failed")
            research_audit.lookup_failed()
            research_metrics = None
        if research_audit.has_error:
            research_skipped_reason = "본 지역 표본을 확인할 수 없어 Twin2를 중단했습니다."
        elif research_metrics is None:
            research_skipped_reason = "선택한 지역 표본에서 식을 다시 고를 수 없습니다."
        else:
            research = _pool_candidate(research_metrics, local_cv=local_search)
            if research_audit.below_minimum():
                research_below_criteria = True

    if research_below_criteria:
        warning = "Twin2 기준 미달 모형 · 최종 표본이 5건 미만인 쌍둥이 지역이 있습니다."
        decision_reason = f"{decision_reason} — {warning}" if decision_reason else warning

    return RecommendationStage2(
        ran=True,
        skipped_reason=twin1_failure,
        pools=twin_pools,
        primary=primary_pool,
        inspect_pool=inspect_pool,
        research=research,
        research_ran=research_ran,
        research_skipped_reason=research_skipped_reason,
        local_cv_mape=local_search,
        twin_gates=initial_gates,
        decision=prefix_decision.decision,
        decision_reason=decision_reason,
        twin_validation=twin_validation,
        fixed_blocks=recommended_blocks,
        recommended_blocks=recommended_blocks,
        fixed_response_scale=recommended_scale,
        region_candidate_blocks=region_candidates,
        region_feature_tier=region_tier if region_candidates else None,
        local_search_cv_mape=local_search,
        local_confirm_cv_mape=local_confirm,
        region_effect=prefix_decision.region_effect,
        twin_experiments=prefix_decision.steps,
    )
