"""R2 — stage2 Twin: 식 고정 표본 보강(diagnose) + 확인용 전체 풀 재탐색."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import SQLAlchemyError

from app.built.regression.candidates.base import MIN_REGION_N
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
    PoolRefit,
    RecommendationPoolCandidate,
    RecommendationStage2,
    RegressionSelectionRequest,
    ResponseScale,
    TwinGateResult,
    TwinModelEligibility,
    TwinSampleDetail,
)
from app.recommendation.models import AnalysisScope
from app.recommendation.twin_structure import decide_twin_prefix, key_coefficients_from_fit
from app.recommendation.twin_validation import (
    TwinSampleCheck,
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
    refit: PoolRefit | None = None,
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
        pool_refit=refit,
    )


_SAMPLE_REASONS = {
    "min_effective_n": "분석 가능 거래 건수가 기준에 미달합니다.",
    "duplicate_of_anchor": "통합회귀 본 지역에 이미 포함된 지역입니다.",
    "duplicate_neighbor": "같은 쌍둥이 지역의 중복 항목입니다.",
    "adjacency_gate": "기존 인접 시도 기준에서 제외되었습니다.",
    "not_found_in_ledger": "같은 자산 유형과 기간에 해당하는 원시 거래가 없습니다.",
    "level_mismatch": "본 지역과 행정단위가 다릅니다.",
    "profile_snapshot_mismatch": "쌍둥이 검색에 사용한 지역프로필 기준을 확인할 수 없습니다.",
    "final_sample_below_min": "최종 적합 표본의 분석 가능 거래 건수가 기준에 미달합니다.",
    "lookup_failed": "표본 조회 중 오류가 발생했습니다.",
    "missing_from_query": "본 지역 코드가 풀 조회 범위에서 빠졌습니다.",
    "local_rows_missing": "Local에서 사용한 지역의 거래가 통합회귀 표본에서 모두 빠졌습니다.",
}


def _anchor_details(
    audit: PoolSampleAudit, basis: Literal["twin1_final", "twin2_final"]
) -> list[TwinSampleDetail]:
    return [
        TwinSampleDetail(
            region_code=item.code, role="anchor", status=item.status, raw_count=item.raw_count,
            effective_count=item.effective_count, min_required=MIN_REGION_N, count_basis=basis,
            reason_code="anchor_region_error" if item.status == "error" else None,
            reason_text=_SAMPLE_REASONS.get(item.reason or "") or {
                "thin": "본 지역의 표본이 적습니다. 해당 거래를 포함해 계산합니다.",
                "empty_by_filter": "사용자 필터나 결측 처리 후 남은 거래가 없습니다.",
            }.get(item.status),
            local_count=item.local_count,
        )
        for item in audit.anchors
    ]


def _twin_details(
    checks: tuple[TwinSampleCheck, ...],
    gates: list[TwinGateResult],
    audit: PoolSampleAudit,
    refit_excluded: dict[str, int],
    research_audit: PoolSampleAudit | None,
) -> list[TwinSampleDetail]:
    denied = {gate.region_code for gate in gates if not gate.accepted}
    details = []
    for item in checks:
        reason = item.reason
        final = None
        excluded = reason is None and item.code in refit_excluded
        if reason is None:
            final = refit_excluded.get(item.code, audit.fitted_counts.get(item.code))
            if final is None and item.code in audit.fitted_twins:
                final = 0
            if item.code in denied:
                reason = "adjacency_gate"
            elif final is not None and final < MIN_REGION_N:
                reason = "final_sample_below_min"
        text = _SAMPLE_REASONS.get(reason or "")
        if excluded:
            text = "최종 표본 기준에 미달해 Twin1에서 제외했습니다."
        details.append(TwinSampleDetail(
            region_code=item.code, rank=item.rank, role="twin",
            status="ineligible" if reason else "eligible",
            raw_count=item.raw_count, effective_count=item.effective_count,
            min_required=MIN_REGION_N, count_basis="twin1_candidate", reason_code=reason,
            reason_text=text, final_effective_count=final, refit_excluded=excluded,
        ))
        if research_audit and item.reason is None and item.code in research_audit.fitted_twins:
            final = research_audit.fitted_counts.get(item.code, 0)
            below = final < MIN_REGION_N
            details.append(TwinSampleDetail(
                region_code=item.code, rank=item.rank, role="twin",
                status="below_criteria" if below else "eligible",
                raw_count=item.raw_count, effective_count=final, min_required=MIN_REGION_N,
                count_basis="twin2_final", final_effective_count=final,
                reason_code="final_sample_below_min" if below else None,
                reason_text=_SAMPLE_REASONS["final_sample_below_min"] if below else None,
            ))
    return details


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
    checks: tuple[TwinSampleCheck, ...] = ()
    initial_gates: list[TwinGateResult] = []
    refit_excluded: dict[str, int] = {}
    scope_fields = {
        "twin_search_region_code": inp.req.twin_search_region_code,
        "twin_gate_region_codes": list(gate_codes),
        "pool_region_codes": list(anchor_codes),
    }

    def skipped(reason: str) -> RecommendationStage2:
        return RecommendationStage2(
            ran=False,
            skipped_reason=reason,
            **scope_fields,
            twin_validation_details=_twin_details(checks, initial_gates, audit, refit_excluded, None),
            anchor_status=_anchor_details(audit, "twin1_final"),
            model_eligibility={"twin1": TwinModelEligibility(status="ineligible", reason=reason)},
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
    checks = validated.sample_checks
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

    twin_pools = [_pool_candidate(c, local_cv=local_search, refit=audit.refit) for c in rank1_candidates]
    inspect_src = rank1_candidates[0] if rank1_candidates else None
    inspect_pool = _pool_candidate(inspect_src, local_cv=local_search, refit=audit.refit) if inspect_src else None

    primary_pool: RecommendationPoolCandidate | None = None
    recommended_blocks = primary_blocks
    recommended_scale = scale
    if prefix_decision.decision != "local":
        for c in rank1_candidates:
            if c.candidate_id == prefix_decision.decision:
                primary_pool = _pool_candidate(c, local_cv=local_search, refit=audit.refit)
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
    research_audit = None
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
            research = _pool_candidate(research_metrics, local_cv=local_search, refit=research_audit.refit)
            if research_audit.below_minimum():
                research_below_criteria = True

    eligibility: dict[Literal["twin1", "twin2"], TwinModelEligibility] = {
        "twin1": TwinModelEligibility(
            status="eligible" if inspect_pool is not None else "ineligible",
            reason=None if inspect_pool is not None else (twin1_failure or pooling.decision_reason),
        )
    }
    if research_ran:
        eligibility["twin2"] = TwinModelEligibility(
            status="below_criteria" if research_below_criteria else ("eligible" if research else "ineligible"),
            reason=(
                "최종 적합 표본이 기준에 미달한 쌍둥이 지역이 있습니다."
                if research_below_criteria else research_skipped_reason
            ),
        )
    if research_below_criteria:
        warning = "Twin2 기준 미달 모형 · 최종 표본이 5건 미만인 쌍둥이 지역이 있습니다."
        decision_reason = f"{decision_reason} — {warning}" if decision_reason else warning

    return RecommendationStage2(
        ran=True,
        skipped_reason=twin1_failure,
        **scope_fields,
        twin_validation_details=_twin_details(checks, initial_gates, audit, refit_excluded, research_audit),
        anchor_status=[
            *_anchor_details(audit, "twin1_final"),
            *(_anchor_details(research_audit, "twin2_final") if research_audit is not None else []),
        ],
        model_eligibility=eligibility,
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
