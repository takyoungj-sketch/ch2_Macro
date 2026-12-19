"""AI2-013 FIX3: 행 번호와 함께 적힌 날짜를 그 행의 계약일과 맞춰 본다."""

from __future__ import annotations

import pytest

from app.ai2_screen.schemas import AnswerEvidence
from app.ai2_screen.verify import verify_answer

ROWS = {
    1: {"contract_date": "2025-05-15", "price": 12345, "land_area": 123, "unit_price_land": 100.4},
    2: {"contract_date": "2026-10-22", "price": 54321, "land_area": 567, "unit_price_land": 95.8},
}
# 복합 화면 행(회귀 예측 칸이 있다).
BUILT_ROWS = {number: {**row, "predicted": row["price"] + 100, "error_pct": 1.5} for number, row in ROWS.items()}
TAIL = "거래금액 {price}만원, 대지면적 123㎡, 대지면적 기준 단가 100.4만원/㎡입니다."


def _evidence(**changes):
    values = dict(has_transactions=True, numbers=[2, 12345, 54321, 123, 567, 100.4, 95.8], years=[2023, 2025, 2026])
    return AnswerEvidence(**{**values, **changes})


def _verify(answer, rows=ROWS, **changes):
    return verify_answer(answer, _evidence(**changes), rows=rows)[0]


def _date_items(result):
    return [item for item in result.items if item.message.startswith("답의 날짜")]


CODEX_CASES = {
    "correct": ("1번 거래는 2025-05-15, " + TAIL.format(price="12,345"), "pass", []),
    "wrong_price": ("1번 거래는 2025-05-15, " + TAIL.format(price="54,321"), "warning", []),
    "wrong_year": ("2023-05-15 거래는 " + TAIL.format(price="12,345"), None, []),
    "wrong_row": ("2번 거래는 2025-05-15, " + TAIL.format(price="12,345"), "warning", ["2025-05-15"]),
    "wrong_year_with_row": ("1번 거래는 2023-05-15, " + TAIL.format(price="12,345"), "warning", ["2023-05-15"]),
    "wrong_date_only": ("1번 거래의 계약일은 2023-05-15입니다.", "warning", ["2023-05-15"]),
}


@pytest.mark.parametrize("rows", [ROWS, BUILT_ROWS], ids=["land", "built"])
@pytest.mark.parametrize("name", CODEX_CASES)
def test_codex_review_cases(name, rows):
    answer, status, dates = CODEX_CASES[name]
    result = _verify(answer, rows)
    if status:
        assert result.status == status, result.items
    assert [item.value for item in _date_items(result)] == dates


def test_wrong_date_warning_shape_and_position():
    answer = "1번 거래의 계약일은 2023-05-15입니다."
    result = _verify(answer)
    (item,), (span,) = result.items, result.number_spans
    assert (item.kind, item.status, item.value, item.row_numbers) == ("row_mismatch", "warning", "2023-05-15", [1])
    assert item.message == "답의 날짜 2023-05-15와 거래 행 계약일이 다릅니다. 1번 계약일 2025-05-15."
    assert (span.kind, answer[span.start:span.end]) == ("row_mismatch", "2023-05-15")
    assert result.checked_numbers == 0 and result.transaction_matches == 0


@pytest.mark.parametrize("rows", [ROWS, BUILT_ROWS], ids=["land", "built"])
@pytest.mark.parametrize("answer", [
    "1번 거래(2025년 5월)입니다.",
    "1번 거래 2025-05 계약입니다.",
    "1번 거래(2025년 5월 15일)입니다.",
])
def test_partial_and_korean_dates_that_match_add_no_date_warning(answer, rows):
    assert not _date_items(_verify(answer, rows))


@pytest.mark.parametrize("answer", ["1번 거래(2025년 5월)입니다.", "1번 거래 2025-05 계약입니다."])
def test_month_only_dates_pass(answer):
    assert _verify(answer).status == "pass"


def test_wrong_month_in_korean_form_warns():
    assert [item.value for item in _date_items(_verify("1번 거래(2025년 6월)입니다."))] == ["2025년 6월"]


@pytest.mark.parametrize("day, expected", [("2025-05-15", []), ("2023-05-15", ["2023-05-15"])])
def test_table_with_a_row_number_column(day, expected):
    answer = f"| 행 번호 | 계약일 | 거래금액 |\n|---|---|---|\n| 1 | {day} | 12,345만원 |"
    assert [item.value for item in _date_items(_verify(answer))] == expected


@pytest.mark.parametrize("second, expected", [("2026-10-22", []), ("2024-10-22", ["2024-10-22"])])
def test_two_rows_in_one_sentence_warn_only_the_wrong_date(second, expected):
    result = _verify(f"1번 거래(2025-05-15)와 2번 거래({second})를 비교합니다.")
    assert [item.value for item in _date_items(result)] == expected
    if expected:
        assert _date_items(result)[0].row_numbers == [2]


def test_paths_without_a_row_number_or_transactions_are_unchanged():
    assert not _date_items(_verify("2023-05-15 거래는 거래금액 12,345만원입니다."))
    assert not _date_items(_verify("1번 거래는 거래금액 12,345만원입니다."))
    assert not _date_items(_verify("1번 거래의 계약일은 2023-05-15입니다.", has_transactions=False))
    assert not _date_items(_verify("99번 거래의 계약일은 2023-05-15입니다."))
