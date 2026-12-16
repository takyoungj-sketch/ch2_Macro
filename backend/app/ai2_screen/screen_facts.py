"""Field projections for AI2's built screen result sections."""

from typing import Any

from .model_input import sanitize_context


def _fields(names: str) -> dict:
    return dict.fromkeys(names.split())


def _project(value: Any, shape: Any) -> Any:
    if shape is None:
        return value if isinstance(value, (str, int, float, bool)) else None
    if isinstance(shape, list):
        return [item for v in value if (item := _project(v, shape[0])) is not None] if isinstance(value, list) else None
    if not isinstance(value, dict):
        return None
    return {key: item for key, rule in shape.items() if (item := _project(value.get(key), rule)) is not None}


_COEFFICIENTS = [_fields("name label coef estimate p p_value")]
_PRIMARY_FIELDS = _fields(
    "n r_squared adj_r_squared mape cv_mape f_p_value confirm_cv_mape n_excluded_missing "
    "scope_label warning missing_treatment_label"
)
_PRIMARY_FIELDS.update(
    coefficients=_COEFFICIENTS,
    predict_options={
        **_fields("zone_reference building_use_reference structure_reference asset_type_reference region_reference"),
        "continuous": [_fields("label name min max")],
    },
    analysis={
        "conditions": _fields("exclude_outliers_iqr outlier_iqr_multiplier"),
        "metrics": [{"role": None, "validation": {
            **_fields("status requested_folds completed_folds"), "failures": [_fields("reason")],
        }}],
        "sample_steps": [_fields("label n")],
    },
    sample={"funnel": [{**_fields("label n"), "reasons": [_fields("label n")]}]},
    dropped_design_columns=[_fields("name reason detail")],
)
_RESIDUAL = {
    **_fields("n residual_definition bias_pct mean_bias_pct bias_note het_p_value het_note "
              "refit_note warning nonpositive_pred_n nonpositive_pred_note"),
    "scale_bins": [_fields("label n fitted_median abs_pct_median spread_pct nonpositive_pred_n")],
    "groups": [{
        **_fields("key label omitted_n trimmed"),
        "groups": [_fields("label n bias_pct excess_bias_pct mape_pct p_value significant")],
    }],
    "influential": [_fields("rank row_no contract_year price predicted error_pct gross_area land_area cooks_d leverage")],
    "refit_shifts": [_fields("name before after shift_se shift_pct")],
}
_CATEGORY_KEYS = ("도로조건", "용도지역", "건축물용도", "구조", "유형", "지역")
_CATEGORY_LABELS = {key: [None] for key in _CATEGORY_KEYS}
_REFERENCE_CATEGORIES = dict.fromkeys(_CATEGORY_KEYS)
_UPPER = {
    **_fields("admin_level scope_label n r_squared adj_r_squared mape cv_mape warning identification_warning"),
    "coefficients": _COEFFICIENTS,
    "entered_variables": [None],
    "reference_categories": _REFERENCE_CATEGORIES,
    "category_labels": _CATEGORY_LABELS,
}
_PREDICTION = {
    **_fields("scope_label admin_level n response_scale interval_percent hidden nonpositive_estimate negative_lower_bound "
              "y_hat ci_lower ci_upper pi_lower pi_upper extrapolation_level model_label"),
    "regions": [None],
    "inputs": [_fields("name label value")],
    "warnings": [None],
    "unit_estimates": {
        "areas": [_fields("basis status area_m2")],
        "values": [_fields("basis per stat value unit area_m2")],
    },
}
_COMPACT = {
    "primary": _PRIMARY_FIELDS,
    "correlations": [_fields("label variable pearson_r y_axis_label y_axis_target method")],
    "partial_regressions": [_fields("label variable beta p_value partial_r_squared")],
    "comparisons": [_fields("scope_label")],
    "regression_category_labels": _CATEGORY_LABELS,
}


_PERIOD = _fields("as_of_month window_years contract_year_from contract_year_to")
_CANDIDATE = {
    **_fields("rank scale fit_n r_squared adj_r_squared train_mape search_cv_mape confirm_cv_mape aic cv_gap_pp judgment"),
    "variables": [None],
}
_CANDIDATE_DETAIL = {
    **_fields("mode rank scale reference_status"),
    "variables": [None],
    "coefficients": _COEFFICIENTS,
    "refit_reference_categories": _REFERENCE_CATEGORIES,
}
_BASIC_VALIDATION = _fields("fit_n basis comparison_relation")
_LOCAL = {
    "basic_regression_validation": _BASIC_VALIDATION,
    "sample": {**_fields("region query_n selection_n fit_n"), "period": _PERIOD},
    "predictive": [_CANDIDATE],
    "explanatory": [_CANDIDATE],
    "predictive_best": _CANDIDATE_DETAIL,
    "explanatory_best": _CANDIDATE_DETAIL,
    "selected": _CANDIDATE_DETAIL,
    **_fields("representative_confirmed ranking_basis"),
    "notes": [None],
}
_TWIN_POOL = {
    **_fields("n region_count scale adj_r_squared train_mape search_cv_mape confirm_cv_mape search_eval_n confirm_eval_n"),
    "regions": [None], "period": _PERIOD, "variables": [None],
}
_TWINS = {
    **_fields("selection_changed twin1_ran twin2_ran"),
    "profile_period": _PERIOD,
    "candidates": [_fields("region rank similarity")],
    "checked_regions": [None], "executed_regions": [None],
    "twin1": _TWIN_POOL, "twin2": _TWIN_POOL,
    "regional_checks": [_fields("region rank role status basis raw_count effective_count min_required final_effective_count local_count")],
    "validation": _fields("verdict label basis epsilon_pp cv_mape_delta"),
    "comparison": [_fields("title n adj search confirm evalN status scale model_label")],
    "comparison_scope": {
        **_fields("local_region common_anchor_evaluation local_cv_basis common_confirm_eval_n"), "period": _PERIOD,
    },
    "basic_regression_validation": _BASIC_VALIDATION,
}


def project_screen_facts(facts: dict) -> dict:
    facts = dict(facts)
    for key, shape in _COMPACT.items():
        if key in facts:
            facts[key] = _project(facts[key], shape)
    if isinstance(residual := _project(facts.pop("screen_residuals", None), _RESIDUAL), dict) and residual.get("n"):
        residual["groups"] = [
            group for group in residual.get("groups", [])
            if group.get("key") in {"region", "year", "contract_year", "zone", "zone_type", "use", "building_use",
                                    "structure", "structure_group", "asset_type", "road", "road_width", "age", "building_age",
                                    "area", "land_area", "gross_area", "deal_type", "age_band"}
        ]
        for group in residual["groups"]:
            if group["key"] == "region":
                group["label"] = "지역별 오차(비식별)"
                for number, row in enumerate(group.get("groups", []), 1):
                    row["label"] = f"집단 {number}"
        for rank, row in enumerate(residual.get("influential", []), 1):
            row["rank"] = rank
        if residual.get("influential"):
            residual["influential_basis"] = "Cook 거리가 큰 순(회귀식에 미친 영향), 오차 크기 순이 아님"
        facts["screen_residuals"] = residual
    if upper := _project(facts.pop("screen_upper_refits", None), [_UPPER]):
        facts["screen_upper_refits"] = [row for row in upper if row.get("n") is not None]
    if local := _project(facts.pop("screen_local_explore", None), _LOCAL):
        if local.get("sample") and (local.get("predictive") or local.get("explanatory")):
            facts["screen_local_explore"] = local
    if twins := _project(facts.pop("screen_twin_explore", None), _TWINS):
        if facts.get("screen_local_explore"):
            if twins.get("twin1_ran") is not True:
                for key in ("twin1", "twin2", "comparison", "executed_regions", "regional_checks", "validation"):
                    twins.pop(key, None)
                twins["selection_changed"] = False
                twins["twin2_ran"] = False
            if twins.get("twin2_ran") is not True:
                twins.pop("twin2", None)
                if "comparison" in twins:
                    twins["comparison"] = [row for row in twins["comparison"] if row.get("title") != "Twin2"]
            facts["screen_twin_explore"] = twins
    if isinstance(raw := facts.pop("screen_predictions", None), dict):
        predictions = {}
        visible = {
            "basic": True,
            "upper": bool(facts.get("screen_upper_refits")),
            "candidate": bool((facts.get("screen_local_explore") or {}).get("selected")),
        }
        twins = facts.get("screen_twin_explore") or {}
        for slot in ("twin1", "twin2"):
            visible[slot] = bool(twins.get(slot)) and not twins.get("selection_changed")
        for key, enabled in visible.items():
            if not enabled:
                continue
            entry = raw.get(key)
            if not isinstance(entry, dict):
                continue
            signature = entry.get("model_signature")
            if not isinstance(signature, str) or not signature or entry.get("verified_model_signature") != signature:
                continue
            projected = _project(entry, _PREDICTION)
            if projected.get("hidden") is True:
                for field in ("y_hat", "ci_lower", "ci_upper", "pi_lower", "pi_upper", "unit_estimates"):
                    projected.pop(field, None)
            predictions[key] = projected
        if predictions:
            facts["screen_predictions"] = predictions
    return facts


# 순서가 모델 글의 JSON 키 순서가 된다. 바꾸지 않는다.
_MODEL_SCOPE_KEYS = (
    "region_label",
    "region_codes",
    "asset_type",
    "filters",
    "region_level",
    "region_code_count",
    "period",
    "as_of_month",
    "stats_reference_date",
)
_MODEL_FACT_KEYS = (
    "response_scale",
    "regression_transforms",
    "regression_reference_categories",
    "scatter_tab",
    "include_partial",
    "partial_tx_count",
    "primary",
    "analysis_scope",
    "partial_regressions",
    "correlations",
    "scatter_axis",
    "comparisons",
    "screen_residuals",
    "screen_predictions",
    "screen_upper_refits",
    "screen_local_explore",
    "screen_twin_explore",
    "screen_regression_stale",
    "regression_category_labels",
    # 서버가 만드는 값(built_regression.load). 화면이 보낸 값은 쓰지 않는다.
    "regression_partial_excluded",
    "regression_iqr",
    "transaction_prediction",
)
_MODEL_EXPLAIN_KEYS = (
    "spec_id",
    "spec_version",
    "title",
    "summary",
    "formula",
    "index_rule",
    "reference",
    "floor_groups",
    "controls",
    "interpretation",
    "limitations",
    "interpretation_hints",
    "presets",
)


def sanitize_context_for_model(context: dict[str, Any]) -> dict[str, Any]:
    """복합 화면 근거의 허용 키·투영으로 공통 비식별화를 부른다."""
    return sanitize_context(
        context,
        scope_keys=_MODEL_SCOPE_KEYS,
        fact_keys=_MODEL_FACT_KEYS,
        explain_keys=_MODEL_EXPLAIN_KEYS,
        project_facts=project_screen_facts,
    )
