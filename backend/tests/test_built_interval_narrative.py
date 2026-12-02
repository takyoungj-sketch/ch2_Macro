"""예측 해석은 응답의 구간 수준만 말한다. 필드가 없으면 숫자 수준을 만들지 않는다."""

from app.ai.built_explain import built_prediction_explain
from app.ai.knowledge.product import (
    PREDICTION_INTERVAL_LEVEL,
    REGRESSION_LOGIC,
    product_knowledge_excerpt,
    product_knowledge_pack,
)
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


def test_level_80_is_conditional_and_95_is_not():
    answer = build_prediction_narrative(
        diagnostics=_diagnostics(interval_level=0.8, response_scale="loglog"),
        scope_label="은행동",
    ).answer
    assert "80% 평균 추정범위" in answer
    assert "80% 개별 예측범위" in answer
    assert "모형의 가정이 맞다면" in answer
    assert "10건 중 약 2건은 범위 밖일 수 있습니다" in answer
    assert "95" not in answer


def test_missing_level_does_not_invent_a_number():
    answer = build_prediction_narrative(
        diagnostics=_diagnostics(),
        scope_label="은행동",
    ).answer
    assert "확인할 수 없습니다" in answer
    for token in ("70", "80", "95"):
        assert token not in answer
    assert "40,000" in answer or "4만" in answer or "40000" in answer


def test_wide_complaint_explains_variation_before_accuracy():
    diagnostics = _diagnostics(interval_level=0.8, response_scale="log")
    diagnostics["pi_lower"] = 90000
    diagnostics["pi_upper"] = 110000
    answer = build_prediction_narrative(
        diagnostics=diagnostics,
        scope_label="은행동",
        message="예측범위가 너무 넓어요",
    ).answer
    assert answer.index("당사자 사정") < answer.index("정확도는 오르지 않습니다")
    assert "폭과 실제 적중률" in answer


def test_linear_limit_is_kept_even_when_the_first_warnings_are_full():
    linear = build_prediction_narrative(
        diagnostics=_diagnostics(interval_level=0.8, response_scale="linear", extrapolation_level=3),
        scope_label="논현동",
    ).answer
    assert "충분히 반영하지 못할 수 있습니다" in linear
    assert "가능성이 높" not in linear
    assert "외삽" in linear
    loglog = build_prediction_narrative(
        diagnostics=_diagnostics(interval_level=0.8, response_scale="loglog", duan_factor=1.2),
        scope_label="은행동",
    ).answer
    assert "금액이 높은 물건" not in loglog
    assert "가운데가 아닐 수" in loglog


def test_explain_and_knowledge_follow_the_selected_level():
    spoken = built_prediction_explain(scope_label="은행동", interval_level=0.8).summary
    assert "80% 개별 예측범위" in spoken
    assert "80% 평균 추정범위" in spoken
    assert "95" not in spoken
    silent = built_prediction_explain(scope_label="은행동").summary
    for token in ("70", "80", "95"):
        assert token not in silent
    assert "숫자 수준은 말하지 않습니다" in silent
    assert "모형의 가정이 맞다면" in PREDICTION_INTERVAL_LEVEL
    assert "10건 중 약 2건" in PREDICTION_INTERVAL_LEVEL
    assert "범위 밖일 수 있다" in PREDICTION_INTERVAL_LEVEL
    assert "그 항목이 없으면 수준 숫자는 근거에 없다" in PREDICTION_INTERVAL_LEVEL
    assert "채우지 않는다" not in PREDICTION_INTERVAL_LEVEL
    assert "폭과 실제 적중률을 함께 본다" in PREDICTION_INTERVAL_LEVEL
    assert "충분히 반영하지 못할 수 있습니다" in PREDICTION_INTERVAL_LEVEL
    assert "가능성이 높다" not in PREDICTION_INTERVAL_LEVEL
    assert "interval_level" not in REGRESSION_LOGIC


def test_interval_guidance_stays_on_the_prediction_panel():
    marker = "그 항목이 없으면 수준 숫자는 근거에 없다"
    assert marker in product_knowledge_pack(app="built", panel="PredictionCard")
    assert marker in product_knowledge_excerpt(
        app="built", panel="PredictionCard", message="안녕하세요",
    )
    for panel in ("", "RegressionCard", "RecommendationCard", "ModelSelectionCard"):
        pack = product_knowledge_pack(app="built", panel=panel)
        assert marker not in pack
        assert "Duan smearing" in pack
    assert marker not in product_knowledge_excerpt(
        app="built", panel="RegressionCard", message="안녕하세요",
    )
    land = product_knowledge_pack(app="land", panel="PaidMatrixCell")
    collective = product_knowledge_pack(app="collective", panel="BuildingRegressionPanel")
    assert marker not in land
    assert marker not in collective
    assert "용도지역" in land
    assert "단지/코호트" in collective


def test_prediction_evidence_keeps_the_selected_level_and_rounds_like_the_screen():
    from app.ai.dialogue import _screen
    from app.ai.schemas import AiContext

    evidence = _screen(AiContext(
        app="built",
        panel="PredictionCard",
        scope={"region_label": "대전 중구", "asset_type": "commercial,detached"},
        facts={
            "y_hat": 38752.12,
            "pi_lower": 26499.975,
            "pi_upper": 51000.4,
            "ci_lower": 30000.5,
            "ci_upper": 40000.2,
            "interval_level": 0.7,
            "n": 88,
        },
    ))
    text = "\n".join(evidence.facts)
    assert "범위 수준 70%" in text
    assert evidence.context["범위 수준"] == "70%"
    assert "interval_level" not in text
    assert "38752.12" not in text
    assert "38752만원" in text
    assert "26499.975" not in text
    assert "26500만원" in text
    assert "30001만원" in text
    assert "0.80" not in text
    assert "0.95" not in text


def test_missing_interval_level_is_not_invented_for_the_assistant():
    from app.ai.dialogue import _screen
    from app.ai.schemas import AiContext

    evidence = _screen(AiContext(
        app="built",
        panel="PredictionCard",
        scope={"region_label": "대전 중구"},
        facts={"y_hat": 1000.4, "pi_lower": 800.2, "pi_upper": 1200.2, "n": 10},
    ))
    text = "\n".join(evidence.facts)
    assert "interval_level" not in text
    assert "범위 수준" not in text
    assert "70%" not in text and "80%" not in text and "95%" not in text
    assert "interval_level" not in evidence.context
    assert "범위 수준" not in evidence.context
    assert "1000만원" in text
    assert "1000.4" not in text


def test_land_prediction_amounts_are_not_rewritten():
    from app.ai.dialogue import _screen
    from app.ai.schemas import AiContext

    evidence = _screen(AiContext(
        app="land",
        panel="RegionalRegressionModal",
        scope={"region_label": "강남구"},
        facts={"ran": True, "n": 10, "prediction": {"y_hat": 12.34, "interval_level": 0.8}},
    ))
    text = "\n".join(evidence.facts)
    assert "12.34" in text
    assert "interval_level" not in text
    assert "범위 수준" not in text


def test_open_mode_snapshot_keeps_the_selected_level():
    from app.ai.open_mode import soft_facts_snapshot
    from app.ai.schemas import AiContext, AiDiagnosticPack

    bundle = AiDiagnosticPack(
        bundle_id="prediction_explain", panel="PredictionCard", app="built",
        summary_lines=[], diagnostics={},
    )
    present = soft_facts_snapshot(bundle, scope_label="중구", context=AiContext(
        app="built", panel="PredictionCard",
        facts={"y_hat": 10.6, "pi_lower": 1.2, "pi_upper": 3, "ci_lower": 4, "ci_upper": 5, "interval_level": 0.8},
    ))
    assert present["prediction"]["범위 수준"] == "80%"
    assert "interval_level" not in present["prediction"]
    assert present["prediction"]["y_hat"] == 11
    missing = soft_facts_snapshot(bundle, scope_label="중구", context=AiContext(
        app="built", panel="PredictionCard",
        facts={"y_hat": 10, "pi_lower": 1, "pi_upper": 2, "ci_lower": 3, "ci_upper": 4},
    ))
    assert "interval_level" not in missing["prediction"]
    assert "범위 수준" not in missing["prediction"]


def test_level_reference_renders_percent_and_literal_percent_passes():
    from app.ai.dialogue import _render, _screen
    from app.ai.schemas import AiContext

    for level, label in ((0.70, "70%"), (0.80, "80%"), (0.95, "95%")):
        evidence = _screen(AiContext(
            app="built",
            panel="PredictionCard",
            scope={"region_label": "대전 중구"},
            facts={
                "y_hat": 1000,
                "pi_lower": 800,
                "pi_upper": 1200,
                "interval_level": level,
                "n": 10,
            },
        ))
        text = "\n".join(evidence.facts)
        assert f"범위 수준 {label}" in text
        index = next(i for i, fact in enumerate(evidence.facts) if fact.startswith("범위 수준 "))
        cited = _render(
            {"kind": "screen", "answer": f"이 범위는 {{{{current.f{index}}}}}입니다."},
            {"current": evidence},
        )
        assert cited is not None
        assert cited[0] == f"이 범위는 {label}입니다."
        literal = _render(
            {"kind": "screen", "answer": f"추정은 {{{{current.f0}}}}입니다. 이 결과는 {label} 수준입니다."},
            {"current": evidence},
        )
        assert literal is not None
        assert label in literal[0]
        assert "( 수준)" not in literal[0]

    unknown = _screen(AiContext(
        app="built",
        panel="PredictionCard",
        scope={"region_label": "대전 중구"},
        facts={"y_hat": 1000, "interval_level": 0.5, "n": 10},
    ))
    unknown_text = "\n".join(unknown.facts)
    assert "범위 수준" not in unknown_text
    assert "50%" not in unknown_text
