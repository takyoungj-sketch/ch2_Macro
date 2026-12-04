"""AI-CTX-004 ①: 회귀 응답에 있는 설정·검증·표본 단계만 근거로 남긴다."""

from app.ai.dialogue import ScreenEvidence, _screen
from app.ai.knowledge.product import (
    BUILT_REGRESSION_SETTINGS,
    COLLECTIVE_BUILDING_SETTINGS,
    COLLECTIVE_COMMERCIAL_SETTINGS,
    product_knowledge_pack,
)
from app.ai.open_mode import soft_facts_snapshot
from app.ai.regression_settings import read_regression_settings
from app.ai.schemas import AiContext, AiDiagnosticPack


def _collective(**overrides):
    raw = {
        "n": 100,
        "r_squared": 0.41,
        "adj_r_squared": 0.4,
        "mape": 11.2,
        "cv_mape": 12.5,
        "f_p_value": 0.01,
        "model_type": "log",
        "building_key": "BLD-1",
        "transaction_id": "TX-999",
        "missing_treatment_label": "범주 결측은 미상 범주로 유지. 미상은 기준 범주가 아님",
        "n_excluded_missing": 59,
        "excluded_variables": [
            {"variable": "dong_unknown", "label": "동 미상", "reason_code": "single", "message": "값이 한 가지뿐이라 계수를 나눌 수 없다", "column": "dong"},
        ],
        "predict_options": {"exclusive_area": {"name": "exclusive_area", "min": 40.5, "max": 120}, "dongs": ["101동"]},
        "analysis": {
            "conditions": {"exclude_outliers_iqr": True, "outlier_iqr_multiplier": 3, "variables": {"floor": True}},
            "sample_steps": [
                {"label": "조회 조건에 맞는 입력 거래", "n": 180, "excluded": 0},
                {"label": "기본 값·이상치·범주 결측 확인 후", "n": 140, "excluded": 40},
                {"label": "단지·변수 자료 확인 후 적합", "n": 100, "excluded": 40},
            ],
            "metrics": [{
                "role": "selection_validation",
                "validation": {
                    "status": "partial",
                    "requested_folds": 4,
                    "completed_folds": 3,
                    "failures": [{"fold": 2, "code": "fit_failure", "reason": "해당 분할에서 모형 적합이 실패했습니다."}],
                },
            }],
        },
        "coefficients": [{"name": "const", "label": "절편", "coef": 1.2, "p": 0.01}],
    }
    raw.update(overrides)
    return raw


def _screen_text(panel: str, raw: dict, app: str = "collective") -> tuple[str, str, ScreenEvidence]:
    evidence = _screen(AiContext(app=app, panel=panel, scope={"region_label": "청주시"}, facts=raw))
    return "\n".join(evidence.facts), "\n".join(evidence.notes), evidence


def test_collective_settings_are_registered_without_raw_keys():
    facts, notes, evidence = _screen_text("BuildingRegressionPanel", _collective())
    assert "적합 표본 100건" in facts
    assert "CV-MAPE 12.5%" in facts
    assert facts.count("CV-MAPE") == 1
    assert "IQR 금액 이상치 제외: 켬" in notes
    assert "IQR 배수 3" in facts
    assert "범주 결측 처리: 범주 결측은 미상 범주로 유지" in notes
    assert "범주 결측으로 제외된 거래 59건" in facts
    assert "자동 제외 변수: 동 미상 — 값이 한 가지뿐이라 계수를 나눌 수 없다" in notes
    assert "탐색 검증 전체 CV-MAPE: 일부 제공" in notes
    assert "탐색 요청 폴드 4개" in facts
    assert "탐색 완료 폴드 3개" in facts
    assert "실패 폴드 사유: 해당 분할에서 모형 적합이 실패했습니다." in notes
    assert "전용면적 적합 범위 최소 40.5㎡" in facts
    assert "전용면적 적합 범위 최대 120㎡" in facts
    assert "표본 단계: 조회 조건에 맞는 입력 거래 180건" in facts
    joined = facts + "\n" + notes
    for hidden in ("transaction_id", "TX-999", "exclude_outliers_iqr", "dong_unknown", "BLD-1", "101동"):
        assert hidden not in joined
    assert evidence.computed_fact_ids == set()


def test_missing_and_mistyped_settings_are_skipped():
    empty_facts, empty_notes, _ = _screen_text("BuildingRegressionPanel", {"n": 10, "cv_mape": 1})
    assert "IQR 금액 이상치 제외" not in empty_notes
    assert "표본 단계" not in empty_facts
    assert "적합 표본 10건" in empty_facts
    raw = _collective(
        n_excluded_missing="59",
        analysis={
            "conditions": {"exclude_outliers_iqr": "true", "outlier_iqr_multiplier": "3"},
            "sample_steps": {"label": "조회", "n": 1},
            "metrics": [{
                "role": "selection_validation",
                "validation": {"status": "not-a-status", "requested_folds": 4, "completed_folds": "3", "failures": ["bad"]},
            }],
        },
    )
    facts, notes, _ = _screen_text("BuildingRegressionPanel", raw)
    assert "IQR 금액 이상치 제외" not in notes
    assert "IQR 배수" not in facts
    assert "범주 결측으로 제외된 거래" not in facts
    assert "표본 단계" not in facts
    assert "탐색 검증 전체 CV-MAPE" not in notes
    assert "탐색 완료 폴드" not in facts
    assert "실패 폴드 사유" not in notes
    assert "탐색 요청 폴드 4개" in facts
    assert "적합 표본 100건" in facts


def test_one_bad_validation_field_keeps_the_other_settings():
    area = {"exclusive_area": {"min": 73, "max": 90}}
    steps = [{"label": "조회", "n": 42}]

    def payload(role, status):
        return {
            "predict_options": area,
            "analysis": {
                "sample_steps": steps,
                "metrics": [{
                    "role": role,
                    "validation": {
                        "status": status,
                        "requested_folds": 4,
                        "completed_folds": 4,
                        "failures": [{"fold": 1, "reason": "분할 실패", "transaction_id": "TX-1"}],
                    },
                }],
            },
        }

    for role, status, fold_line in (
        (["selection_validation"], "available", "요청 폴드 4개"),
        ("selection_validation", ["available"], "탐색 요청 폴드 4개"),
        ("selection_validation", {"code": "available"}, "탐색 요청 폴드 4개"),
    ):
        facts, notes, _ = _screen_text("BuildingRegressionPanel", payload(role, status))
        assert fold_line in facts
        assert "완료 폴드 4개" in facts
        assert "전용면적 적합 범위 최소 73㎡" in facts
        assert "표본 단계: 조회 42건" in facts
        assert "TX-1" not in facts and "TX-1" not in notes
        assert "검증 상태" not in notes


def test_commercial_response_omits_keys_it_does_not_have():
    raw = {
        "n": 40,
        "cv_mape": 9,
        "analysis": {
            "conditions": {"exclude_outliers_iqr": False, "outlier_iqr_multiplier": 1.5},
            "sample_steps": [{"label": "조회 조건에 맞는 입력 거래", "n": 50}],
            "metrics": [{"role": "selection_validation", "validation": {"status": "available", "requested_folds": 5, "completed_folds": 5, "failures": []}}],
        },
        "predict_options": {"gross_area": {"min": 10, "max": 80}},
    }
    facts, notes, _ = _screen_text("CommercialRegressionPanel", raw)
    assert "IQR 금액 이상치 제외: 끔" in notes
    assert "IQR 배수 1.5" in facts
    assert "탐색 검증 전체 CV-MAPE: 완료" in notes
    assert "표본 단계: 조회 조건에 맞는 입력 거래 50건" in facts
    assert "전용면적" not in facts
    assert "자동 제외 변수" not in notes
    assert "범주 결측" not in notes
    assert "범주 결측으로 제외된 거래" not in facts
    assert read_regression_settings(None).numbers == ()


def test_built_settings_match_the_snapshot_numbers():
    raw = {
        "response_scale": "log",
        "include_partial": False,
        "partial_tx_count": 7,
        "transaction_id": "TX-999",
        "analysis_scope": {
            "region_addrs": ["청주시 서원구"],
            "sample_filters": {"exclude_outliers_iqr": True, "outlier_iqr_multiplier": 1.5},
            "exclude_direct_trades": True,
            "direct_tx_excluded": 4,
        },
        "primary": {
            "n": 80,
            "r_squared": 0.5,
            "adj_r_squared": 0.48,
            "mape": 10,
            "cv_mape": 14,
            "f_p_value": 0.02,
            "confirm_cv_mape": 16.2,
            "scope_label": "서원구",
            "missing_treatment_label": "범주 결측 거래 3건 제외",
            "n_excluded_missing": 3,
            "dropped_design_columns": [{"name": "zone_미상", "reason": "all_zero", "detail": "용도지역 '미상' 거래가 최종 표본에 없어 제외"}],
            "predict_options": {"continuous": [{"name": "gross_area", "label": "연면적", "min": 20, "max": 400}], "zone_reference": "제2종일반주거"},
            "sample": {"funnel": [
                {"label": "조회 거래", "n": 120, "kind": "remain"},
                {"label": "숫자 결측 제외", "n": 30, "kind": "drop", "reasons": [{"code": "missing_age", "label": "연식 결측", "n": 30}]},
                {"label": "최종 표본", "n": 80, "kind": "remain"},
            ]},
            "residuals": {"influential": [{"transaction_id": "TX-999"}], "points": [{"x": 1}]},
            "analysis": {"metrics": [
                {"role": "selection_validation", "validation": {"status": "available", "requested_folds": 4, "completed_folds": 4, "failures": []}},
                {"role": "independent_confirmation", "validation": {"status": "unavailable", "requested_folds": 1, "completed_folds": 0, "failures": [{"reason": "마지막 연도 적합이 실패했습니다."}]}},
                {"role": "training", "validation": {"status": "available", "requested_folds": 1, "completed_folds": 1}},
            ]},
            "coefficients": [{"name": "gross_area", "estimate": 0.01, "p_value": 0.04}],
        },
        "comparisons": [{"scope_label": "청주시", "residuals": {"influential": [{"transaction_id": "TX-1"}]}}],
    }
    facts, notes, evidence = _screen_text("RegressionCard", raw, app="built")
    assert "적합 표본 80건" in facts
    assert "CV-MAPE 14%" in facts
    assert sum(1 for line in facts.splitlines() if line.startswith("CV-MAPE")) == 1
    assert "확인 CV-MAPE 16.20%" in facts
    assert "IQR 금액 이상치 제외: 켬" in notes
    assert "지분거래: 제외" in notes
    assert "지분거래 7건" in facts
    assert "직거래 제외: 켬" in notes
    assert "직거래 제외 4건" in facts
    assert "범주 결측으로 제외된 거래 3건" in facts
    assert "제외된 설계 열: 용도지역 '미상' 거래가 최종 표본에 없어 제외" in notes
    assert "zone_미상" not in facts and "zone_미상" not in notes
    assert "연면적 적합 범위 최소 20㎡" in facts
    assert "연면적 적합 범위 최대 400㎡" in facts
    assert "표본 단계: 조회 거래 120건" in facts
    assert "제외 사유: 연식 결측 30건" in facts
    assert "탐색 검증 전체 CV-MAPE: 완료" in notes
    assert "확인 검증 전체 CV-MAPE: 미제공" in notes
    assert "실패 폴드 사유: 마지막 연도 적합이 실패했습니다." in notes
    assert "학습 검증 상태" not in notes
    assert "용도지역 기준 범주 제2종일반주거" in notes
    assert "TX-999" not in facts and "TX-999" not in notes
    assert evidence.computed_fact_ids == set()
    context = AiContext(app="built", panel="RegressionCard", scope={"region_label": "서원구"}, facts=raw)
    snapshot = soft_facts_snapshot(
        AiDiagnosticPack(bundle_id="b", panel="RegressionCard", app="built"),
        scope_label="서원구",
        context=context,
    )
    for line in snapshot["regression_settings"]["facts"]:
        assert line in evidence.facts
    assert snapshot["regression_settings"]["notes"] == [note for note in evidence.notes if note in snapshot["regression_settings"]["notes"]]
    assert "IQR 배수 1.5" in snapshot["regression_settings"]["facts"]


def test_direct_trade_count_is_registered_only_when_exclusion_is_on():
    raw = {
        "include_partial": True,
        "partial_tx_count": 2,
        "analysis_scope": {"exclude_direct_trades": False, "direct_tx_excluded": 0},
        "primary": {"n": 10},
    }
    facts, notes, _ = _screen_text("RegressionCard", raw, app="built")
    assert "직거래 제외: 끔" in notes
    assert "직거래 제외 0건" not in facts
    assert not any(line.startswith("직거래 제외 ") and line.endswith("건") for line in facts.splitlines())
    assert "지분거래 2건" in facts
    on_facts, on_notes, _ = _screen_text(
        "RegressionCard",
        {"analysis_scope": {"exclude_direct_trades": True, "direct_tx_excluded": 4}, "primary": {"n": 10}},
        app="built",
    )
    assert "직거래 제외: 켬" in on_notes
    assert "직거래 제외 4건" in on_facts


def test_settings_knowledge_states_only_the_new_facts():
    for text in (COLLECTIVE_BUILDING_SETTINGS, COLLECTIVE_COMMERCIAL_SETTINGS, BUILT_REGRESSION_SETTINGS):
        for banned in ("먼저", "라고 말한다", "하지 않는다", "제시하라"):
            assert banned not in text
    building = product_knowledge_pack(app="collective", panel="BuildingRegressionPanel")
    commercial = product_knowledge_pack(app="collective", panel="CommercialRegressionPanel")
    built = product_knowledge_pack(app="built", panel="RegressionCard")
    scatter = product_knowledge_pack(app="built", panel="RegressionScatterCard")
    prediction = product_knowledge_pack(app="built", panel="PredictionCard")
    assert "전용면적 적합 범위 최소" in building
    assert "밖 단가 거래" in building and "집합은" not in COLLECTIVE_BUILDING_SETTINGS
    assert "밖 단가 거래" in commercial
    assert "자동 제외 변수" not in commercial
    assert "전용면적 적합 범위" not in commercial
    assert "집합" not in BUILT_REGRESSION_SETTINGS
    assert "밖 금액 거래" in built
    assert "'지분거래: 포함'" in built and "'직거래 제외: 켬'" in built and "'직거래 제외 N건'" in built
    assert "실패 폴드 사유'가 있으면" in building
    assert "요청한 폴드가 모두 완료되어야" in building
    assert "요청한 폴드가 모두 완료되어야" in commercial
    assert "일부 제공은 일부 연도를 마치지 못했지만" in built
    assert "요청한 폴드가 모두 완료되어야" not in built
    assert "직거래 유형을 이유로 거래를 빼지 않는다" in built
    assert "제외된 설계 열" in built and "제외된 설계 열" in scatter
    assert "제외된 설계 열" not in prediction
    assert "IQR 금액 이상치 제외" not in product_knowledge_pack(app="built", panel="")
