"""AI-CTX-003 ②: 서명 있는 묶음만 근거로 등록하고, 없으면 기존 예측 근거를 유지한다."""

import hashlib
import json
import re

from app.ai.dialogue import ScreenEvidence, _render, _screen, _sources, number_policy, suppress_rejected_prediction_history
from app.ai.knowledge.product import UNIT_PRICE_DEFINITION, product_knowledge_pack
from app.ai.open_mode import soft_facts_snapshot
from app.ai.prediction_narrative import prediction_diagnostics_from_facts
from app.ai.schemas import AiContext, AiDiagnosticPack
from app.ai.structured_context import CONTINUOUS_INPUTS, normalize_prediction, select_coefficients
from app.built.regression.engine import CONTINUOUS_VARS


def _bundle(**overrides):
    estimate = {
        "verified_model_signature": "fit-a",
        "y_hat": 1000.0, "pi_lower": 800.0, "pi_upper": 1200.0,
        "ci_lower": 900.0, "ci_upper": 1100.0,
        "interval_level": 0.8, "response_scale": "log",
        "y_hat_suppressed": False, "extrapolation_level": 0,
        "nonpositive_estimate": False, "negative_lower_bound": False,
    }
    body = {
        "model": {"signature": "fit-a", "response_scale": "log", "dependent": "log(거래금액)", "transforms": ["연면적 로그"]},
        "estimate": estimate,
        "sample": {"n": 50, "n_vars": 4, "region": "대소읍", "period": "2021-2025", "price_base_year": 2025},
        "fit": {"r_squared": 0.7124, "adj_r_squared": 0.6954, "f_p_value": 0.0004},
        "validation": {
            "train_mape": 18.42, "search_cv_mape": 22.1, "confirm_cv_mape": 24.05,
            "search": {"requested_folds": 4, "completed_folds": 3, "evaluated_n": 40},
            "confirm": {"requested_folds": 1, "completed_folds": 1, "evaluated_n": 8, "reason": "마지막 연도"},
        },
        "applicability": [{"name": "gross_area", "label": "연면적", "value": 180, "min": 40, "max": 800, "level": 0, "inside": True}],
        "design": {
            "intercept": "const",
            "continuous_columns": [{"input_name": "gross_area", "column": "gross_area", "log_transformed": True}],
            "categories": [{"kind": "zone_type", "entered": False, "reference": "일반", "coefficient_row": False}],
        },
        "coefficients": [
            {"name": "const", "label": "절편", "estimate": 12.34, "std_err": 0.2, "t_value": 4.2, "p_value": 0.0002, "identifiable": True},
            {"name": "gross_area", "label": "연면적", "estimate": 0.0000123, "std_err": 0.000001, "t_value": 2.2, "p_value": 0.034, "identifiable": True},
        ],
        "diagnostics": {"bias_pct": -3.2, "vif_ge_10": 1, "identification_warning": "일부 변수를 구분하기 어렵다"},
        "unit_estimates": {
            "nonpositive_estimate": False, "negative_lower_bound": False,
            "areas": [{"basis": "land_area", "status": "ok", "area_m2": 20}, {"basis": "gross_area", "status": "missing", "area_m2": None}],
            "values": [
                {"basis": "land_area", "per": "m2", "stat": "estimate", "value": 50.0, "unit": "만원/㎡", "area_m2": 20},
                {"basis": "land_area", "per": "pyeong", "stat": "estimate", "value": 165.3, "unit": "만원/평", "area_m2": 20},
                {"basis": "land_area", "per": "m2", "stat": "pi_lower", "value": -6.2, "unit": "만원/㎡", "area_m2": 20},
            ],
        },
    }
    body.update(overrides)
    return body


def _card(bundle=None, **facts):
    payload = {"y_hat": 1, "n": 10}
    if bundle is not None:
        payload["structured"] = bundle
    payload.update(facts)
    return _screen(AiContext(app="built", panel="PredictionCard", scope={"region_label": "대소읍", "asset_type": "commercial"}, facts=payload))


def test_bundle_registers_screen_labels_and_keeps_signatures_out():
    evidence = _card(_bundle())
    joined = "\n".join(evidence.facts + evidence.notes)
    assert "fit-a" not in joined
    assert "verified_model_signature" not in joined
    assert "반응 척도: 로그(semi-log)" in evidence.notes
    assert "개별공시지가는 반응 척도와 관계없이 로그다." in evidence.notes
    assert "자료 기간: 2021-2025" in evidence.notes
    assert "가격 기준 연도 2025년" in "\n".join(evidence.facts)
    assert "학습 MAPE 18.42%" in "\n".join(evidence.facts)
    assert "탐색 CV-MAPE 22.10%" in "\n".join(evidence.facts)
    assert "확인 CV-MAPE 24.05%" in "\n".join(evidence.facts)
    assert "탐색 요청 폴드 4개" in "\n".join(evidence.facts)
    assert "탐색 완료 폴드 3개" in "\n".join(evidence.facts)
    assert "대지면적 기준 ㎡당 환산단가(일체) 50.0만원/㎡" in "\n".join(evidence.facts)
    assert "대지면적 기준 평당 환산단가(일체) 165.3만원/평" in "\n".join(evidence.facts)
    assert "대지면적 기준 ㎡당 환산단가(일체) 예측구간 하한 -6.2만원/㎡" in "\n".join(evidence.facts)
    assert "연면적 입력이 없어 연면적 기준 환산단가(일체)는 없다" in evidence.notes
    assert "용도지역 입력 없음" in evidence.notes
    assert "용도지역 기준 범주: 일반" in evidence.notes
    assert "절편 p: 0.001 미만" in evidence.facts
    assert not any(fact.endswith(" p 0.001") for fact in evidence.facts)
    assert "연면적 계수 1.23e-05" in "\n".join(evidence.facts)


def test_exponential_coefficient_passes_number_policy():
    evidence = _card(_bundle())
    index = next(i for i, fact in enumerate(evidence.facts) if fact.startswith("연면적 계수"))
    sources = {"current": evidence}
    policy = number_policy("계수를 말해 줘", sources)
    rendered = _render({"kind": "screen", "answer": f"연면적 계수는 {{{{current.f{index}}}}}이다."}, sources, policy=policy)
    assert rendered is not None
    assert "1.23e-05" in rendered[0]


def test_rejected_bundle_does_not_fill_coefficients_or_validation():
    missing = _bundle()
    missing["model"]["signature"] = ""
    evidence = _card(missing, confirm_cv_mape=99, coefficients=[{"name": "other", "estimate": 9}])
    joined = "\n".join(evidence.facts)
    assert "확인 CV-MAPE" not in joined
    assert "other 계수" not in joined
    mismatch = _bundle()
    mismatch["estimate"]["verified_model_signature"] = "fit-b"
    mismatch["validation"]["confirm_cv_mape"] = 1
    evidence = _card(mismatch, confirm_cv_mape=99)
    assert "확인 CV-MAPE" not in "\n".join(evidence.facts)


def test_hidden_bundle_omits_amounts_and_unit_prices_on_every_path():
    hidden = _bundle()
    hidden["estimate"]["y_hat_suppressed"] = True
    hidden["estimate"]["extrapolation_level"] = 4
    hidden["estimate"]["response_scale"] = "log"
    evidence = _card(hidden)
    joined = "\n".join(evidence.facts + evidence.notes)
    assert "모형 추정값" not in joined
    assert "환산단가(일체) 50.0" not in joined
    assert "165.3" not in joined
    assert any("화면 표시: 추정금액 숨김" in note for note in evidence.notes)
    context = AiContext(app="built", panel="PredictionCard", scope={"region_label": "대소읍"}, facts={"structured": hidden, "prediction": {"y_hat": 1000, "unit_estimates": hidden["unit_estimates"]}})
    snapshot = soft_facts_snapshot(AiDiagnosticPack(bundle_id="prediction_explain", panel="PredictionCard", app="built", summary_lines=[], diagnostics={}, limitations=[]), scope_label="대소읍", context=context)
    assert "prediction" not in snapshot
    assert "unit_estimates" not in snapshot
    assert "추정금액 숨김" in snapshot["prediction_hide"]
    diagnostics = prediction_diagnostics_from_facts({"structured": hidden}, scope_label="대소읍")
    assert diagnostics["y_hat"] is None
    assert "unit_estimates" not in diagnostics
    assert diagnostics["amount_hide_note"]


def test_nested_prediction_dict_does_not_bypass_hiding():
    context = AiContext(app="built", panel="PredictionCard", scope={"region_label": "대소읍"}, facts={
        "prediction": {"y_hat": 1000, "pi_lower": 1, "unit_estimates": {"values": [{"value": 50}]}},
        "y_hat_suppressed": True, "extrapolation_level": 4, "response_scale": "log",
    })
    snapshot = soft_facts_snapshot(AiDiagnosticPack(bundle_id="prediction_explain", panel="PredictionCard", app="built", summary_lines=[], diagnostics={}, limitations=[]), scope_label="대소읍", context=context)
    assert "prediction" not in snapshot
    assert snapshot["prediction_hide"]


def test_coefficient_priority_keeps_design_columns_and_records_omission():
    rows = [{"name": f"extra_{i}", "label": f"기타{i}", "estimate": i + 1, "p_value": 0.2, "identifiable": True} for i in range(45)]
    rows.insert(10, {"name": "late", "label": "식별제한", "estimate": 3, "p_value": 0.2, "identifiable": False})
    rows.append({"name": "const", "label": "절편", "estimate": 1, "p_value": 0.2, "identifiable": True})
    rows.append({"name": "gross_area", "label": "연면적", "estimate": 2, "p_value": 0.2, "identifiable": True})
    design = {"intercept": "const", "continuous_columns": [{"input_name": "gross_area", "column": "gross_area"}], "categories": []}
    kept, omitted = select_coefficients(rows, design)
    names = [row["name"] for row in kept]
    assert names[0] == "const" and "gross_area" in names and "late" in names
    assert omitted == len(rows) - 40
    evidence = _card(_bundle(coefficients=rows, design=design))
    assert f"계수 전체 {len(rows)}행 중 {omitted}행 생략" in evidence.notes
    assert "절편 계수" in "\n".join(evidence.facts)
    assert "연면적 계수" in "\n".join(evidence.facts)


def test_applicability_rejects_amount_keys_and_zero_unit_price_stays():
    bundle = _bundle(applicability=[{"name": "y_hat", "label": "추정금액", "value": 1000, "min": 0, "max": 1, "level": 0, "inside": True}])
    bundle["unit_estimates"]["values"][0]["value"] = 0.0
    evidence = _card(bundle)
    assert "추정금액 입력값" not in "\n".join(evidence.facts)
    assert "대지면적 기준 ㎡당 환산단가(일체) 0.0만원/㎡" in "\n".join(evidence.facts)


def test_new_definition_is_a_fact_and_only_the_prediction_pack_changes():
    text = UNIT_PRICE_DEFINITION
    assert "먼저" not in text and "말하라" not in text and "제시하라" not in text
    assert re.search(r"(말하|안내하|제시하)지 않는다", text) is None
    assert "환산단가(일체)는 토지·건물 일체 추정금액을 그 면적으로 나눈 값이다." in text
    # RegressionCard 해시는 AI-CTX-004가 분석 설정 문장을 넣은 뒤의 값이다.
    same = {
        "": "bf08345f88913e4a00e7290c0fe14584be7e24692b6056fd910377eb04a24767",
        "RegressionCard": "d101f7546de763ec7acc8d550d93c4af46df1b151658111a7f2a8e4f5b0416ac",
        "RecommendationCard": "4766b5dd60037dfa5d74fdb05bb7a21a31e8cd8dc77371166a84abd3ad25f43d",
    }
    for panel, digest in same.items():
        assert hashlib.sha256(product_knowledge_pack(app="built", panel=panel).encode()).hexdigest() == digest
    prediction = hashlib.sha256(product_knowledge_pack(app="built", panel="PredictionCard").encode()).hexdigest()
    assert prediction != "b35a5d594d6ca7297f902bf284e63dadd2e09d2a56badb2c87cdf9a74163b8a6"
    assert "환산단가(일체)는 토지·건물 일체" in product_knowledge_pack(app="built", panel="PredictionCard")


def test_prompt_lengths_for_coefficient_caps():
    """재작성 메시지는 포함하지 않는다. 토크나이저가 없으면 글자 수다."""
    def prompt(facts):
        evidence = _card(**facts) if "structured" not in facts else _screen(AiContext(
            app="built", panel="PredictionCard", scope={"region_label": "대소읍", "asset_type": "commercial"}, facts=facts,
        ))
        payload = {"question": "회귀계수 해석해줘", "product_knowledge": [product_knowledge_pack(app="built", panel="PredictionCard")], "sources": {"current": {"facts": evidence.facts, "notes": evidence.notes}}}
        return len(json.dumps(payload, ensure_ascii=False))

    base = {"y_hat": 1000, "pi_lower": 1, "pi_upper": 2, "ci_lower": 1, "ci_upper": 2, "n": 50, "response_scale": "log", "interval_level": 0.8}
    sizes = {}
    for count in (12, 40, 120):
        rows = [{"name": "const", "label": "절편", "estimate": 1, "p_value": 0.2, "identifiable": True}]
        rows += [{"name": f"v{i}", "label": f"변수{i}", "estimate": 0.1 * i, "p_value": 0.2, "identifiable": True} for i in range(count - 1)]
        bundle = _bundle(coefficients=rows)
        sizes[count] = {"flat": prompt(base), "bundle": prompt({"structured": bundle, **base})}
    assert sizes[120]["bundle"] - sizes[40]["bundle"] < 400
    assert sizes[40]["bundle"] > sizes[12]["bundle"]


def _snapshot(facts):
    context = AiContext(app="built", panel="PredictionCard", scope={"region_label": "대소읍"}, facts=facts)
    pack = AiDiagnosticPack(bundle_id="prediction_explain", panel="PredictionCard", app="built", summary_lines=[], diagnostics={}, limitations=[])
    return soft_facts_snapshot(pack, scope_label="대소읍", context=context)


def test_mixed_formats_use_one_public_view():
    mismatched = _bundle()
    mismatched["estimate"]["verified_model_signature"] = "fit-b"
    facts = {
        "structured": mismatched,
        "y_hat": 1000, "pi_lower": 800, "pi_upper": 1200, "ci_lower": 900, "ci_upper": 1100,
        "prediction": {"y_hat": 9999, "unit_estimates": {"values": [{"value": 50, "debug_token": "secret"}]}},
    }
    evidence = _card(None, **facts)
    joined = "\n".join(evidence.facts)
    assert "모형 추정값 1000만원" in joined
    assert "9999" not in joined
    assert "환산단가" not in joined
    diagnostics = prediction_diagnostics_from_facts(facts, scope_label="대소읍")
    assert diagnostics["y_hat"] == 1000
    assert "unit_estimates" not in diagnostics
    snapshot = _snapshot(facts)
    assert snapshot["prediction"]["y_hat"] == 1000
    assert "unit_estimates" not in snapshot
    hidden = dict(facts)
    hidden["prediction"] = {"y_hat": 9999, "y_hat_suppressed": True, "unit_estimates": facts["prediction"]["unit_estimates"]}
    for path in (
        "\n".join(_card(None, **hidden).facts),
        str(prediction_diagnostics_from_facts(hidden, scope_label="대소읍")),
        str(_snapshot(hidden)),
    ):
        assert "1000" not in path
        assert "9999" not in path
        assert "secret" not in path


def test_allowlist_drops_unknown_names_kinds_and_debug_fields():
    bundle = _bundle(applicability=[
        {"name": "secret_price", "label": "추정금액", "value": 777, "min": 1, "max": 2},
        {"name": "gross_area", "label": "연면적", "value": 180, "min": 40, "max": 800, "level": 0, "inside": True},
        {"name": "building_age", "label": "연식", "value": 12, "min": 0, "max": 40},
        {"name": "assessed_land_price", "label": "개별공시지가", "value": 500000, "min": 1000, "max": 900000},
    ])
    bundle["design"]["categories"].append({"kind": "money_debug", "reference": "12345만원", "entered": False})
    bundle["unit_estimates"]["values"][0]["debug_token"] = "secret-debug"
    evidence = _card(bundle)
    joined = "\n".join(evidence.facts + evidence.notes)
    assert "777" not in joined and "12345" not in joined and "secret" not in joined
    assert "연면적 입력값 180㎡" in joined
    assert "연식 입력값 12년" in joined
    assert "개별공시지가 입력값 500000원/㎡" in joined
    view = normalize_prediction({"structured": bundle})
    assert "debug_token" not in json.dumps(view.unit_estimates, ensure_ascii=False)
    diagnostics = prediction_diagnostics_from_facts({"structured": bundle}, scope_label="대소읍")
    assert "secret-debug" not in json.dumps(diagnostics, ensure_ascii=False)
    assert CONTINUOUS_INPUTS == CONTINUOUS_VARS


def test_rejected_bundle_does_not_import_other_fit_metrics():
    rejected = _bundle()
    rejected["model"]["signature"] = ""
    other = _bundle()
    current = _screen(AiContext(
        app="built", panel="PredictionCard", scope={"region_label": "대소읍"},
        facts={"structured": rejected, "y_hat": 1000, "base_screen": {
            "panel": "PredictionCard", "scope": {"region_label": "대소읍"}, "facts": {"structured": other},
        }},
    ))
    previous = _screen(AiContext(app="built", panel="PredictionCard", scope={"region_label": "대소읍"}, facts={"structured": other}))
    original = list(previous.facts)
    quiet = suppress_rejected_prediction_history(current, previous, "이 추정 알려줘")
    sources = _sources("이 추정 알려줘", current, quiet)
    combined = "\n".join(sources["base"].facts + sources["previous"].facts)
    assert "24.05" not in combined
    assert previous.facts == original
    asked = suppress_rejected_prediction_history(current, previous, "아까 분석의 확인 오차는?")
    assert "확인 CV-MAPE 24.05%" in "\n".join(asked.facts)
    other_panel = _screen(AiContext(app="built", panel="RegressionCard", scope={"region_label": "대소읍"}, facts={}))
    other_panel.facts = ["확인 CV-MAPE 24.05%"]
    current.base = other_panel
    suppress_rejected_prediction_history(current, None, "이 추정 알려줘")
    assert current.base.facts == ["확인 CV-MAPE 24.05%"]


def test_bad_bundle_types_do_not_break_the_response():
    bundle = _bundle()
    bundle["model"]["response_scale"] = ["log"]
    bundle["applicability"] = "연면적"
    bundle["coefficients"] = 12
    bundle["design"] = {"categories": "zone_type", "continuous_columns": {"column": "gross_area"}}
    bundle["validation"] = ["24.05"]
    bundle["unit_estimates"] = {"values": "50"}
    evidence = _card(bundle)
    assert evidence.facts
    normalize_prediction({"structured": {"model": "fit-a", "estimate": None, "inputs": {"name": "y_hat"}}})
    normalize_prediction(None)


def test_evaluation_years_are_registered_only_when_present():
    missing = _card(_bundle())
    assert "평가 연도" not in "\n".join(missing.facts)
    bundle = _bundle()
    bundle["validation"]["search"]["requested_years"] = [2021, 2022, 2023]
    bundle["validation"]["search"]["completed_years"] = [2022, 2023]
    bundle["validation"]["confirm"]["requested_years"] = None
    joined = "\n".join(_card(bundle).facts)
    assert "탐색 요청 평가 연도 2021년" in joined
    assert "탐색 완료 평가 연도 2023년" in joined
    assert "확인 요청 평가 연도" not in joined


def test_server_unit_rejects_a_contradictory_row():
    bundle = _bundle()
    bundle["unit_estimates"]["values"].append({
        "basis": "land_area", "per": "m2", "stat": "pi_upper", "value": 52.0, "unit": "만원/평", "area_m2": 20,
    })
    bundle["unit_estimates"]["values"].append({
        "basis": "land_area", "per": "m2", "stat": "ci_lower", "value": 51.0, "area_m2": 20,
    })
    evidence = _card(bundle)
    joined = "\n".join(evidence.facts)
    assert "50.0만원/㎡" in joined
    assert "165.3만원/평" in joined
    assert "51.0만원/㎡" in joined
    assert "52.0만원/평" not in joined
    view = normalize_prediction({"structured": bundle})
    rendered = json.dumps(view.unit_estimates, ensure_ascii=False)
    assert "52.0" not in rendered and "만원/평" in rendered
    diagnostics = prediction_diagnostics_from_facts({"structured": bundle}, scope_label="대소읍")
    snapshot = _snapshot({"structured": bundle})
    assert "52.0" not in json.dumps(diagnostics, ensure_ascii=False)
    assert "52.0" not in json.dumps(snapshot, ensure_ascii=False)


def test_rejected_history_drops_signed_exponential_and_inequality_facts():
    other = _bundle()
    other["coefficients"][1]["t_value"] = -9.88e-05
    other["coefficients"][1]["p_value"] = 0.0002
    rejected = _bundle()
    rejected["model"]["signature"] = ""
    current = _screen(AiContext(
        app="built", panel="PredictionCard", scope={"region_label": "대소읍"},
        facts={"structured": rejected, "y_hat": 1000},
    ))
    previous = _screen(AiContext(app="built", panel="PredictionCard", scope={"region_label": "대소읍"}, facts={"structured": other}))
    quiet = suppress_rejected_prediction_history(current, previous, "이 추정 알려줘")
    quiet_text = "\n".join(quiet.facts)
    assert "-9.88e-05" not in quiet_text
    assert "0.001 미만" not in quiet_text
    assert "확인 CV-MAPE 24.05%" not in quiet_text
    asked = suppress_rejected_prediction_history(current, previous, "아까 그 분석의 t값은?")
    asked_text = "\n".join(asked.facts)
    assert "-9.88e-05" in asked_text
    assert "0.001 미만" in asked_text


def test_array_basis_skips_the_row_only():
    bundle = _bundle()
    bundle["unit_estimates"]["values"].append({
        "basis": ["land_area"], "per": "m2", "stat": "estimate", "value": 77, "unit": "만원/㎡",
    })
    bundle["unit_estimates"]["areas"].append({"basis": ["gross_area"], "status": "ok", "area_m2": 10})
    evidence = _card(bundle)
    assert "77" not in "\n".join(evidence.facts)
    assert "50.0만원/㎡" in "\n".join(evidence.facts)
    normalize_prediction({"structured": bundle, "unit_estimates": {"values": {"basis": ["land_area"]}}})


def test_flat_adjusted_r2_and_duan_leave_a_rejected_current_question():
    rejected = _bundle()
    rejected["model"]["signature"] = "fit-b"
    flat = {"y_hat": 900, "pi_lower": 800, "pi_upper": 1000, "ci_lower": 850, "ci_upper": 950, "adj_r_squared": 0.741, "duan_factor": 1.125}
    current = _screen(AiContext(
        app="built", panel="PredictionCard", scope={"region_label": "대소읍"},
        facts={"structured": rejected, "y_hat": 1000, "base_screen": {
            "panel": "PredictionCard", "scope": {"region_label": "대소읍"}, "facts": flat,
        }},
    ))
    previous = _screen(AiContext(app="built", panel="PredictionCard", scope={"region_label": "대소읍"}, facts=flat))
    quiet = suppress_rejected_prediction_history(current, previous, "이 추정 알려줘")
    sources = _sources("이 추정 알려줘", current, quiet)
    combined = "\n".join(sources["base"].facts + sources["previous"].facts)
    assert "조정 R² 0.741" not in combined
    assert "Duan 보정계수 1.125" not in combined
    assert "모형 추정값 900만원" in "\n".join(quiet.facts)
    asked = suppress_rejected_prediction_history(current, previous, "아까 분석의 적합도는?")
    kept = "\n".join(asked.facts)
    assert "조정 R² 0.741" in kept
    assert "Duan 보정계수 1.125" in kept


def _value_evidence(*values: str) -> ScreenEvidence:
    evidence = ScreenEvidence(context={"scope": {"region_label": "청주시"}, "panel": "PredictionCard", "app": "built"})
    for value in values:
        evidence.facts.append(f"표시 {value}")
        evidence.values[len(evidence.facts) - 1] = value
    return evidence


def _shown(answer: str, *values: str) -> str:
    evidence = _value_evidence(*values)
    rendered = _render({"kind": "screen", "answer": answer}, {"current": evidence}, policy=number_policy("계수", {"current": evidence}))
    assert rendered is not None
    return rendered[0]


def test_adjacent_references_are_separated_without_changing_spaced_lists():
    stuck = _shown(
        "연관이 나타났습니다{{current.f0}}{{current.f1}}{{current.f2}}.",
        "0.0003", "0.0003", "-0.0237",
    )
    assert stuck.endswith("나타났습니다 (0.0003, 0.0003, -0.0237).")
    assert "0.00030.0003" not in stuck
    road = _shown(
        "높은 방향입니다{{current.f0}}{{current.f1}}{{current.f2}}.",
        "0.1483", "0.4277", "0.662",
    )
    assert road.endswith("높은 방향입니다 (0.1483, 0.4277, 0.662).")
    spaced = _shown("각각 {{current.f0}}, {{current.f1}}", "0.0003", "0.0003")
    assert spaced == "각각 0.0003, 0.0003"
    assert _shown("계수는{{current.f0}}이다.", "0.0003") == "계수는 0.0003이다."
    assert _shown("{{current.f0}}이다.", "0.0003") == "0.0003이다."
    assert _shown("({{current.f0}})", "0.0003") == "(0.0003)"
    text = _shown("p는{{current.f0}}{{current.f1}}.", "0.001 미만", "0.001 미만")
    assert text == "p는 (0.001 미만, 0.001 미만)."


def test_reference_boundaries_keep_units_and_split_following_numbers():
    assert _shown("계수는 {{current.f0}}42입니다.", "42") == "계수는 42 42입니다."
    assert _shown("계수 {{current.f0}}0.0003입니다.", "0.0003") == "계수 0.0003 0.0003입니다."
    assert _shown("계수는 {{current.f0}}-0.0237입니다.", "-0.0237") == "계수는 -0.0237 -0.0237입니다."
    assert _shown("계수는 {{current.f0}}+42입니다.", "42") == "계수는 42 +42입니다."
    assert _shown("계수는 {{current.f0}}.0003입니다.", "0.0003") == "계수는 0.0003 .0003입니다."
    indexed = ScreenEvidence(context={"scope": {"region_label": "청주시"}, "panel": "PredictionCard", "app": "built"})
    for i in range(31):
        indexed.facts.append("표시 0")
        indexed.values[i] = "0"
    indexed.facts[30] = "표시 0.0003"
    indexed.values[30] = "0.0003"
    rendered = _render(
        {"kind": "screen", "answer": "**{{current.f30}}**입니다. 계수 {{current.f30}}0.0003입니다."},
        {"current": indexed},
        policy=number_policy("계수", {"current": indexed}),
    )
    assert rendered is not None
    assert rendered[0] == "**0.0003**입니다. 계수 0.0003 0.0003입니다."
    assert _shown("**{{current.f0}}**입니다.", "0.0003") == "**0.0003**입니다."
    assert _shown("**{{current.f0}}{{current.f1}}**", "0.0003", "0.0003") == "**(0.0003, 0.0003)**"
    assert _shown("*{{current.f0}}*", "0.0003") == "*0.0003*"
    assert _shown("__{{current.f0}}__", "0.0003") == "__0.0003__"
    assert _shown("{{current.f0}},{{current.f1}}", "0.0003", "0.0003") == "0.0003,0.0003"
    assert _shown("{{current.f0}}~{{current.f1}}", "4,000만원", "1억") == "4,000만원~1억"
    assert _shown("({{current.f0}})", "0.0003") == "(0.0003)"
    assert _shown("값은 {{current.f0}}.", "0.0003") == "값은 0.0003."
    assert _shown("비율은 {{current.f0}}입니다.", "80%") == "비율은 80%입니다."
    assert _shown("금액은 {{current.f0}}입니다.", "42만원") == "금액은 42만원입니다."
    assert _shown("{{current.f0}}만원", "42만원") == "42만원"
    assert _shown("{{current.f0}}%", "80%") == "80%"
    bare = _value_evidence("42")
    policy = number_policy("계수", {"current": bare})
    assert _render({"kind": "screen", "answer": "{{current.f0}}%"}, {"current": bare}, policy=policy) is None
    assert _render({"kind": "screen", "answer": "{{current.f0}}만원"}, {"current": bare}, policy=policy) is None

