"""Field projections for AI2's built screen result sections."""

from typing import Any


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
    "influential": [_fields("rank contract_year price predicted error_pct gross_area land_area cooks_d leverage")],
    "refit_shifts": [_fields("name before after shift_se shift_pct")],
}
_UPPER = {
    **_fields("admin_level scope_label n r_squared adj_r_squared mape cv_mape warning identification_warning"),
    "coefficients": _COEFFICIENTS,
    "entered_variables": [None],
}
_PREDICTION = {
    **_fields("scope_label admin_level n response_scale interval_percent hidden nonpositive_estimate negative_lower_bound "
              "y_hat ci_lower ci_upper pi_lower pi_upper extrapolation_level"),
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
    "regression_category_labels": {key: [None] for key in ("도로조건", "용도지역", "건축물용도", "구조", "유형", "지역")},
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
        facts["screen_residuals"] = residual
    if upper := _project(facts.pop("screen_upper_refits", None), [_UPPER]):
        facts["screen_upper_refits"] = [row for row in upper if row.get("n") is not None]
    if isinstance(raw := facts.pop("screen_predictions", None), dict):
        predictions = {}
        for key in ("basic", "upper"):
            if key == "upper" and not facts.get("screen_upper_refits"):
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
