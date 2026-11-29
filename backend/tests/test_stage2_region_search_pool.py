"""Stage2 Twin1: Local 식 고정 + 쌍둥이 1위 + region_leaf 강제."""

from __future__ import annotations

import pandas as pd
import pytest

from app.built.regression.region_features import region_blocks_for_asset
from app.built.schemas import PoolingCandidateMetrics, RegressionSelectionRequest
from app.recommendation.stage2 import Stage2Input, run_stage2_twin


def _stage2_input(**req_kw) -> Stage2Input:
    class Fit:
        response_scale = "log"
        cv_mape = 40.0
        blocks = ["gross_area"]
        n = 10

    class Primary:
        fit = Fit()
        blocks = ["gross_area"]

    class Scope:
        anchor_unit = type("U", (), {"code": "11110250"})()

    class Ctx:
        admin_level = "eupmyeondong"
        df = None

    req = RegressionSelectionRequest(
        asset_type="commercial",
        include_region_features=True,
        region_feature_tier="price",
        profile_twin_neighbors=[{"region_code": "11110251"}],
        **req_kw,
    )
    return Stage2Input(
        ctx=Ctx(),  # type: ignore[arg-type]
        req=req,
        blocks=["gross_area", "land_area"],
        primary_raw=Primary(),  # type: ignore[arg-type]
        analysis_scope=Scope(),  # type: ignore[arg-type]
        region_col=None,
    )


def _metrics(candidate_id: str, prefix_k: int, *, n: int, cv: float = 40.0) -> PoolingCandidateMetrics:
    return PoolingCandidateMetrics(
        candidate_id=candidate_id,
        label=candidate_id,
        n=n,
        region_codes=["11110250"] + [f"t{i}" for i in range(prefix_k)],
        cv_mape=cv,
        confirm_cv_mape=None,
        blocks=["gross_area"],
        response_scale="log",
        prefix_k=prefix_k,
        key_coefficients={"gross_area": 12.0},
    )


def _patch_validate(monkeypatch, captured: dict | None = None):
    def fake_validate(conn, *, req, admin_level, search_pool, anchor_df, **kwargs):
        from app.recommendation.twin_validation import TwinSampleCheck

        if captured is not None:
            captured["search_pool"] = list(search_pool)

        class V:
            twin_codes = ("11110251", "11110252")
            neighbors = [
                {"region_code": "11110251", "similarity_score": 0.9},
                {"region_code": "11110252", "similarity_score": 0.8},
            ]
            gate_summary = None
            source_rows = None
            raw_counts = None
            sample_checks = (
                TwinSampleCheck(1, "11110251", 8, 6),
                TwinSampleCheck(2, "11110252", 8, 6),
            )

        return V()

    monkeypatch.setattr(
        "app.recommendation.stage2.validate_recommend_twin_neighbors",
        fake_validate,
    )


def test_search_code_and_existing_gate_code_can_differ():
    from app.recommendation.stage2 import _gate_anchor_codes

    inp = _stage2_input(
        region_codes=["11110251", "11110250"], twin_search_region_code="11110251"
    )
    assert inp.req.twin_search_region_code == inp.req.region_codes[0]
    assert _gate_anchor_codes(inp.analysis_scope, inp.req) == ("11110250",)


def test_region_blocks_for_commercial_nonempty():
    blocks = region_blocks_for_asset("commercial")
    assert "region_land_p50" in blocks
    assert any(b.startswith("region_") for b in blocks)


def test_stage2_twin1_uses_rank1_and_adds_region_leaf(monkeypatch):
    captured: dict = {}
    _patch_validate(monkeypatch, captured)

    def fake_evaluate(_conn, **kwargs):
        captured["eval_blocks"] = list(kwargs["blocks"])
        captured["twin_blocks"] = list(kwargs.get("twin_blocks") or [])
        captured["twin_region_codes"] = tuple(kwargs["twin_region_codes"])
        captured["twin_region_col"] = kwargs.get("twin_region_col")
        captured["mode"] = kwargs.get("mode")
        captured["scale"] = kwargs.get("fixed_response_scale")

        class P:
            decision = "local"
            decision_reason = "test"
            candidates = []
            twin_gates = []

        return P()

    monkeypatch.setattr(
        "app.recommendation.stage2.evaluate_pooling_candidates",
        fake_evaluate,
    )
    run_stage2_twin(None, _stage2_input())
    assert captured["eval_blocks"] == ["gross_area"]
    assert captured["twin_blocks"] == ["gross_area", "region_leaf"]
    assert captured["twin_region_codes"] == ("11110251",)
    assert captured["twin_region_col"] == "addr3"
    assert captured["mode"] == "diagnose"
    assert captured["scale"] == "log"
    assert "region_land_p50" not in captured["eval_blocks"]
    assert "region_land_p50" not in captured["twin_blocks"]
    assert "region_land_p50" not in captured["search_pool"]


def test_stage2_twin1_does_not_duplicate_existing_region_leaf(monkeypatch):
    captured: dict = {}
    _patch_validate(monkeypatch, captured)

    def fake_evaluate(_conn, **kwargs):
        captured["twin_blocks"] = list(kwargs.get("twin_blocks") or [])

        class P:
            decision = "local"
            decision_reason = "test"
            candidates = []
            twin_gates = []

        return P()

    monkeypatch.setattr(
        "app.recommendation.stage2.evaluate_pooling_candidates",
        fake_evaluate,
    )
    inp = _stage2_input()
    inp.primary_raw.blocks = ["gross_area", "region_leaf"]  # type: ignore[attr-defined]
    inp.primary_raw.fit.blocks = ["gross_area", "region_leaf"]  # type: ignore[attr-defined]
    run_stage2_twin(None, inp)
    assert captured["twin_blocks"] == ["gross_area", "region_leaf"]


def test_inspect_pool_is_rank1_even_when_local_wins(monkeypatch):
    _patch_validate(monkeypatch)

    def fake_evaluate(_conn, **kwargs):
        class P:
            decision = "local"
            decision_reason = "test"
            candidates = [
                _metrics("local", 0, n=10, cv=40.0),
                _metrics("twin_prefix_k1", 1, n=20, cv=38.0),
                _metrics("twin_prefix_k2", 2, n=40, cv=37.0),
            ]
            twin_gates = []

        return P()

    monkeypatch.setattr(
        "app.recommendation.stage2.evaluate_pooling_candidates",
        fake_evaluate,
    )
    monkeypatch.setattr(
        "app.recommendation.stage2.research_full_twin_pool",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("research must not run")),
    )
    out = run_stage2_twin(None, _stage2_input())
    assert out.inspect_pool is not None
    assert out.inspect_pool.prefix_k == 1
    assert out.inspect_pool.n == 20
    assert [p.prefix_k for p in out.pools] == [1]
    assert out.decision == "local"
    assert out.primary is None
    assert out.research_ran is False
    assert out.research is None


def test_stage2_research_uses_stage1_block_pool(monkeypatch):
    captured: dict = {}
    _patch_validate(monkeypatch)

    def fake_evaluate(_conn, **kwargs):
        class P:
            decision = "local"
            decision_reason = "test"
            candidates = [
                _metrics("local", 0, n=10),
                _metrics("twin_prefix_k1", 1, n=20, cv=38.0),
            ]
            twin_gates = []

        return P()

    def fake_research(_conn, **kwargs):
        captured["search_pool"] = list(kwargs["search_pool"])
        return _metrics("twin_research", 1, n=20, cv=33.0)

    monkeypatch.setattr(
        "app.recommendation.stage2.evaluate_pooling_candidates",
        fake_evaluate,
    )
    monkeypatch.setattr(
        "app.recommendation.stage2.research_full_twin_pool",
        fake_research,
    )
    out = run_stage2_twin(None, _stage2_input(run_stage2_research=True))
    assert captured["search_pool"] == ["gross_area", "land_area"]
    assert out.research_ran is True
    assert out.research is not None
    assert out.research.candidate_id == "twin_research"
    assert out.research.n == 20
    assert out.inspect_pool is not None
    assert out.inspect_pool.prefix_k == 1


def test_research_uses_all_passed_selected_twins(monkeypatch):
    captured: dict = {}
    selected_twins = ("t1", "t2", "t_rejected", "t3")

    def fake_filter(_conn, **_kwargs):
        assert _kwargs["twin_region_codes"] == selected_twins
        return [], ["t1", "t2", "t3"]

    def fake_variant(_conn, **kwargs):
        captured["twin_codes"] = kwargs["twin_codes"]
        captured["prefix_k"] = kwargs["prefix_k"]
        captured["label"] = kwargs["label"]
        return _metrics("twin_research", kwargs["prefix_k"], n=40, cv=33.0)

    monkeypatch.setattr(
        "app.built.regression.selection.pooling.filter_twins_by_hard_gates",
        fake_filter,
    )
    monkeypatch.setattr(
        "app.built.regression.selection.pooling._research_pool_variant",
        fake_variant,
    )
    from app.built.regression.selection.pooling import research_full_twin_pool

    out = research_full_twin_pool(
        None,
        local_ctx=type("C", (), {"admin_level": "eupmyeondong"})(),
        req=RegressionSelectionRequest(asset_type="commercial"),
        search_pool=["gross_area"],
        anchor_region_codes=("anchor",),
        twin_region_codes=selected_twins,
        admin_level="eupmyeondong",
        region_col=None,
    )
    assert captured["twin_codes"] == ("t1", "t2", "t3")
    assert "t_rejected" not in captured["twin_codes"]
    assert captured["prefix_k"] == 3
    assert "선택 지역" in captured["label"]
    assert out is not None
    assert out.prefix_k == 3


@pytest.mark.parametrize("selected,expected", [
    (["11110251"], ("11110251",)),
    (["11110252"], ("11110252",)),
    ([], ("11110251",)),
])
def test_stage2_sends_all_base_codes_and_only_selected_twins(monkeypatch, selected, expected):
    anchors = [f"111103{i:02d}" for i in range(7)]
    inp = _stage2_input(region_codes=anchors, selected_twin_codes=selected)
    _patch_validate(monkeypatch)

    def evaluate(_conn, **kwargs):
        assert kwargs["anchor_region_codes"] == tuple(anchors)
        assert kwargs["gate_anchor_region_codes"] == ("11110250",)
        assert kwargs["twin_region_codes"] == expected
        from app.built.schemas import PoolingEvaluation
        return PoolingEvaluation(candidates=[], decision="local", decision_reason="test")

    monkeypatch.setattr("app.recommendation.stage2.evaluate_pooling_candidates", evaluate)
    run_stage2_twin(None, inp)


def test_anchor_audit_distinguishes_thin_empty_and_partial_omissions():
    from app.built.regression.selection.context import SelectionContext
    from app.built.regression.selection.pooling import PoolSampleAudit

    ok, thin, filtered, omitted, missing = (f"1111025{i}" for i in range(5))
    local = pd.DataFrame({"eupmyeondong_code": [ok, thin, omitted, missing]})
    ctx = SelectionContext(local, "Local", "eupmyeondong", False, "two_way", False)
    pool = pd.DataFrame({"eupmyeondong_code": [ok] * 5 + [thin] * 3})
    codes = (ok, thin, filtered, omitted, missing)
    audit = PoolSampleAudit(codes, dict.fromkeys(codes, 7))
    audit.check_anchors(ctx, pool, (ok, thin, filtered, missing))
    assert [(a.status, a.reason, a.effective_count) for a in audit.anchors] == [
        ("ok", None, 5), ("thin", None, 3), ("empty_by_filter", None, 0),
        ("error", "missing_from_query", 0), ("error", "local_rows_missing", 0),
    ]
    assert audit.has_error


def test_stage2_lookup_error_keeps_local(monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    def fail(*args, **kwargs):
        raise SQLAlchemyError("test lookup failure")

    monkeypatch.setattr("app.recommendation.stage2.validate_recommend_twin_neighbors", fail)
    result = run_stage2_twin(None, _stage2_input(region_codes=["11110250", "11110253"]))
    assert not result.ran
    assert result.primary is None
    assert "표본 조회 오류" in result.skipped_reason
    assert [(row.region_code, row.status, row.reason_code) for row in result.anchor_status] == [
        ("11110250", "error", "anchor_region_error"), ("11110253", "error", "anchor_region_error"),
    ]


def test_stage2_omitted_anchor_prevents_pool_result(monkeypatch):
    from app.built.regression.selection.pooling import AnchorSampleCheck
    from app.built.schemas import PoolingEvaluation

    _patch_validate(monkeypatch)

    def evaluate(_conn, **kwargs):
        audit = kwargs["sample_audit"]
        audit.anchors = [AnchorSampleCheck("11110253", "error", 6, 0, "missing_from_query")]
        return PoolingEvaluation(candidates=[], decision="local", decision_reason="test")

    monkeypatch.setattr("app.recommendation.stage2.evaluate_pooling_candidates", evaluate)
    result = run_stage2_twin(None, _stage2_input(region_codes=["11110250", "11110253"]))
    assert not result.ran
    assert result.inspect_pool is None
    assert "본 지역이 통합회귀 표본에서 누락" in result.skipped_reason


@pytest.mark.parametrize("after_retry", ["passes", "still_thin", "cannot_fit", "none_left"])
def test_twin1_retries_once_and_only_with_remaining_twins(monkeypatch, after_retry):
    from app.built.schemas import PoolingEvaluation

    first, second = "11110251", "11110252"
    _patch_validate(monkeypatch)
    calls = []

    def evaluate(_conn, **kwargs):
        codes = kwargs["twin_region_codes"]
        calls.append(codes)
        audit = kwargs["sample_audit"]
        candidates = [_metrics("local", 0, n=12)]
        audit.fitted_twins = codes
        if len(calls) == 1:
            audit.fitted_counts = {first: 4, second: 4 if after_retry == "none_left" else 6}
        elif after_retry == "cannot_fit":
            return PoolingEvaluation(candidates=candidates, decision="local", decision_reason="fit failed")
        else:
            audit.fitted_counts = {second: 4 if after_retry == "still_thin" else 6}
        candidates.append(_metrics("twin_selected", len(codes), n=18, cv=30.0))
        return PoolingEvaluation(candidates=candidates, decision="local", decision_reason="test")

    monkeypatch.setattr("app.recommendation.stage2.evaluate_pooling_candidates", evaluate)
    result = run_stage2_twin(None, _stage2_input(selected_twin_codes=[first, second]))
    assert calls == ([(first, second)] if after_retry == "none_left" else [(first, second), (second,)])
    if after_retry == "passes":
        assert result.inspect_pool is not None
        assert "한 번 다시 계산" in result.decision_reason
    else:
        assert result.decision == "local"
        assert result.inspect_pool is None and result.primary is None and not result.pools
        assert "Local을 유지" in result.skipped_reason


def test_combined_iqr_uses_same_rows_for_validation_and_one_twin1_retry(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.built.regression.engine import predict_regression, run_regression
    from app.built.schemas import RegressionPredictRequest, RegressionRunRequest

    from app.built.regression.selection import pooling
    from app.built.regression.selection.context import SelectionContext
    from app.built.regression.selection.fit import fit_block_subset

    anchor, first, second = "11110250", "11110251", "11110252"
    rows_by_code = {
        anchor: list(range(100, 112)),
        first: list(range(200, 205)),
        second: list(range(100, 126)),
    }
    rows = {
        code: [dict(
            transaction_id=100 * index + i, eupmyeondong_code=code, addr3=code,
            gross_area=float(30 + i), price=float(price),
        ) for i, price in enumerate(prices)]
        for index, (code, prices) in enumerate(rows_by_code.items())
    }

    class Conn:
        source_queries = 0
        last_source_codes = None

        def execute(self, sql, params):
            codes = params["codes"]
            if "median_psqm" in str(sql):
                result = [dict(code=code, median_psqm=10) for code in codes]
            elif "COUNT(*)" in str(sql):
                result = [dict(code=code, n=len(rows[code])) for code in codes]
            else:
                self.source_queries += 1
                self.last_source_codes = tuple(codes)
                result = [row for code in codes for row in rows[code]]
                if self.source_queries % 2 == 0:
                    result.reverse()
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: result))

    local = pd.DataFrame(rows[anchor])
    ctx = SelectionContext(local, "Local", "eupmyeondong", False, "two_way", False, selection_n=len(local))
    fit = fit_block_subset(
        local, ["gross_area"], unified=False, response_scale="linear", region_col=None,
        admin_level="eupmyeondong",
    )
    inp = _stage2_input(region_codes=[anchor], selected_twin_codes=[first, second], exclude_outliers_iqr=True)
    req = inp.req.model_copy(update={
        "profile_version": "v2.1-national",
        "include_region_features": False,
        "profile_twin_neighbors": [{"region_code": code} for code in (first, second)],
    })
    calls = []
    original_fit_variant = pooling._fit_pool_variant

    def counted_fit_variant(conn, **kwargs):
        calls.append(kwargs["twin_codes"])
        return original_fit_variant(conn, **kwargs)

    monkeypatch.setattr(pooling, "_fit_pool_variant", counted_fit_variant)
    conn = Conn()
    result = run_stage2_twin(conn, Stage2Input(
        ctx, req, ["gross_area"], SimpleNamespace(fit=fit, blocks=["gross_area"]),
        inp.analysis_scope, None,
    ))
    assert calls == [(first, second), (second,)]
    assert conn.source_queries == 1
    assert result.inspect_pool.region_codes == [anchor, second]
    assert result.inspect_pool.n == len(rows[anchor]) + len(rows[second])
    assert result.pool_region_codes == [anchor]
    assert result.model_eligibility["twin1"].status == "eligible"
    assert sum(row.effective_count for row in result.anchor_status) == len(rows[anchor])
    first_check, second_check = result.twin_validation_details
    assert first_check.effective_count == 5 and first_check.final_effective_count == 0
    assert first_check.refit_excluded and first_check.reason_code == "final_sample_below_min"
    assert second_check.final_effective_count == len(rows[second])


    candidate = result.inspect_pool
    assert candidate.pool_refit is not None
    # The candidate with a post-IQR shortfall must stay out of both condition-panel requests.
    # An address fallback outside the exact pool must not participate either.
    body = RegressionRunRequest.model_validate({
        **req.model_dump(),
        "region_codes": candidate.region_codes,
        "region_addrs": ["Test|Legacy|Excluded"],
        "variables": candidate.variables,
        "response_scale": candidate.response_scale,
        "sample_lock_blocks": candidate.sample_lock_blocks,
        "pool_refit": candidate.pool_refit,
    })
    preview = run_regression(conn, body).primary
    assert conn.last_source_codes == (anchor, second)
    assert preview.n == candidate.n
    assert preview.analysis.model_signature == candidate.pool_refit.model_signature
    prediction = RegressionPredictRequest(
        **body.model_dump(), admin_level=preview.admin_level,
        gross_area=35.0, region_leaf=preview.predict_options.region_reference,
        expected_model_signature=preview.analysis.model_signature,
    )
    assert predict_regression(conn, prediction).n == candidate.n
    assert conn.last_source_codes == (anchor, second)

    # A price change with the same observation count must fail both replay requests.
    rows[anchor][0]["price"] = 100.5
    for call, request in ((run_regression, body), (predict_regression, prediction)):
        with pytest.raises(HTTPException) as rejected:
            call(conn, request)
        assert rejected.value.status_code == 409

def test_twin2_warns_about_final_thin_twin_without_retry(monkeypatch):
    from app.built.schemas import PoolingEvaluation

    first = "11110251"
    _patch_validate(monkeypatch)
    monkeypatch.setattr("app.recommendation.stage2.evaluate_pooling_candidates", lambda *_a, **_kw:
        PoolingEvaluation(candidates=[_metrics("local", 0, n=12)], decision="local", decision_reason="test")
    )
    calls = []

    def research(_conn, **kwargs):
        calls.append(kwargs["twin_region_codes"])
        audit = kwargs["sample_audit"]
        audit.fitted_twins = (first,)
        audit.fitted_counts = {first: 4}
        return _metrics("research", 1, n=16)

    monkeypatch.setattr("app.recommendation.stage2.research_full_twin_pool", research)
    result = run_stage2_twin(None, _stage2_input(selected_twin_codes=[first], run_stage2_research=True))
    assert calls == [(first,)]
    assert result.research is not None
    assert "Twin2 기준 미달 모형" in result.decision_reason
    assert result.model_eligibility["twin2"].status == "below_criteria"
    detail = next(row for row in result.twin_validation_details if row.count_basis == "twin2_final")
    assert detail.final_effective_count == 4
    assert detail.reason_code == "final_sample_below_min"
    assert detail.refit_excluded is None


def test_stage2_response_keeps_existing_fields_and_reports_gate_search_mismatch(monkeypatch):
    from app.built.schemas import PoolingEvaluation, RecommendationStage2

    _patch_validate(monkeypatch)
    monkeypatch.setattr("app.recommendation.stage2.evaluate_pooling_candidates", lambda *_a, **_kw:
        PoolingEvaluation(candidates=[], decision="local", decision_reason="test")
    )
    result = run_stage2_twin(None, _stage2_input(
        region_codes=["11110253", "11110250"], twin_search_region_code="11110253",
    ))
    schema_fields = RecommendationStage2.model_fields
    for field in ("twin_search_region_code", "twin_gate_region_codes", "pool_region_codes",
                  "twin_validation_details", "anchor_status", "model_eligibility"):
        assert not schema_fields[field].is_required()
    data = result.model_dump(mode="json")
    assert data["twin_search_region_code"] == "11110253"
    assert data["twin_gate_region_codes"] == ["11110250"]
    assert data["pool_region_codes"] == ["11110253", "11110250"]
    assert (data["ran"], data["skipped_reason"], data["decision"], data["pools"]) == (True, None, "local", [])
