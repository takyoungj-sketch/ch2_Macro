"""AI2 labels derived from the built regression and its active query."""

_PERIOD_KEYS = ("contract_year_from", "contract_year_to", "as_of_month", "window_years")


def with_built_labels(context: dict, query: dict) -> dict:
    request = query.get("regression") or query
    period = {key: request[key] for key in _PERIOD_KEYS if request.get(key) is not None}
    scope = {**(context.get("scope") or {}), "period": period}
    facts = {**(context.get("facts") or {})}
    if facts.get("correlations"):
        facts["correlations"] = [
            {**series, "y_axis_label": "금액(만원)", "y_axis_target": "거래 총액", "method": "Pearson"}
            for series in facts["correlations"] if isinstance(series, dict)
        ]
    if facts.get("partial_regressions"):
        facts["scatter_axis"] = {"partial": "다른 변수를 통제한 거래 총액의 잔차(회귀 반응 척도)"}
    return {**context, "scope": scope, "facts": facts}
