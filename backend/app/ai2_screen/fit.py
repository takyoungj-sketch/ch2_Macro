"""Replay the displayed built regression's sample selection for AI2 rows."""

from app.built.regression import engine
from app.built.schemas import RegressionRunRequest


def regression_rows(conn, request: dict) -> list[dict]:
    req = RegressionRunRequest.model_validate(request)
    unified = engine.is_unified(req.asset_type)
    if req.pool_refit is not None:
        pool, year_index = engine._prepare_pool_refit(conn, req, req.pool_refit)
        frame = eligible = pool.df
        region_col = req.pool_refit.region_column
    else:
        wide, req, addr4_city, mode, _ = engine._prepare_regression_scope(conn, req, count_partial=False)
        req = engine._with_recommendation_missing_policy(req)
        level = engine._focus_admin_level(req, addr4_city)
        frame = engine._scope_for_level(wide, req, level, addr4_city, mode, conn=conn)
        eligible = engine._lock_recommendation_sample(
            frame, req, admin_level=level, addr4_city=addr4_city, mode=mode, unified=unified
        )
        region_col = engine._region_dummy_column(req.variables, level, addr4_city=addr4_city)
        year_index = engine._window_year_index(wide, req)
    if frame.empty:
        return []

    if year_index is not None:
        from app.built.regression.price_index import deflate_prices

        eligible = deflate_prices(eligible, year_index)

    y, _, _ = engine._build_design_matrix(
        eligible, req.variables, unified=unified, response_scale=req.response_scale,
        region_col=region_col, categorical_missing=req.categorical_missing,
    )
    category_columns = engine._enabled_category_columns(req.variables, region_col)
    fit = dict.fromkeys(y.index, "포함")
    eligible_index = set(eligible.index)
    for index, row in frame.loc[~frame.index.isin(y.index)].iterrows():
        if index not in eligible_index:
            fit[index] = "제외:추천 표본 조건"
            continue
        code, label = engine._row_drop_reason(row, req.variables, response_scale=req.response_scale)
        if code == "other" and req.categorical_missing == "drop":
            category = engine._category_drop_reason(row, category_columns)
            if category is not None:
                _, label = category
        fit[index] = f"제외:{label}"

    result = frame.assign(fit=frame.index.map(fit))
    return result.sort_values("diag_contract_date", ascending=False, kind="stable").to_dict(orient="records")
