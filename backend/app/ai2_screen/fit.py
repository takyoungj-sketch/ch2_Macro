"""Replay the displayed built regression's sample selection and fit for AI2 rows."""

import numpy as np
import pandas as pd

from app.built.regression import engine
from app.built.regression.residuals import _pct_errors
from app.built.schemas import RegressionRunRequest
from app.regression_sample_judge import judge_exog

PREDICTION_MISSING = "미제공"
PREDICTION_TIME_ADJUSTED = "미제공(시점 보정 회귀)"


def _fit_errors(y, X, frame, *, response_scale: str, pool_refit: bool):
    """화면(engine._fit_ols)과 같은 적합의 거래별 예측·오차율. 화면에 회귀 결과가 없는 조건이면 None."""
    import statsmodels.api as sm

    if len(y) < 10 or X.empty:
        return None
    model = sm.OLS(y, sm.add_constant(X, has_constant="add" if pool_refit else "skip")).fit()
    if judge_exog(model.model.exog).tier == "blocked":
        return None
    price = pd.to_numeric(frame["price"], errors="coerce").loc[y.index].to_numpy()
    predicted = engine._insample_pred_price(model, response_scale=response_scale)
    return pd.DataFrame({"predicted": predicted, "error_pct": _pct_errors(price, predicted)}, index=y.index)


def regression_rows(conn, request: dict, notes: dict | None = None) -> list[dict]:
    """화면 회귀의 지역 표본 행. 적합에 든 행에는 예측·오차율·절대오차 순위를 붙인다.

    `notes`(서버 내부용)에는 행에 담기지 않는 사실을 적는다: `prediction`(못 붙인 이유), `iqr`(제외 전·제외 건수),
    `mape`(거래별 오차의 평균 절대값), `fitted`(추출 전 적합 표본).
    """
    notes = {} if notes is None else notes
    notes["prediction"] = PREDICTION_MISSING
    req = RegressionRunRequest.model_validate(request)
    unified = engine.is_unified(req.asset_type)
    if req.pool_refit is not None:
        pool, year_index = engine._prepare_pool_refit(conn, req, req.pool_refit)
        frame = eligible = pool.df
        region_col = req.pool_refit.region_column
    else:
        before_iqr: list = []
        wide, req, addr4_city, mode, _ = engine._prepare_regression_scope(
            conn, req, count_partial=False, before_iqr=before_iqr
        )
        req = engine._with_recommendation_missing_policy(req)
        level = engine._focus_admin_level(req, addr4_city)
        if before_iqr:
            # run_regression과 같다: 지역 코드 조회는 한 번만 하고 IQR 앞뒤 표본에 같이 쓴다.
            unit_scope = level == "eupmyeondong" and engine._has_unit_region_scope(req) and not wide.empty
            before = engine._scope_for_level(
                before_iqr[0], req, level, addr4_city, mode, conn=conn if unit_scope else None
            )
            frame = (
                wide.loc[wide.index.isin(before.index)] if unit_scope
                else engine._scope_for_level(wide, req, level, addr4_city, mode, conn=conn)
            )
            notes["iqr"] = {"before_n": len(before), "excluded_n": len(before) - len(frame)}
        else:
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

    y, X, _ = engine._build_design_matrix(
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
    errors = None
    if year_index is not None:
        notes["prediction"] = PREDICTION_TIME_ADJUSTED
    else:
        try:
            errors = _fit_errors(
                y, X, eligible, response_scale=req.response_scale, pool_refit=req.pool_refit is not None
            )
        except Exception:  # noqa: BLE001 — 적합 실패가 질문을 막지 않는다. 예측 없이 진행한다.
            errors = None
    if errors is not None:
        size = errors["error_pct"].abs()
        notes["prediction"] = None
        notes["mape"] = float(size.mean()) if np.isfinite(size).any() else None
        # 순위는 2,000행 추출 전, 반올림 전 값으로 적합 표본 전체에서 매긴다.
        # 반올림은 화면(residuals.py)과 같은 파이썬 round를 쓴다.
        rounded = errors.map(lambda value: round(value, 1))
        result = result.join(rounded.assign(abs_error_rank=size.rank(method="min", ascending=False)))
        notes["fitted"] = result.loc[y.index]
    return result.sort_values("diag_contract_date", ascending=False, kind="stable").to_dict(orient="records")
