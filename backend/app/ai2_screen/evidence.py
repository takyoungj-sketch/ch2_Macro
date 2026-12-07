"""AI2 labels derived from the built regression and its active query."""

from app.built.regression import engine

_PERIOD_KEYS = ("contract_year_from", "contract_year_to", "as_of_month", "window_years")
_REFERENCE_KEYS = {
    "road_": "road_width_reference",
    "zone_": "zone_reference",
    "use_": "building_use_reference",
    "struct_": "structure_reference",
    "atype_": "asset_type_reference",
    "loc_": "region_reference",
}


_RAW_UNITS = {
    "gross_area": "㎡",
    "land_area": "㎡",
    "building_age": "년",
    "assessed_land_price": "원/㎡",
}


def _regression_transforms(facts: dict, scale: str | None) -> dict[str, str]:
    primary = facts.get("primary")
    coefficients = primary.get("coefficients") if isinstance(primary, dict) else None
    if not isinstance(coefficients, list) or not coefficients or scale not in ("linear", "log", "loglog"):
        return {}

    transforms = {
        "종속변수 거래금액": "자연로그(만원 원값)" if engine._uses_log_y(scale) else "원값(만원)",
    }
    # The screen's coefficient names identify the columns actually used by the engine.
    for coefficient in coefficients:
        name = coefficient.get("name") if isinstance(coefficient, dict) else None
        if not isinstance(name, str) or name == "const":
            continue
        if name in engine._CONT_LABELS:
            label = engine._coef_display_name(name, response_scale=scale)
            unit = _RAW_UNITS.get(name)
            if label.startswith("log(") and label.endswith(")"):
                transforms[label[4:-1]] = f"자연로그({unit} 원값)" if unit else "자연로그(원값)"
            else:
                transforms[label] = f"원값({unit})" if unit else "원값"
        elif prefix := engine._dummy_prefix(name):
            transforms[engine._DUMMY_KINDS[prefix]] = "기준 범주 대비 더미"
    return transforms


def _regression_references(primary: object) -> dict[str, str]:
    if not isinstance(primary, dict):
        return {}
    options = primary.get("predict_options")
    coefficients = primary.get("coefficients")
    if not isinstance(options, dict) or not isinstance(coefficients, list):
        return {}
    entered = {
        engine._dummy_prefix(coef["name"]) for coef in coefficients
        if isinstance(coef, dict) and isinstance(coef.get("name"), str)
    }
    return {
        engine._DUMMY_KINDS[prefix]: options[key]
        for prefix, key in _REFERENCE_KEYS.items()
        if prefix in entered and isinstance(options.get(key), str) and options[key].strip()
    }


def with_built_labels(context: dict, query: dict) -> dict:
    request = query.get("regression") or query
    period = {key: request[key] for key in _PERIOD_KEYS if request.get(key) is not None}
    scope = {**(context.get("scope") or {}), "period": period}
    facts = {**(context.get("facts") or {})}
    scale = request.get("response_scale") or facts.get("response_scale")
    transforms = _regression_transforms(facts, scale)
    if transforms:
        facts["regression_transforms"] = transforms
    references = _regression_references(facts.get("primary"))
    facts.pop("regression_reference_categories", None)
    if references:
        facts["regression_reference_categories"] = references
    if facts.get("correlations"):
        facts["correlations"] = [
            {**series, "y_axis_label": "금액(만원)", "y_axis_target": "거래 총액", "method": "Pearson"}
            for series in facts["correlations"] if isinstance(series, dict)
        ]
    if facts.get("partial_regressions"):
        facts["scatter_axis"] = {"partial": "다른 변수를 통제한 거래 총액의 잔차(회귀 반응 척도)"}
    return {**context, "scope": scope, "facts": facts}
