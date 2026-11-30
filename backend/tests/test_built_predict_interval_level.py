"""복합 예측구간 수준. 필드를 비우면 기존 95%와 같고, 수준은 서명에 들어가지 않는다."""

from __future__ import annotations

import inspect

import pytest
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute, get_request_handler
from pydantic import ValidationError

from app.built.regression import engine as eng
from app.built.schemas import (
    PoolRefit,
    RegressionPredictRequest,
    RegressionRunRequest,
    RegressionSelectionRequest,
    RegressionVariableSpec,
)
from tests.test_built_predict_duan import _request, _scope_df


@pytest.fixture
def patched_scope(monkeypatch):
    df = _scope_df()

    def _prepare(_conn, req):
        return df, req, False, "single", 0

    monkeypatch.setattr(eng, "_prepare_regression_scope", _prepare)
    monkeypatch.setattr(eng, "_scope_for_level", lambda wide_df, *a, **k: wide_df)
    return df


def _width(result, kind: str) -> float:
    if kind == "pi":
        return result.pi_upper - result.pi_lower
    return result.ci_upper - result.ci_lower


def test_missing_level_matches_explicit_95(patched_scope):
    omitted = eng.predict_regression(None, _request("loglog"))
    explicit = eng.predict_regression(None, _request("loglog").model_copy(update={"interval_level": 0.95}))
    assert omitted.interval_level == 0.95
    assert explicit.interval_level == 0.95
    assert omitted.y_hat == pytest.approx(explicit.y_hat)
    assert omitted.pi_lower == pytest.approx(explicit.pi_lower)
    assert omitted.pi_upper == pytest.approx(explicit.pi_upper)
    assert omitted.ci_lower == pytest.approx(explicit.ci_lower)
    assert omitted.ci_upper == pytest.approx(explicit.ci_upper)
    assert omitted.duan_factor == pytest.approx(explicit.duan_factor)


def test_interval_width_increases_with_level(patched_scope):
    outs = {
        level: eng.predict_regression(None, _request("log").model_copy(update={"interval_level": level}))
        for level in (0.70, 0.80, 0.95)
    }
    assert outs[0.70].y_hat == pytest.approx(outs[0.80].y_hat)
    assert outs[0.80].y_hat == pytest.approx(outs[0.95].y_hat)
    assert _width(outs[0.70], "pi") < _width(outs[0.80], "pi") < _width(outs[0.95], "pi")
    assert _width(outs[0.70], "ci") < _width(outs[0.80], "ci") < _width(outs[0.95], "ci")
    assert [outs[level].interval_level for level in (0.70, 0.80, 0.95)] == [0.70, 0.80, 0.95]


def test_level_change_does_not_invalidate_model_signature(patched_scope):
    fit = eng._fit_ols(patched_scope, RegressionVariableSpec(
        gross_area=True, land_area=False, building_age=True,
        road_width_dummy=False, zone_type_dummy=False, building_use_dummy=False,
        structure_dummy=False, asset_type_dummy=False,
    ), "sigungu", response_scale="log")
    signature = fit.analysis.model_signature
    for level in (None, 0.70, 0.80, 0.95):
        req = _request("log").model_copy(update={
            "expected_model_signature": signature,
            "interval_level": level,
        })
        out = eng.predict_regression(None, req)
        assert out.y_hat == pytest.approx(eng.predict_regression(None, _request("log")).y_hat)


def test_pool_refit_uses_the_same_interval_level(patched_scope, monkeypatch):
    class _Pool:
        df = patched_scope
        scope_label = "통합회귀"

    monkeypatch.setattr(eng, "_prepare_pool_refit", lambda conn, req, refit: (_Pool(), None))
    fit = eng._fit_ols(patched_scope, RegressionVariableSpec(
        gross_area=True, land_area=False, building_age=True,
        road_width_dummy=False, zone_type_dummy=False, building_use_dummy=False,
        structure_dummy=False, asset_type_dummy=False,
    ), "eupmyeondong", response_scale="loglog")
    refit = PoolRefit(
        admin_level="eupmyeondong",
        region_column="addr3",
        model_signature=fit.analysis.model_signature,
    )
    narrow = eng.predict_regression(None, _request("loglog").model_copy(update={
        "admin_level": "eupmyeondong",
        "pool_refit": refit,
        "interval_level": 0.70,
    }))
    wide = eng.predict_regression(None, _request("loglog").model_copy(update={
        "admin_level": "eupmyeondong",
        "pool_refit": refit,
        "interval_level": 0.95,
    }))
    assert narrow.interval_level == 0.70
    assert wide.interval_level == 0.95
    assert narrow.y_hat == pytest.approx(wide.y_hat)
    assert _width(narrow, "pi") < _width(wide, "pi")


def test_level_does_not_change_fit_or_recommendation_inputs(patched_scope):
    spec = RegressionVariableSpec(
        gross_area=True, land_area=False, building_age=True,
        road_width_dummy=False, zone_type_dummy=False, building_use_dummy=False,
        structure_dummy=False, asset_type_dummy=False,
    )
    first = eng._fit_ols(patched_scope, spec, "sigungu", response_scale="log", with_cv=True)
    second = eng._fit_ols(patched_scope, spec, "sigungu", response_scale="log", with_cv=True)
    assert first.r_squared == pytest.approx(second.r_squared)
    assert first.mape == pytest.approx(second.mape)
    assert first.cv_mape == second.cv_mape
    assert [(c.name, c.estimate) for c in first.coefficients] == [
        (c.name, c.estimate) for c in second.coefficients
    ]
    hats = []
    for level in (0.70, 0.80, 0.95):
        out = eng.predict_regression(None, _request("log").model_copy(update={
            "interval_level": level,
            "expected_model_signature": first.analysis.model_signature,
        }))
        hats.append(out.y_hat)
        assert out.interval_level == level
    assert hats[0] == pytest.approx(hats[1])
    assert hats[1] == pytest.approx(hats[2])
    assert "interval_level" not in RegressionRunRequest.model_fields
    assert "interval_level" not in RegressionSelectionRequest.model_fields


def test_rejected_interval_level_is_a_request_validation_error():
    """허용값 밖은 요청 모델이 거부한다. FastAPI는 그 검증 오류를 422로 돌려준다."""
    for bad in (0.50, 0.90, 1.0):
        with pytest.raises(ValidationError):
            RegressionPredictRequest(admin_level="sigungu", interval_level=bad)
    assert RegressionPredictRequest(admin_level="sigungu").interval_level is None
    assert RegressionPredictRequest(admin_level="sigungu", interval_level=0.8).interval_level == 0.80
    for good in (0.70, 0.80, 0.95):
        assert RegressionPredictRequest(admin_level="sigungu", interval_level=good).interval_level == good

    from app.built.router import router

    route = next(
        item for item in router.routes
        if isinstance(item, APIRoute)
        and item.path == "/built/regression/predict"
        and "POST" in (item.methods or set())
    )
    body = next(param for param in route.dependant.body_params if param.name == "body")
    assert body.field_info.annotation is RegressionPredictRequest
    assert "RequestValidationError" in inspect.getsource(get_request_handler)
    assert "422" in inspect.getsource(request_validation_exception_handler)
    assert issubclass(RequestValidationError, Exception)
