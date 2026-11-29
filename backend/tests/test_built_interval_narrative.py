"""예측 해석이 화면이 고른 구간 수준을 말하고, 없는 값은 95로 둔다."""

from app.ai.built_explain import built_prediction_explain
from app.ai.knowledge.product import REGRESSION_LOGIC
from app.ai.prediction_narrative import (
    build_prediction_narrative,
    prediction_diagnostics_from_facts,
)


def _diagnostics(**extra):
    facts = {
        "y_hat": 100000,
        "pi_lower": 40000,
        "pi_upper": 160000,
        "ci_lower": 90000,
        "ci_upper": 110000,
        "n": 88,
        "warnings": ["주의 하나", "주의 둘", "주의 셋"],
    }
    facts.update(extra)
    return prediction_diagnostics_from_facts(facts, scope_label="은행동")


def test_diagnostics_keep_level_scale_extrapolation_and_duan():
    diag = _diagnostics(
        interval_level=0.8,
        response_scale="loglog",
        extrapolation_level=3,
        duan_factor=1.12,
    )
    assert diag["interval_level"] == 0.8
    assert diag["response_scale"] == "loglog"
    assert diag["extrapolation_level"] == 3
    assert diag["duan_factor"] == 1.12


def test_level_80_is_spoken_and_95_is_not():
    answer = build_prediction_narrative(
        diagnostics=_diagnostics(interval_level=0.8, response_scale="loglog"),
        scope_label="은행동",
    ).answer
    assert "80%" in answer
    assert "10건 중 약 2건" in answer
    assert "95" not in answer
    assert "안전 장치" in answer


def test_missing_level_stays_at_95():
    answer = build_prediction_narrative(
        diagnostics=_diagnostics(),
        scope_label="은행동",
    ).answer
    assert "95%" in answer


def test_linear_limit_is_kept_even_when_the_first_warnings_are_full():
    linear = build_prediction_narrative(
        diagnostics=_diagnostics(interval_level=0.8, response_scale="linear", extrapolation_level=3),
        scope_label="논현동",
    ).answer
    assert "금액이 높은 물건" in linear
    assert "외삽" in linear
    loglog = build_prediction_narrative(
        diagnostics=_diagnostics(interval_level=0.8, response_scale="loglog", duan_factor=1.2),
        scope_label="은행동",
    ).answer
    assert "금액이 높은 물건" not in loglog
    assert "가운데가 아닐 수" in loglog


def test_explain_and_knowledge_follow_the_selected_level():
    assert "80%" in built_prediction_explain(scope_label="은행동", interval_level=0.8).summary
    assert "95%" not in built_prediction_explain(scope_label="은행동", interval_level=0.8).summary
    assert "95%" in built_prediction_explain(scope_label="은행동").summary
    assert "10건 중 약 3건" in REGRESSION_LOGIC
    assert "10건 중 약 2건" in REGRESSION_LOGIC
    assert "항상 좁아지는 것은 아니다" in REGRESSION_LOGIC
    assert "안전 장치가 아니다" in REGRESSION_LOGIC
