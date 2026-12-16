"""AI2 화면 근거·표본·검증의 회귀 시험."""

from decimal import Decimal
import json

import pytest

from app.ai2_screen.claims import claims_in

from app.ai2_screen.evidence import with_built_labels
from app.ai2_screen.log import redact
from app.ai2_screen.prompt import SYSTEM_PROMPT, build_messages, sanitize_context_for_model
from app.ai2_screen.rows import _finite, _sample, sanitize_row
from app.ai2_screen.built_regression import _scope_mismatches
from app.ai2_screen.schemas import Ai2RowLookup
from app.ai2_screen.verify import verify_answer


def test_system_prompt_keeps_the_approved_opening_and_negative_rules():
    assert SYSTEM_PROMPT.startswith("CH2 Macro의 관리자 전용 분석 보조입니다. 사용자는 감정평가사입니다.")
    assert "결정계수(R²)와 조정 결정계수(조정 R²)는 다른 지표입니다." in SYSTEM_PROMPT
    assert "행동" not in SYSTEM_PROMPT


def test_transaction_sanitizer_removes_identifiers_and_assigns_row_number():
    row = sanitize_row(
        {
            "id": 99,
            "addr1": "충청북도",
            "display_address": "삭제 대상",
            "transaction_hash": "secret",
            "buyer_type": "private",
            "asset_type": "commercial",
            "contract_year": 2024,
            "contract_month": 3,
            "price": 1000,
            "gross_area": 50,
        },
        7,
    )
    serialized = str(row)
    assert row["row_no"] == 7
    assert row["unit_price"] == 20.0
    assert row["partial_ownership"] == "아니오"
    assert all(value not in serialized for value in ("99", "삭제 대상", "secret", "private"))


def test_finite_accepts_decimal_and_numeric_text_but_not_bool_or_non_finite():
    assert _finite(Decimal("1234.5")) == 1234.5
    assert _finite("678.25") == 678.25
    assert _finite(12) == 12
    assert _finite(True) is None
    assert _finite("NaN") is None


def test_scope_mismatch_warns_when_query_differs_from_signed_screen_facts():
    context = type(
        "Context",
        (),
        {
            "facts": {
                "analysis_scope": {
                    "include_partial": False,
                    "exclude_direct_trades": False,
                    "sample_filters": {"exclude_outliers_iqr": False, "outlier_iqr_multiplier": 1.5},
                }
            }
        },
    )()
    messages = _scope_mismatches(
        context,
        {"include_partial": True, "exclude_direct_trades": True, "exclude_outliers_iqr": True, "outlier_iqr_multiplier": 3},
    )
    assert len(messages) == 4


def test_row_lookup_only_returns_answer_numbers_and_keeps_lot_out_of_prompt_rows():
    rows = {
            323: {"price": 52000, "lot_number": "12-3"},
            325: {"price": 63000, "lot_number": "45"},
            999: {"price": 100, "lot_number": "77"},
    }
    _, matched = verify_answer("323·325번과 999번을 확인하세요.", {}, rows=rows)
    assert matched == {323, 325, 999}
    assert Ai2RowLookup.model_validate(rows[323]).lot_number == "12-3"
    assert "lot_number" not in str(sanitize_row({"lot_number": "12-3", "price": 1}, 323))


def test_row_lookup_matches_date_amount_area_and_eok_without_false_matches():
    _, matched = verify_answer(
        "2021-12-03, 320,000만원(99.15㎡)과 "
        "2023-05-29 26억 5,000만원(2,260.65㎡)을 확인하세요. "
        "2024-01-01 999만원은 찾지 못합니다.", {}, rows={
            12: {"contract_date": "2021-12-03", "price": 320000, "gross_area": 99.15},
            13: {"contract_date": "2021-12-03", "price": 320001, "gross_area": 99.99},
            14: {"contract_date": "2023-05-29", "price": 265000, "gross_area": 2260.65},
            15: {"contract_date": "2023-05-29", "price": 265001, "gross_area": 100},
        },
    )
    assert matched == {12, 14}


def test_sample_is_fixed_and_capped():
    rows = [{"id": index, "price": index, "gross_area": 1} for index in range(2_100)]
    first, total = _sample(rows, "same-screen")
    second, second_total = _sample(rows, "same-screen")
    assert total == second_total == 2_100
    assert len(first) == len(second) == 2_000
    assert [row["id"] for row in first] == [row["id"] for row in second]


def test_prompt_order_is_screen_rows_images_question():
    messages = build_messages(
        context={"app": "built", "facts": {"primary": {"n": 1}}},
        rows=[{"row_no": 1, "price": 10, "features": {}}],
        total_rows=1,
        question="질문",
        images=[("image/png", b"\x89PNG\r\n\x1a\n")],
    )
    content = messages[1]["content"]
    assert content[0]["text"].startswith("현재 화면의 통계·회귀 결과")
    assert (
        "근거에 포함된 화면 자료: 기본 회귀 결과(지역 정보 미제공, 적합 1건), "
        "조건별 추정(기본: 없음, 상위지역: 없음), 같은 조회 조건의 거래 행(1/1건). "
        "포함되지 않음: 거래목록 집계·배분·유사물건. 모형 탐색: 실행 안 됨. "
        "쌍둥이: Twin1 실행 안 됨 · Twin2 실행 안 됨."
    ) in content[0]["text"].splitlines()
    assert content[1]["type"] == "image_url"
    assert content[2]["text"] == "사용자 질문:\n질문"


def test_model_context_sanitizer_removes_forbidden_fields_recursively():
    context = {
        "app": "built",
        "panel": "RegressionCard",
        "facts": {
            "primary": {"r_squared": 0.2},
            "display_address": "SECRET-ADDRESS",
            "nested": {"transaction_id": "SECRET-ID", "safe_number": 123},
            "unknown": "drop this",
        },
        "unexpected": "drop this too",
    }
    sanitized = sanitize_context_for_model(context)
    serialized = str(sanitized)
    assert "SECRET-ADDRESS" not in serialized
    assert "SECRET-ID" not in serialized
    assert "unknown" not in serialized
    assert "unexpected" not in serialized
    assert sanitized["facts"]["primary"]["r_squared"] == 0.2
    messages = build_messages(
        context=context,
        rows=[],
        total_rows=0,
        question="질문",
        images=[],
    )
    assert "SECRET-ADDRESS" not in str(messages)
    assert "SECRET-ID" not in str(messages)


def test_log_redaction_keeps_ordinary_text_but_removes_sensitive_assignments_and_lookup_values():
    raw = "거래 323번, 금액 320,000만원, transaction_id=SECRET-ID, 12-3번지"
    redacted = redact(raw, ("청주시 읍면동 12-3", "12-3"))
    assert "323번" in redacted
    assert "320,000만원" in redacted
    assert "SECRET-ID" not in redacted
    assert "12-3번지" not in redacted
    assert "청주시 읍면동 12-3" not in redact("청주시 읍면동 12-3", ("청주시 읍면동 12-3",))


def test_r_squared_label_mismatch_is_warning_without_rewriting():
    verification, _ = verify_answer(
        "조정 R²는 0.24833996입니다.",
        {"facts": {"primary": {"r_squared": 0.24833996, "adj_r_squared": 0.16577124}}},
    )
    assert verification.status == "warning"
    assert any(item.kind == "r_squared_label" for item in verification.items)


def test_adjusted_r_squared_spacing_is_not_misclassified():
    verification, _ = verify_answer(
        "조정R² 0.1658입니다.",
        {"facts": {"primary": {"r_squared": 0.24833996, "adj_r_squared": 0.1658}}},
    )
    assert verification.status == "pass"
    assert not any(item.kind == "r_squared_label" for item in verification.items)


def test_transaction_match_count_uses_date_and_amount_or_area_rows():
    answer = "2021-12-03 320,000만원(99.15㎡), 2023-05-29 26억 5,000만원을 확인합니다."
    lookup = {
        12: {"contract_date": "2021-12-03", "price": 320000, "gross_area": 99.15},
        14: {"contract_date": "2023-05-29", "price": 265000, "gross_area": 2260.65},
        15: {"contract_date": "2023-05-29", "price": 100, "gross_area": 100},
    }
    verification, matched = verify_answer(answer, {"facts": {}}, rows=lookup)
    assert verification.transaction_matches == 2
    assert matched == {12, 14}
    assert "2021" not in verification.unsupported_numbers
    assert "320,000" not in verification.unsupported_numbers


def test_transaction_claims_are_matched_number_by_number_with_mixed_units():
    answer = "2025-05-29 265억, 2,260.65㎡, 그리고 99,999만원을 함께 확인합니다."
    lookup = {312: {"contract_date": "2025-05-29", "price": 2650000, "gross_area": 2260.65, "land_area": 9545}}
    verification, matched = verify_answer(answer, {"facts": {}}, rows=lookup)
    assert matched == {312}
    assert verification.transaction_matches == 1
    assert [item.value for item in verification.items if item.kind == "row_mismatch"] == ["99,999만원"]


@pytest.mark.parametrize(("text", "kind", "value"), [
    ("35억 6,364만원", "price", 356364),
    ("9억 183만원", "price", 90183),
    ("3억", "price", 30000),
    ("1,892만원/㎡", "unit_price", 1892),
    ("약 215만원", "price", 215),
    ("1,820만원", "price", 1820),
    ("2.5억 원", "price", 25000),
    ("1억 2,345만 원", "price", 12345),
    ("㎡당 약 215만원", "unit_price", 215),
    ("214.81만원 / m²", "unit_price", 214.81),
    ("0만원", "price", 0),
    ("-3억 2,000만원", "price", -32000),
])
def test_korean_money_is_a_single_claim(text, kind, value):
    (claim,) = claims_in(text)
    assert claim.kind == kind
    assert claim.value == value


def test_displayed_precision_and_date_plus_unit_price():
    rows = {
        40: {"contract_date": "2024-05-23", "price": 356364, "unit_price_gross": 214.81},
        20: {"contract_date": "2025-05-23", "price": 1396420, "unit_price_gross": 1891.93},
        21: {"contract_date": "2025-05-23", "unit_price_gross": 1521.02},
    }
    answer = "2024-05-23 215만원/㎡, 2025-05-23 1,892만원/㎡."
    verification, matched = verify_answer(answer, {}, rows=rows)
    assert matched == {20, 40}
    assert verification.transaction_matches == 2
    assert [span.kind for span in verification.number_spans] == ["row_match", "row_match"]


def test_today_four_wrong_prices_in_original_answer():
    answer = (
        "- **업무시설**: 2024-05-23 거래는 1,658.95㎡, 연식 51년, 3억 5,636만원(㎡당 약 215만원)입니다. "
        "2026-04-22 거래는 1,146㎡, 연식 41년, 9억 183만원(㎡당 약 787만원)으로, 연면적은 같은 규모대지만 총액과 단가가 크게 다릅니다.\\n"
        "- **제1종 근린생활시설**: 2025-05-23 거래는 738.12㎡, 연식 25년, 13억 9,642만원(㎡당 약 1,892만원)입니다. "
        "2022-12-13 거래는 1,517.37㎡, 연식 29년, 6억 5,200만원(㎡당 약 430만원)으로, 연식은 비슷하지만 규모와 단가 차이가 큽니다."
    )
    rows = {
        40: {"contract_date": "2024-05-23", "price": 356364, "gross_area": 1658.95, "unit_price_gross": 214.81, "building_age": 51},
        5: {"contract_date": "2026-04-22", "price": 901830, "gross_area": 1146, "unit_price_gross": 786.937173, "building_age": 41},
        21: {"contract_date": "2025-05-23", "price": 1396421, "gross_area": 738.12, "unit_price_gross": 1891.861757, "building_age": 25},
        51: {"contract_date": "2022-12-13", "price": 652000, "gross_area": 1517.37, "unit_price_gross": 429.690847, "building_age": 29},
    }
    verification, matched = verify_answer(answer, {}, rows=rows)
    assert matched == set(rows)
    mismatches = [item for item in verification.items if item.kind == "row_mismatch"]
    assert [item.value for item in mismatches] == ["3억 5,636만원", "9억 183만원", "13억 9,642만원", "6억 5,200만원"]
    assert mismatches[0].row_values == {"40": {"price": 356364}}
    assert sum(span.kind == "row_mismatch" for span in verification.number_spans) == 4


def test_explicit_row_takes_precedence_and_spans_use_utf16():
    answer = "📊 40번 거래 3억 5,636만원, 998.47㎡"
    rows = {40: {"price": 356364, "gross_area": 100}, 41: {"price": 35636}}
    verification, matched = verify_answer(answer, {"facts": {"primary": {"n": 35636}}}, rows=rows)
    assert matched == {40}
    assert len(verification.number_spans) == 2
    assert verification.number_spans[0].start == answer.index("3억") + 1
    assert all(span.kind == "row_mismatch" for span in verification.number_spans)


def test_korean_date_or_row_anchor_prevents_a_wrong_price_from_matching_another_row():
    rows = {
        40: {"contract_date": "2024-05-23", "price": 356364},
        41: {"contract_date": "2024-06-21", "price": 35636},
    }
    for answer in ("2024년 5월 23일 3억 5,636만원", "행 40 · 3억 5,636만원", "#40 3억 5,636만원"):
        verification, linked = verify_answer(answer, {}, rows=rows)
        assert linked == {40}
        assert [span.kind for span in verification.number_spans] == ["row_mismatch"]


def test_multiple_trades_on_a_single_date_can_have_different_area_values():
    rows = {
        37: {"contract_date": "2024-06-12", "gross_area": 227.55, "land_area": 260},
        38: {"contract_date": "2024-06-12", "gross_area": 63, "land_area": 260},
    }
    answer = "2024년 6월 12일 거래 2건은 대지면적 260㎡가 같지만, 연면적은 227.55㎡와 63㎡입니다."
    verification, linked = verify_answer(answer, {}, rows=rows)
    assert linked == {37, 38}
    assert not any(item.kind == "row_mismatch" for item in verification.items)


def _route_app():
    from fastapi import FastAPI

    from app.ai2_screen.router import router

    app = FastAPI()
    app.include_router(router, prefix="/api")
    return app


def test_status_is_closed_when_feature_gate_is_off(monkeypatch):
    from app.admin_auth import require_admin_access
    from fastapi.testclient import TestClient

    app = _route_app()
    app.dependency_overrides[require_admin_access] = lambda: None
    monkeypatch.setenv("FEATURE_AI2_SCREEN", "off")
    assert TestClient(app).get("/api/lab/ai2/status").status_code == 403


def test_status_rejects_anonymous_and_allows_qa_admin(monkeypatch):
    from app.config import settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    app = _route_app()
    client = TestClient(app)
    assert client.get("/api/lab/ai2/status").status_code == 401
    monkeypatch.setattr(settings, "qa_audit_token", "test-ai2-token")
    assert client.get(
        "/api/lab/ai2/status",
        headers={"X-Qa-Audit-Token": "test-ai2-token"},
    ).status_code == 200


def test_status_rejects_general_member(monkeypatch):
    import app.admin_auth as admin_auth
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(admin_auth, "caller_role", lambda _request: "member")
    assert TestClient(_route_app()).get("/api/lab/ai2/status").status_code == 403


def test_non_admin_ask_does_not_call_model(monkeypatch):
    import app.ai2_screen.router as ai2_router
    from fastapi.testclient import TestClient

    calls = []
    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(ai2_router, "call", lambda **_: calls.append(True))
    client = TestClient(_route_app())
    response = client.post(
        "/api/lab/ai2/ask",
        data={"question": "질문", "context_json": "{}", "query_scope_json": "{}"},
    )
    assert response.status_code == 401
    assert calls == []


@pytest.mark.parametrize(("scale", "target", "area"), [
    ("linear", "원값(만원)", "원값(㎡)"),
    ("log", "자연로그(만원 원값)", "원값(㎡)"),
    ("loglog", "자연로그(만원 원값)", "자연로그(㎡ 원값)"),
])
def test_model_evidence_reports_transforms_for_displayed_regression(scale, target, area):
    context = {"facts": {"primary": {"coefficients": [
        {"name": "const"}, {"name": "gross_area"}, {"name": "assessed_land_price"}, {"name": "zone_sample"},
    ]}}}
    enriched = with_built_labels(context, {"regression": {"response_scale": scale}})
    messages = build_messages(context=enriched, rows=[sanitize_row({}, 1)], total_rows=1, question="질문", images=[])
    text = messages[1]["content"][0]["text"]
    facts = json.loads(text.splitlines()[1])["facts"]
    assert facts["regression_transforms"] == {
        "종속변수 거래금액": target,
        "연면적": area,
        "개별공시지가": "자연로그(원/㎡ 원값)",
        "용도지역": "기준 범주 대비 더미",
    }
    assert "대지면적" not in facts["regression_transforms"]
    assert "assessed_land_price(원/㎡)" in text


def test_missing_or_unfitted_model_does_not_invent_transforms():
    context = {"facts": {"primary": {"coefficients": []}}}
    enriched = with_built_labels(context, {"regression": {"response_scale": "loglog"}})
    assert "regression_transforms" not in enriched["facts"]


def test_list_markers_are_ignored_and_original_answer_offsets_are_retained():
    answer = "📊 분석\n1. 금액 356,364만원\n2) 3.5 확인\n**3. 근거 없는 값** 991"
    verification, _ = verify_answer(answer, {"facts": {"primary": {"coefficients": [{"estimate": 3.5}]}}}, rows={40: {"price": 356364}})
    assert verification.unsupported_numbers == ["991"]
    assert len(verification.number_spans) == 3
    assert verification.number_spans[0].start == answer.index("356,364") + 1


def test_row_and_quantity_ranges_match_only_supported_endpoints():
    rows = {
        3: {"gross_area": 60.1, "price": 30000, "contract_date": "2021-05-01"},
        7: {"gross_area": 70.1, "price": 40000, "contract_date": "2026-04-01"},
    }
    verification, matched = verify_answer("3번부터 7번까지 면적 60~70㎡, 금액 3~4억입니다.\n2021년부터 2026년까지", {}, rows=rows)
    assert matched == {3, 7}
    assert verification.unsupported_numbers == []
    assert all(span.kind == "row_match" for span in verification.number_spans)
    partial, _ = verify_answer("60~77㎡", {}, rows=rows)
    assert partial.unsupported_numbers == ["77㎡"]


def test_contract_year_endpoints_can_match_the_query_period():
    context = {"scope": {"period": {"contract_year_from": 2021, "as_of_month": "2026-10"}}}
    verification, _ = verify_answer("2021~2026년", context)
    assert [span.kind for span in verification.number_spans] == ["evidence_match", "evidence_match"]


def test_list_marker_does_not_replace_explicit_row_anchor_in_price_mismatch():
    answer = "1. 40번 거래 3억 5,636만원"
    rows = {40: {"price": 356364}, 41: {"price": 35636}}
    verification, matched = verify_answer(answer, {}, rows=rows)
    assert matched == {40}
    assert [span.kind for span in verification.number_spans] == ["row_mismatch"]
    assert verification.items[0].row_values == {"40": {"price": 356364}}


@pytest.mark.parametrize("minus", ["-", "−", "–"])
@pytest.mark.parametrize(
    ("estimate", "display"),
    [(-904.31, "904만원/년"), (-72898.12, "72,898만원"), (-72898.12, "7억 2,898만원"),
     (-72898.12, "72,898.12"), (-0.28798, "0.288"), (-0.004, "0.004")],
)
def test_negative_coefficient_keeps_sign_units_and_display_precision(minus, estimate, display):
    context = {"facts": {"primary": {"coefficients": [{"estimate": estimate}]}}}
    answer = f"📊 계수는 **{minus}{display}**입니다."
    verification, _ = verify_answer(answer, context)
    assert verification.status == "pass"
    (span,) = verification.number_spans
    assert span.kind == "evidence_match"
    raw = f"{minus}{display.removesuffix('/년')}"
    assert answer.encode("utf-16-le")[2 * span.start:2 * span.end].decode("utf-16-le") == raw


@pytest.mark.parametrize("minus", ["-", "−", "–"])
def test_signed_numeric_evidence_and_opposite_sign_are_distinguished(minus):
    context = {"facts": {"primary": {"coefficients": [{"estimate": f"{minus}0.288"}]}}}
    verification, _ = verify_answer("계수는 − 0.288입니다. 0.288은 다른 값입니다.", context)
    assert [span.kind for span in verification.number_spans] == ["evidence_match", "unsupported"]

    # Zero is allowed only when it is within the displayed precision.
    verification, _ = verify_answer(
        "계수는 0.0입니다.", {"facts": {"primary": {"coefficients": [{"estimate": -0.055}]}}}
    )
    assert verification.unsupported_numbers == ["0.0"]
    verification, _ = verify_answer(
        "계수는 0.000입니다.", {"facts": {"primary": {"coefficients": [{"estimate": -0.0001}]}}}
    )
    assert verification.status == "pass"


@pytest.mark.parametrize("minus", ["-", "−", "–"])
def test_negative_coefficient_at_one_tenth_magnitude_does_not_match(minus):
    verification, _ = verify_answer(
        f"계수는 {minus}7,290만원입니다.", {"facts": {"primary": {"coefficients": [{"estimate": -72898.12}]}}}
    )
    assert verification.unsupported_numbers == [f"{minus}7,290만원"]


def test_verifies_model_visible_warning_numbers_without_adding_other_text_or_units():
    context = {"facts": {"primary": {
        "warning": "분석 제공 기준(30건, 계수당 5건)에 못 미쳐 참고용",
        "missing_treatment_label": "99건",
    }}}
    messages = build_messages(context=context, rows=[], total_rows=0, question="경고?", images=[])
    assert context["facts"]["primary"]["warning"] in messages[1]["content"][0]["text"]
    verification, _ = verify_answer("기준은 30건과 계수당 5건. 5만원과 99건.", context)
    assert [span.kind for span in verification.number_spans] == [
        "evidence_match", "evidence_match", "unsupported", "unsupported",
    ]


@pytest.mark.parametrize("separator", ["{,}", r"\,", r"\;", r"\!"])
def test_math_number_uses_original_utf16_offsets(separator):
    amount = f"-1{separator}055{separator}648.79"
    answer = rf"📈 \[\widehat{{\text{{거래금액}}}} = {amount}\]"
    context = {"facts": {"primary": {"coefficients": [{"estimate": -1055648.79}]}}}
    verification, _ = verify_answer(answer, context)
    assert verification.status == "pass"
    (span,) = verification.number_spans
    assert span.kind == "evidence_match"
    assert answer.encode("utf-16-le")[span.start * 2:span.end * 2].decode("utf-16-le") == amount


def test_math_numbers_reject_opposite_sign_and_tenth_magnitude():
    context = {"facts": {"primary": {"coefficients": [{"estimate": -1055648.79}], "r_squared": .818}}}
    verification, _ = verify_answer(
        r"\(1{,}055{,}648.79\) 또는 \(−105{,}564.88만원\). \(R^{2}=0.818\)", context,
    )
    assert verification.unsupported_numbers == ["1{,}055{,}648.79", "−105{,}564.88만원"]
    assert [span.kind for span in verification.number_spans] == ["unsupported", "unsupported", "evidence_match"]


def test_model_evidence_reports_used_dummy_references_without_leaking_road_names():
    context = with_built_labels(
        {"facts": {"primary": {
            "coefficients": [
                {"name": "road_25m이상"}, {"name": "zone_일반상업"}, {"name": "use_업무"},
                {"name": "struct_철골"}, {"name": "loc_미아동"},
            ],
            "predict_options": {
                "road_width_reference": "8m이상", "road_name": "도로명 비공개",
                "zone_reference": "제3종일반주거", "building_use_reference": "제1종근린생활",
                "structure_reference": "철근콘크리트", "asset_type_reference": "commercial",
                "region_reference": None,
            },
        }}}, {},
    )
    model_text = build_messages(context=context, rows=[], total_rows=0, question="수식?", images=[])[1]["content"][0]["text"]
    assert (
        '회귀 범주형 기준 범주: {"도로조건": "8m이상", "용도지역": "제3종일반주거", '
        '"건축물용도": "제1종근린생활", "구조": "철근콘크리트"}'
    ) in model_text.splitlines()
    assert "도로명 비공개" not in model_text
    assert '"유형"' not in model_text
    assert 'AI2 실행 조건: 계산·코드 실행 도구 없음(회귀 재실행 불가). 근거의 회귀 수치는 서버가 계산한 값.' in model_text


def test_numeric_row_match_without_date_or_row_number_is_not_a_comparison_row():
    verification, rows = verify_answer("금액은 356,364만원입니다.", {}, rows={40: {"price": 356364}})
    assert verification.transaction_matches == 1
    assert rows == set()


def test_screen_sections_are_projected_and_numeric_verification_uses_filtered_facts():
    context = {"scope": {"region_label": "조사동"}, "facts": {
        "primary": {"n": 41, "residuals": {"bias_pct": 873144.78}},
        "screen_regression_stale": True,
        "screen_residuals": {
            "n": 41, "bias_pct": 0.1234, "mean_bias_pct": 0.9832,
            "points": [{"x": 724531.19, "y": 456.12}],
            "scale_bins": [{"label": "1분위", "n": 8, "fitted_median": 32.8717}],
            "groups": [{"key": "region", "label": "REGION-AXIS", "groups": [{"label": "PRIVATE-VILLAGE", "n": 16}]}],
            "influential": [{"rank": 999, "transaction_id": 112233, "label": "PRIVATE-STREET", "price": 114.23,
                             "cooks_d": 0.3481, "gross_area": 153, "land_area": 99.1}],
        },
        "screen_upper_refits": [{"scope_label": "조사구", "n": 191, "r_squared": 0.90231,
                                  "top_errors": [{"price": 998877.66}], "coefficients": [{"estimate": -0.41}]}],
        "screen_predictions": {
            "basic": {"model_signature": "VERIFY-ONE", "verified_model_signature": "VERIFY-ONE",
                      "scope_label": "조사동", "n": 41, "y_hat": 13487, "ci_lower": 8442, "interval_percent": 80},
            "upper": {"model_signature": "VERIFY-TWO", "verified_model_signature": "WRONG",
                      "scope_label": "조사구", "n": 191, "y_hat": 78231},
        },
    }}
    model = sanitize_context_for_model(context)["facts"]
    assert model["screen_residuals"]["influential"] == [
        {"rank": 1, "price": 114.23, "cooks_d": 0.3481, "gross_area": 153, "land_area": 99.1},
    ]
    assert model["screen_residuals"]["groups"] == [
        {"key": "region", "label": "지역별 오차(비식별)", "groups": [{"label": "집단 1", "n": 16}]},
    ]
    assert "points" not in model["screen_residuals"]
    assert "residuals" not in model["primary"]
    assert model["screen_upper_refits"][0]["r_squared"] == 0.90231
    assert "top_errors" not in model["screen_upper_refits"][0]
    assert list(model["screen_predictions"]) == ["basic"]
    assert "model_signature" not in model["screen_predictions"]["basic"]
    messages = build_messages(context=context, rows=[], total_rows=0, question="질문", images=[])
    text = messages[1]["content"][0]["text"]
    assert "조건별 추정(기본: 있음, 상위지역: 없음), 상위지역 재적합(1개 단위)" in text
    assert "화면 회귀 상태: 왼쪽 조회 조건이 바뀌었으며" in text
    for hidden in ("PRIVATE", "VERIFY-", "112233", "873144.78", "724531.19", "998877.66", "78231"):
        assert hidden not in text
    result, _ = verify_answer(
        "중앙값 0.1234, 상위 R² 0.90231, 추정 13,487만원, 80%. 724531.19, 998877.66, 78231.", context,
    )
    assert result.unsupported_numbers == ["724531.19", "998877.66", "78231"]


def test_closed_upper_and_hidden_prediction_do_not_publish_hidden_numbers():
    context = {"facts": {"screen_predictions": {
        "basic": {"model_signature": "x", "verified_model_signature": "x", "hidden": True, "y_hat": 13547,
                  "pi_lower": 7500, "unit_estimates": {"values": [{"value": 44}]}},
        "upper": {"model_signature": "y", "verified_model_signature": "y", "y_hat": 81732},
    }}}
    safe = sanitize_context_for_model(context)["facts"]["screen_predictions"]
    assert safe == {"basic": {"hidden": True}}
    result, _ = verify_answer("13547와 81732.", context)
    assert result.unsupported_numbers == ["13547", "81732"]


@pytest.mark.parametrize("formula", [
    "- 88.5438 × I(조건)",
    r"\[ - 88.5438 \]",
    "$$\n- 88.5438\n$$",
    r"\(Y = - 88.5438\)",
    r"\[Y ={}& - 88.5438\]",
])
def test_spaced_minus_in_formula_counts_as_negative_with_original_span(formula):
    context = {"facts": {"primary": {"coefficients": [{"estimate": -88.5438}]}}}
    answer = "📊\n" + formula
    v, _ = verify_answer(answer, context)
    (span,) = v.number_spans
    assert span.kind == "evidence_match"
    assert answer.encode("utf-16-le")[2*span.start:2*span.end].decode("utf-16-le") == "- 88.5438"


@pytest.mark.parametrize("minus", ["-", "−", "–"])
def test_list_and_subtraction_operands_stay_positive(minus):
    context = {"facts": {"primary": {"coefficients": [
        {"estimate": 88.5}, {"estimate": 7000}, {"estimate": 5000},
    ]}}}
    v, _ = verify_answer(f"- 연면적 88.5㎡\n계산: 7,000 {minus} 5,000", context)
    assert v.status == "pass"
    assert v.checked_numbers == 3


def test_spaced_negative_keeps_opposite_sign_and_tenth_magnitude_unsupported():
    context = {"facts": {"primary": {"coefficients": [{"estimate": -72898.12}]}}}
    v, _ = verify_answer("Y = 72,898만원 및 X = - 7,290만원", context)
    assert v.unsupported_numbers == ["72,898만원", "- 7,290만원"]


def test_only_full_known_category_labels_skip_numeric_verification():
    context = {"facts": {"regression_category_labels": {"도로조건": ["12m미만", "8m미만", "25m이상", "7"]}}}
    answer = r"\(I(\text{도로조건=12m미만})\), 8m 미만은, 25m 이상이며, 99m미만, 112m미만, 일반 숫자 7."
    v, _ = verify_answer(answer, context)
    assert v.unsupported_numbers == ["99", "112", "7"]


def test_model_lookup_uses_csv_numbers_and_excludes_admin_lookup_fields():
    from app.ai2_screen.rows import model_row_lookup
    rows = [{"row_no": 1, "period": "2023-01-01", "price": 80, "area_sqm": 20,
             "features": {"building_age": 17}, "unit_price": 4, "lot_number": 129}]
    lookup = model_row_lookup(rows)
    assert lookup[1]["unit_price_gross"] == 4
    assert lookup[1]["gross_area"] == 20
    assert lookup[1]["building_age"] == 17
    assert "lot_number" not in lookup[1]


@pytest.mark.parametrize("join", ["~", " ~ ", "–", " – ", "부터 "])
def test_money_range_inherits_won_only_for_explicit_range_first_endpoint(join):
    raw = f"27억 2,600만{join}39억 9,413만원"
    first, second = claims_in(raw)
    assert first.raw == "27억 2,600만"
    assert second.raw == "39억 9,413만원"
    assert (first.value, second.value) == (272600, 399413)
    context = {"facts": {"screen_upper_refits": [{"n": 192, "coefficients": [
        {"estimate": 272600.2}, {"estimate": 399413}, {"estimate": 341625}, {"estimate": 448224},
    ]}]}}
    verification, _ = verify_answer(f"{raw}; 34억 1,625만 ~ 44억 8,224만원.", context)
    assert verification.status == "pass"
    assert verification.checked_numbers == 4


def test_money_range_keeps_wrong_magnitude_and_sign_out_of_evidence():
    context = {"facts": {"primary": {"coefficients": [{"estimate": 272600}, {"estimate": 399413}]}}}
    verification, _ = verify_answer("-27억 2,600만–39억 9,413만원, 2억 7,260만부터 39억 9,413만원.", context)
    assert verification.unsupported_numbers == ["-27억 2,600만", "2억 7,260만"]
    (bare,) = claims_in("2,600만")
    assert bare.raw == "2,600"
    assert bare.kind == "number"


def test_explore_projection_filters_identifier_numbers_and_takes_only_current_prediction():
    context = {"scope": {"region_codes": ["1234567890"], "region_label": "조사동"}, "facts": {
        "screen_local_explore": {
            "sample": {"region": "조사동", "selection_n": 86, "fit_n": 86, "region_addrs": ["SECRET"]},
            "predictive": [{"rank": 1, "search_cv_mape": 31.5432, "candidate_id": 175555.34}],
            "explanatory": [{"rank": 1, "aic": 240.84, "model_signature": "SECRET"}],
            "selected": {"mode": "예측형", "rank": 1, "coefficients": [{"estimate": -8.392, "transaction_id": 929999}]},
        },
        "screen_twin_explore": {
            "twin1_ran": True, "twin2_ran": False, "selection_changed": True,
            "candidates": [{"region": "시험동", "rank": 1, "similarity": .9821, "region_code": "1234567890",
                            "detail_scores": {"ignore": 156789.54}}],
            "twin1": {"n": 218, "region_count": 3, "adj_r_squared": .9176},
            "twin2": {"n": 890001},
            "comparison": [{"title": "Twin1", "n": 218}, {"title": "Twin2", "n": 890001}],
        },
        "screen_upper_refits": [{"n": 191, "scope_label": "조사구",
                                  "reference_categories": {"도로조건": "23m미만", "road_name": "SECRET"},
                                  "category_labels": {"도로조건": ["23m미만"]}}],
        "screen_predictions": {
            "candidate": {"model_signature": "SECRET-X", "verified_model_signature": "SECRET-X",
                          "model_label": "예측형 1위", "y_hat": 456789, "n": 86},
            "twin1": {"model_signature": "SECRET-Y", "verified_model_signature": "SECRET-Y", "y_hat": 728880},
            "twin2": {"model_signature": "SECRET-Y", "verified_model_signature": "OTHER", "y_hat": 728881},
        },
    }}
    messages = build_messages(context=context,rows=[],total_rows=0,question="질문",images=[])
    text = messages[1]["content"][0]["text"]
    assert "모형 탐색: 포함(예측형 1·설명형 1 후보, 탐색 표본 조사동 86건)" in text
    assert "Twin1 포함(적합 218건, 지역 3곳) · Twin2 실행 안 됨" in text
    assert "현재 체크 지역과 마지막 Twin1 실행 요청의 체크 지역이 다름" in text
    assert '"reference_categories":{"도로조건":"23m미만"}' in text
    for private in ("SECRET", "candidate_id", "detail_scores", "1234567890", "890001", "728880", "728881"):
        assert private not in text
    verification, _ = verify_answer("31.5432%, 218건, 456,789만원, 23m미만, 175555.34, 156789.54, 728880.", context)
    assert verification.unsupported_numbers == ["175555.34", "156789.54", "728880"]


def test_unrun_twins_and_wrong_prediction_signature_are_not_published():
    context = {"facts": {
        "screen_local_explore": {"sample": {"selection_n": 86}, "predictive": [{"rank": 1}], "selected": {"rank": 1}},
        "screen_twin_explore": {"twin1_ran": False, "twin2_ran": False, "twin1": {"n": 818181},
                               "selection_changed": True, "candidates": [{"region":"예시동","rank":1}]},
        "screen_predictions": {"candidate": {"model_signature": "x", "verified_model_signature": "y", "y_hat": 881002}},
    }}
    safe = sanitize_context_for_model(context)["facts"]
    assert "screen_predictions" not in safe
    assert "twin1" not in safe["screen_twin_explore"]
    assert safe["screen_twin_explore"]["selection_changed"] is False


def test_twin_comparison_basis_and_basic_regression_relation_survive_projection():
    relation = {
        "fit_n": 86,
        "basis": "기본 회귀 자체 표본의 연도별 검증",
        "comparison_relation": "Local은 검사 풀과 공통인 평가 거래로 재채점",
        "transaction_id": 888888,
    }
    context = {"facts": {
        "screen_local_explore": {
            "sample": {"fit_n": 86}, "predictive": [{"rank": 1}], "basic_regression_validation": relation,
        },
        "screen_twin_explore": {
            "twin1_ran": True,
            "comparison": [{"title": "Local", "model_label": "모형 탐색 예측형 1위", "confirm": 22.75}],
            "comparison_scope": {"local_cv_basis": "Twin1 검사 풀 공통 거래", "common_confirm_eval_n": 8},
            "basic_regression_validation": relation,
        },
    }}
    facts = sanitize_context_for_model(context)["facts"]
    twins = facts["screen_twin_explore"]
    assert twins["comparison"][0]["model_label"] == "모형 탐색 예측형 1위"
    assert twins["comparison_scope"] == {"local_cv_basis": "Twin1 검사 풀 공통 거래", "common_confirm_eval_n": 8}
    safe_relation = {key: value for key, value in relation.items() if key != "transaction_id"}
    assert twins["basic_regression_validation"] == facts["screen_local_explore"]["basic_regression_validation"] == safe_relation
    verification, _ = verify_answer("공통 확인 평가 거래 8건, 확인 CV 22.75%, 888888.", context)
    assert verification.unsupported_numbers == ["888888"]


def _v1_entry(signature, y_hat, ci_lower, ci_upper, pi_lower, pi_upper):
    return {"model_signature": signature, "verified_model_signature": signature, "y_hat": y_hat,
            "ci_lower": ci_lower, "ci_upper": ci_upper, "pi_lower": pi_lower, "pi_upper": pi_upper, "interval_percent": 80}


_V1_PREDICTIONS = {"facts": {
    "regression_category_labels": {"도로조건": ["25m이상"]},
    "screen_upper_refits": [{"scope_label": "강북구", "n": 163,
                             "coefficients": [{"name": "road_25m이상", "estimate": 22769.208778581604}]}],
    "screen_predictions": {
        "basic": _v1_entry("a", 351761, 297863, 405659, 247233, 456289),
        "upper": _v1_entry("b", 390671, 361431, 419910, 304397, 476944),
    },
}}


def _marked(answer, verification, kind):
    raw = answer.encode("utf-16-le")
    return [raw[s.start * 2:s.end * 2].decode("utf-16-le") for s in verification.number_spans if s.kind == kind]


def test_en_dash_range_end_is_read_whole_and_computed_values_stay_unsupported():
    answer = (
        "| 구분 | 미아동 읍면동 | 강북구 시군구 |\n|---|---:|---:|\n"
        "| 80% 신뢰구간 | 297,863–405,659 | 361,431–419,910 |\n"
        "| 80% 예측구간 | 247,233–456,289 | 304,397–476,944 |\n"
        "강북구 추정치가 **38,910만원(약 3.9억원) 높습니다**.\n"
        "| 도로조건: 25m 이상 | 기준 대비 +22,770만원 |"
    )
    verification, _ = verify_answer(answer, _V1_PREDICTIONS)
    assert verification.unsupported_numbers == ["38,910만원", "3.9억원", "22,770만원"]
    matched = _marked(answer, verification, "evidence_match")
    for value in ("405,659", "456,289", "419,910", "476,944"):
        assert value in matched


def test_en_dash_range_end_is_not_matched_by_its_last_digit_group():
    verification, _ = verify_answer("304,397–476,944", {"facts": {"primary": {"coefficients": [
        {"estimate": 304397}, {"estimate": 944},
    ]}}})
    assert verification.unsupported_numbers == ["476,944"]


@pytest.mark.parametrize("answer", [
    "18.4% 감소했습니다.", "**18.4%** 하락", "18.4% 낮습니다.", "18.4% 정도 낮은 수준", "감소율은 약 18.4%입니다.",
])
def test_percent_with_decrease_word_does_not_match_negative_evidence(answer):
    verification, _ = verify_answer(answer, {"facts": {"primary": {"coefficients": [{"estimate": -18.4}]}}})
    assert verification.unsupported_numbers == ["18.4%"]


@pytest.mark.parametrize("answer", [
    "18.4% 증가했습니다.", "18.4% 높습니다.", "18.4%입니다.", "18.4%p 낮습니다.",
    "감소했지만 18.4%입니다.", "18.9% 감소했습니다.",
])
def test_percent_without_matching_decrease_word_does_not_match_negative_evidence(answer):
    verification, _ = verify_answer(answer, {"facts": {"primary": {"coefficients": [{"estimate": -18.4}]}}})
    assert len(verification.unsupported_numbers) == 1


@pytest.mark.parametrize("formula", [
    "오차% = (실제 − 예측) ÷ 실제 × 100",
    "(실제 − 예측) / 예측 × 100",
    r"$\frac{\text{실제}-\text{예측}}{\text{실제}} \times 100$",
])
def test_residual_definition_constant_is_checked(formula):
    verification, _ = verify_answer(formula, {"facts": {"primary": {"n": 75}}})
    assert verification.unsupported_numbers == ["100"]


@pytest.mark.parametrize("answer", [
    "실제와 예측의 차이는 100입니다.",
    "(실제 − 예측) × 100만원",
    "(실제 − 예측) ÷ 실제 × 1,000",
    "(실제 − 예측) ÷ 실제 = 100",
    "면적 × 100",
])
def test_other_hundreds_are_still_checked(answer):
    verification, _ = verify_answer(answer, {"facts": {"primary": {"n": 75}}})
    assert len(verification.unsupported_numbers) == 1


def _read(text):
    return [(claim.value, claim.kind) for claim in claims_in(text)]


@pytest.mark.parametrize("dash,sign", [("-", -1), ("−", -1), ("–", 1), ("—", 1), ("~", 1)])
@pytest.mark.parametrize("left,right", [("297,863", "405,659"), ("390,671", "351,761"), ("1,000", "2,000")])
def test_number_after_attached_dash_is_read_whole(dash, sign, left, right):
    first, second = (float(value.replace(",", "")) for value in (left, right))
    assert _read(f"{left}{dash}{right}") == [(first, "number"), (sign * second, "number")]


@pytest.mark.parametrize("text,expected", [
    ("25.7%-32.4%", [(25.7, "number"), (-32.4, "number")]),
    ("25.7%–32.4%", [(25.7, "number"), (32.4, "number")]),
    ("25.7%−32.4%", [(25.7, "number"), (-32.4, "number")]),
    ("405,659만원-476,944만원", [(405659, "price"), (-476944, "price")]),
    ("3억원-5억원", [(30000, "price"), (-50000, "price")]),
    ("100㎡-200㎡", [(100, "area"), (-200, "area")]),
    ("5건-10건", [(5, "count"), (-10, "count")]),
    ("2022-2025", [(2022, "number")]),
    ("2022–2025", [(2022, "number"), (2025, "number")]),
    ("2022년-2025년", [(2022, "year"), (-2025, "number")]),
    ("2022-2025년", [(2022, "number"), (2025, "year")]),
    ("1-3위", [(1, "number")]),
    ("1위-3위", [(1, "number"), (-3, "number")]),
    ("약405,659", [(405659, "number")]),
    ("x1,000", [(1000, "number")]),
    ("약1,234,567.8", [(1234567.8, "number")]),
    ("No.405,659", []),
    ("1,2,3", [(1, "number"), (2, "number"), (3, "number")]),
    ("2023-05", [(2023, "number")]),
    ("2023-11", [(2023, "number")]),
    ("12-3번지", [(12, "number")]),
])
def test_range_and_letter_adjacent_numbers(text, expected):
    assert _read(text) == expected


@pytest.mark.parametrize("text,value", [
    ("-18.4%", -18.4), ("값 −18.4%", -18.4), ("(–18.4%)", -18.4), ("계수: -2,390", -2390), ("값은-5입니다", -5),
    ("x=-3", -3), ("약 −7억 2,898만원", -72898), ("차이(−1,200만원)", -1200), ("증감 -5건", -5), ("-12.5㎡", -12.5),
])
def test_dash_not_attached_to_a_quantity_stays_negative(text, value):
    assert [claim.value for claim in claims_in(text)] == [value]


def test_cut_off_digit_group_cannot_pass_as_a_match():
    context = {"facts": {"primary": {"coefficients": [{"estimate": 304397}, {"estimate": 944}]}}}
    for answer, unread in (("304,397-476,944", "-476,944"), ("304,397−476,944", "−476,944"), ("약476,944", "476,944")):
        verification, _ = verify_answer(answer, context)
        assert verification.unsupported_numbers == [unread]


@pytest.mark.parametrize("dash", ["-", "−"])
def test_computed_values_stay_unsupported_with_other_dashes(dash):
    answer = f"297,863{dash}405,659, 361,431{dash}419,910. 38,910만원, 3억 8,910만원, 3.9억원, 22,770만원."
    verification, _ = verify_answer(answer, _V1_PREDICTIONS)
    assert verification.unsupported_numbers == [
        f"{dash}405,659", f"{dash}419,910", "38,910만원", "3억 8,910만원", "3.9억원", "22,770만원",
    ]


def _counts(answer, *values):
    context = {"facts": {"primary": {"coefficients": [{"estimate": value} for value in values]}}}
    verification, _ = verify_answer(answer, context)
    return verification.checked_numbers, len(verification.unsupported_numbers)


@pytest.mark.parametrize("answer,evidence,value,expected", [
    ("차액 단위는 만원-2,390만원", -2390, -2390, (1, 0)),
    ("차액 단위는 만원-2,390만원", 2390, -2390, (0, 1)),
    ("공시지가 단위는 원/㎡−1,230원/㎡", -1230, -1230, (1, 0)),
])
def test_dash_after_a_bare_unit_word_stays_negative(answer, evidence, value, expected):
    assert [claim.value for claim in claims_in(answer)] == [value]
    assert _counts(answer, evidence) == expected


@pytest.mark.parametrize("answer", [
    "1,230원/㎡–2,000원/㎡", "3천만원–5천만원", "5억 원–7억 원", "71.4m2-95.2m2", "3%p–5%p",
])
def test_dash_after_a_number_with_its_unit_is_a_range(answer):
    assert all(claim.value > 0 for claim in claims_in(answer))


@pytest.mark.parametrize("answer", [
    "13.7% 감소", "13.7% 하락", "13.7% 낮음", "13.7% 증가", "13.7% 높음", "13.7%p 감소", "13.7%만큼 감소",
    "하락폭은 약 13.7%", "13.7% 감소하지 않았다", "13.7% 하락이 아니다", "13.7% 낮지 않다", "13.7% 감소율 상승",
    "13.7% 정도 낮았다", "감소 여부: 13.7% 증가", "하락: 13.7% 증가", "미하락 13.7%",
])
def test_direction_words_do_not_change_the_sign(answer):
    assert _counts(answer, -13.7) == (0, 1)


def test_unsigned_percent_still_matches_positive_evidence():
    assert _counts("13.7% 감소", 13.7) == (1, 0)


@pytest.mark.parametrize("answer", [
    "(실제 − 예측) ÷ 실제 × 100m2", "(실제 − 예측) ÷ 실제 × 100년", "(실제 − 예측) ÷ 실제 × 100개",
    "(실제 − 예측) × 100", "실제 − 예측을 비교한 뒤, 설문지 × 100부를 준비한다",
])
def test_hundred_with_a_unit_or_without_division_is_checked(answer):
    assert _counts(answer, 1) == (0, 1)


@pytest.mark.parametrize("answer,positive,negative", [
    ("표 열: 12월-4,382만원(전월 대비 감소)", 4382, -4382),
    ("2025년-800만원(전년 대비 감소)", 800, -800),
    ("잔차(단가 3천원−1,280만원)", 1280, -1280),
    ("잔차(단가 3천원-1,280만원)", 1280, -1280),
    ("증감 7건-3건", 3, -3),
    ("18일−7.2%", 7.2, -7.2),
    ("297,863-405,659", 405659, -405659),
    ("390,671−351,761", 351761, -351761),
])
def test_hyphen_and_minus_after_a_quantity_stay_negative(answer, positive, negative):
    assert claims_in(answer)[-1].value == negative
    assert not claims_in(answer)[-1].matches(positive)


@pytest.mark.parametrize("answer", [
    "(실제 − 예측) / 실제, 표본수 × 100으로 집계했다", "실제 − 예측 / 실제화율 × 100으로 산정했다",
    "(실제 − 예측) / 예측 편향 × 100을 가중했다", "(실제 − 예측) ÷ 실제 × 100과 비교한다",
])
def test_hundred_near_a_residual_formula_is_checked(answer):
    assert _counts(answer, 7) == (0, 1)


# AI2-008: 회귀 경로 거래 행의 구조(structure_group)를 features로 넘긴다.
class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _FakeDb:
    def __init__(self, rows):
        self.rows = rows
        self.sql = []

    def connection(self):
        return self

    def execute(self, statement, params=None):
        self.sql.append(str(statement))
        return _Result(self.rows)


def test_structure_group_goes_into_features_only_when_known():
    from app.ai2_screen.rows import _FORBIDDEN_KEYS

    known = sanitize_row({"price": 1, "building_use": "근린생활시설", "structure_group": "RC"}, 1)
    assert known["features"] == {"building_use": "근린생활시설", "structure_group": "RC"}
    for missing in (None, float("nan"), "", "NaN", " nan ", "미상", 3):
        assert "structure_group" not in sanitize_row({"price": 1, "structure_group": missing}, 1)["features"]
    serialized = str(sanitize_row({
        "price": 1, "structure_group": "벽돌", "lot_number": "12-3", "addr3": "미아동",
        "recovered_lot": "1130510100|12-3", "match_tier": "T1", "match_rule": "hash",
        "approve_year": 1988, "assessed_land_price_year": 2025, "transaction_hash": "secret",
    }, 1))
    assert "벽돌" in serialized
    for value in ("12-3", "미아동", "T1", "hash", "1988", "2025", "secret", "match_", "recovered", "approve"):
        assert value not in serialized
    assert {"recovered_lot", "lot_number", "transaction_hash"} <= _FORBIDDEN_KEYS


def test_regression_path_rows_carry_structure_into_model_csv(monkeypatch):
    import app.ai2_screen.rows as rows_module
    from app.ai2_screen.prompt import _csv_rows

    sample = [
        {"transaction_id": 1, "price": 100, "gross_area": 10, "structure_group": "RC", "fit": "포함",
         "diag_contract_date": "2026-07-23", "diag_deal_type": "중개거래", "addr4": "미아동", "match_tier": "T1"},
        {"transaction_id": 2, "price": 200, "gross_area": 10, "structure_group": float("nan"), "fit": "포함",
         "diag_contract_date": "2026-06-09", "diag_deal_type": "직거래"},
    ]
    monkeypatch.setattr(rows_module, "regression_rows", lambda conn, request, notes=None: [dict(row) for row in sample])
    db = _FakeDb([{"id": 1, "lot_number": "12-3"}, {"id": 2, "lot_number": "45"}])
    rows, total, _ = rows_module.fetch_built_rows_with_lookup(db, query_scope={"regression": {}}, seed_text="s")
    assert total == 2
    assert rows[0]["features"] == {"structure_group": "RC"}
    assert rows[1]["features"] == {}
    csv = _csv_rows(rows)
    assert '{"structure_group":"RC"}' in csv
    assert all(value not in csv for value in ("12-3", "미아동", "T1"))


def test_non_regression_rows_select_no_structure_and_keep_features(monkeypatch):
    import app.ai2_screen.rows as rows_module

    assert "structure_group" not in rows_module._SELECT
    monkeypatch.setattr(rows_module, "build_transaction_where", lambda **_: ("TRUE", {}))
    db = _FakeDb([{"price": 100, "gross_area": 10, "building_use": "업무시설", "building_age": 7,
                   "contract_date": "2026-01-02", "lot_number": "12-3"}])
    rows, total, _ = rows_module.fetch_built_rows_with_lookup(db, query_scope={"asset_type": "commercial"}, seed_text="s")
    assert total == 1
    assert rows[0]["features"] == {"building_use": "업무시설", "building_age": 7}
