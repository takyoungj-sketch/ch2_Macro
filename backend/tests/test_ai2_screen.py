"""AI2 화면 근거·표본·검증의 회귀 시험."""

from app.ai2_screen.prompt import SYSTEM_PROMPT, build_messages
from app.ai2_screen.rows import _sample, sanitize_row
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
    assert all(value not in serialized for value in ("99", "삭제 대상", "secret", "private"))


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
    assert content[1]["type"] == "image_url"
    assert content[2]["text"] == "사용자 질문:\n질문"


def test_r_squared_label_mismatch_is_warning_without_rewriting():
    verification = verify_answer(
        "조정 R²는 0.24833996입니다.",
        {"facts": {"primary": {"r_squared": 0.24833996, "adj_r_squared": 0.16577124}}},
    )
    assert verification.status == "warning"
    assert any(item.kind == "r_squared_label" for item in verification.items)

