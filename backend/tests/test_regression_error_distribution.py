import pytest

from app.regression_error_distribution import error_distribution


def test_error_distribution_ceil_top_five_percent_and_minimum_one():
    result = error_distribution([100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100],
                                 [90, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100, 100])
    assert result["n"] == 21
    assert result["top5pct_n"] == 2
    assert result["top5pct_share"] == pytest.approx(1.0)


def test_error_distribution_handles_ties_and_single_row():
    tied = error_distribution([100, 100, 100, 100], [90, 90, 100, 100])
    assert tied["top5pct_n"] == 1
    assert tied["top5pct_share"] == pytest.approx(0.5)
    assert error_distribution([100], [80])["n"] == 1
    assert error_distribution([0], [1])["n"] == 0
