"""AI-CTX-002: 예측 화면이 숨긴 금액은 근거에서 빼고, 요청에 있는 필드는 같은 정밀도로 남긴다."""

import re

from app.ai.dialogue import _render, _screen, number_policy
from app.ai.knowledge.product import (
    CH2_VALIDATION_METRICS,
    PREDICTION_INTERVAL_LEVEL,
    product_knowledge_pack,
)
from app.ai.schemas import AiContext, AiExplainRequest


def _card(**facts):
    base = {
        "y_hat": 70625.4,
        "pi_lower": 38645.2,
        "pi_upper": 102605.6,
        "ci_lower": 61640.1,
        "ci_upper": 79610.6,
        "n": 50,
    }
    base.update(facts)
    return _screen(AiContext(
        app="built",
        panel="PredictionCard",
        scope={"region_label": "대소읍", "asset_type": "commercial"},
        facts=base,
    ))


def _fact(evidence, prefix):
    return next(fact for fact in evidence.facts if fact.startswith(prefix))


def _index(evidence, prefix):
    return next(i for i, fact in enumerate(evidence.facts) if fact.startswith(prefix))


def test_hidden_amounts_are_omitted_and_the_reason_remains():
    evidence = _card(y_hat_suppressed=True, extrapolation_level=2, warnings=["학습 범위를 벗어난 입력입니다."])
    text = "\n".join(evidence.facts)
    for label in ("모형 추정값", "예측구간 하한", "예측구간 상한", "신뢰구간 하한", "신뢰구간 상한"):
        assert label not in text
    assert "70625" not in text
    assert "38645" not in text
    joined = "\n".join(evidence.notes)
    assert "화면 표시: 추정금액 숨김, 사유: 외삽 수준 2" in joined
    assert "서버 경고: 학습 범위를 벗어난 입력입니다." in joined
    assert "말하지" not in joined
    assert "외삽 수준: 2" in joined


def test_log_level_four_hides_amounts_without_the_flag():
    evidence = _card(extrapolation_level=4, response_scale="log")
    assert "모형 추정값" not in "\n".join(evidence.facts)
    assert "화면 표시: 추정금액 숨김, 사유: 외삽 수준 4" in evidence.notes


def test_linear_level_four_keeps_the_amounts():
    evidence = _card(extrapolation_level=4, response_scale="linear")
    assert "모형 추정값 70625만원" in evidence.facts
    assert "반응 척도: 선형" in evidence.notes


def test_nonpositive_and_negative_lower_follow_the_screen():
    negative = _card(y_hat=-10.2, ci_lower=-20.4, ci_upper=5.2, pi_lower=-30.2, pi_upper=8.4, nonpositive_estimate=True)
    assert "모형 추정값 -10만원" in negative.facts
    assert any("추정금액·가격으로 단정해 말하지 말고" in note for note in negative.notes)
    lower = _card(y_hat=100.2, ci_lower=-5.4, ci_upper=120.2, pi_lower=-8.2, pi_upper=140.6, negative_lower_bound=True)
    assert "모형 추정값 100만원" in lower.facts
    assert "신뢰구간 하한 -5만원" in lower.facts
    assert any("구간 하한이 0 미만이다" in note for note in lower.notes)


def test_request_fields_use_screen_precision_and_pass_number_policy():
    evidence = _card(
        interval_level=0.8,
        response_scale="loglog",
        adj_r_squared=0.6954,
        continuous_assessments=[{
            "name": "gross_area", "label": "연면적", "value": 120.4,
            "min": 40.2, "max": 800.6, "level": 1,
        }],
        warnings=["log-log 모형 — 면적·금액 log, 연식·더미는 선형"],
        extrapolation_level=1,
        duan_factor=1.0834,
        price_base_year=2024,
    )
    assert "반응 척도: 로그-로그(log-log)" in evidence.notes
    assert "서버 경고: log-log 모형 — 면적·금액 log, 연식·더미는 선형" in evidence.notes
    assert _fact(evidence, "조정 R² ") == "조정 R² 0.695"
    assert _fact(evidence, "연면적 입력값 ") == "연면적 입력값 120.4㎡"
    assert _fact(evidence, "연면적 학습 범위 하한 ") == "연면적 학습 범위 하한 40㎡"
    assert _fact(evidence, "연면적 학습 범위 상한 ") == "연면적 학습 범위 상한 801㎡"
    assert _fact(evidence, "연면적 외삽 수준 ") == "연면적 외삽 수준 1"
    assert _fact(evidence, "Duan 보정계수 ") == "Duan 보정계수 1.083"
    assert _fact(evidence, "가격 기준 연도 ") == "가격 기준 연도 2024년"
    assert _fact(evidence, "범위 수준 ") == "범위 수준 80%"
    sources = {"current": evidence}
    policy = number_policy("조정 R²와 연면적과 보정계수를 알려 줘", sources, docs=[])
    answer = (
        f"조정 R²는 {{{{current.f{_index(evidence, '조정 R² ')}}}}}입니다. "
        f"연면적 입력값은 {{{{current.f{_index(evidence, '연면적 입력값 ')}}}}}입니다. "
        f"학습 범위 하한은 {{{{current.f{_index(evidence, '연면적 학습 범위 하한 ')}}}}}입니다. "
        f"Duan 보정계수는 {{{{current.f{_index(evidence, 'Duan 보정계수 ')}}}}}입니다. "
        f"가격 기준 연도는 {{{{current.f{_index(evidence, '가격 기준 연도 ')}}}}}입니다. "
        f"범위 수준은 {{{{current.f{_index(evidence, '범위 수준 ')}}}}}입니다."
    )
    rendered = _render({"kind": "screen", "answer": answer}, sources, policy=policy)
    assert rendered is not None
    assert "0.695" in rendered[0]
    assert "120.4㎡" in rendered[0]
    assert "40㎡" in rendered[0]
    assert "1.083" in rendered[0]
    assert "2024년" in rendered[0]
    assert "80%" in rendered[0]


def test_interval_levels_70_80_95_are_registered_and_missing_stays_empty():
    for level, label in ((0.70, "70%"), (0.80, "80%"), (0.95, "95%")):
        evidence = _card(interval_level=level)
        assert f"범위 수준 {label}" in evidence.facts
        assert evidence.context["범위 수준"] == label
    missing = _card()
    assert not any(fact.startswith("범위 수준 ") for fact in missing.facts)
    assert "범위 수준" not in missing.context
    unknown = _card(interval_level=0.5)
    assert not any(fact.startswith("범위 수준 ") for fact in unknown.facts)


def test_validation_metric_definition_is_only_on_mape_panels():
    marker = "탐색 CS-MAPE"
    assert marker in CH2_VALIDATION_METRICS
    assert "먼저" not in CH2_VALIDATION_METRICS
    assert "말하라" not in CH2_VALIDATION_METRICS
    assert "안내하라" not in CH2_VALIDATION_METRICS
    for panel in ("RegressionCard", "RecommendationCard", "ModelSelectionCard", "PredictionCard"):
        assert marker in product_knowledge_pack(app="built", panel=panel)
    for app, panel in (
        ("built", ""),
        ("built", "RegressionScatterCard"),
        ("land", "LandMatrix"),
        ("profile", "RegionalProfile"),
        ("rent", "RentListCard"),
        ("collective", "BuildingRegressionPanel"),
        ("insight", "InsightReport"),
    ):
        assert marker not in product_knowledge_pack(app=app, panel=panel)


def test_sign_note_uses_server_flags_before_the_rounded_value():
    flagged = _card(
        y_hat=0.49,
        pi_lower=-1.2,
        pi_upper=3.4,
        ci_lower=-0.8,
        ci_upper=2.1,
        nonpositive_estimate=False,
        negative_lower_bound=True,
    )
    notes = "\n".join(flagged.notes)
    assert "구간 하한이 0 미만이다" in notes
    assert "단정해 말하지 말고" not in notes
    legacy = _card(y_hat=0.49, pi_lower=-1.2, pi_upper=3.4, ci_lower=-0.8, ci_upper=2.1)
    legacy_notes = "\n".join(legacy.notes)
    assert "구간 하한이 0 미만이다" in legacy_notes
    assert "단정해 말하지 말고" not in legacy_notes


def _hidden_context():
    return AiContext(
        app="built",
        panel="PredictionCard",
        purpose="prediction",
        scope={"region_label": "대소읍", "asset_type": "commercial"},
        facts={
            "y_hat": 70625.4,
            "pi_lower": 38645.2,
            "pi_upper": 102605.6,
            "ci_lower": 61640.1,
            "ci_upper": 79610.6,
            "n": 50,
            "y_hat_suppressed": True,
            "extrapolation_level": 4,
            "response_scale": "log",
            "interval_level": 0.8,
            "scope_label": "대소읍",
        },
    )


_HIDDEN_AMOUNT_TOKENS = ("70625", "38645", "102605", "102606", "61640", "79610", "79611")


def test_explain_without_llm_omits_hidden_amounts(monkeypatch):
    monkeypatch.setattr("app.ai.synthesis.llm_configured", lambda: False)
    monkeypatch.setattr("app.ai.orchestrator.polish_enabled", lambda: False)
    from app.ai.orchestrator import handle_explain

    response = handle_explain(AiExplainRequest(
        message="지금 예측 결과를 해석해 주세요.",
        context=_hidden_context(),
    ))
    assert response.llm_used is False
    assert "화면 표시: 추정금액 숨김, 사유: 외삽 수준 4" in response.answer
    for token in _HIDDEN_AMOUNT_TOKENS:
        assert token not in response.answer


def test_explain_with_llm_omits_hidden_amounts(monkeypatch):
    captured: dict[str, str] = {}

    def fake_chat(*, user, **kwargs):
        captured["user"] = user
        return "화면 표시: 추정금액 숨김, 사유: 외삽 수준 4"

    monkeypatch.setattr("app.ai.synthesis.llm_configured", lambda: True)
    monkeypatch.setattr("app.ai.llm.llm_configured", lambda: True)
    monkeypatch.setattr("app.ai.llm._openai_chat", fake_chat)
    monkeypatch.setattr("app.ai.orchestrator.polish_enabled", lambda: False)
    from app.ai.orchestrator import handle_explain

    response = handle_explain(AiExplainRequest(
        message="지금 예측 결과를 해석해 주세요.",
        context=_hidden_context(),
    ))
    assert response.llm_used is True
    assert "화면 표시: 추정금액 숨김, 사유: 외삽 수준 4" in response.answer
    for token in _HIDDEN_AMOUNT_TOKENS:
        assert token not in captured["user"]
        assert token not in response.answer


def test_prediction_interval_level_has_no_raw_keys_or_answer_orders():
    text = PREDICTION_INTERVAL_LEVEL
    assert "interval_level" not in text
    assert "response_scale" not in text
    for token in ("말한다", "먼저", "그다음", "붙이지 않는다", "채우지 않는다"):
        assert token not in text
    assert re.search(r"(채우|말하|붙이|안내하|제시하)지 않는다", text) is None
