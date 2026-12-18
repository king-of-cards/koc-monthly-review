import pytest

from koc_review.analysis.compare import better, pct, value_at, vs_last_year, vs_prev, vs_target
from koc_review.config import KPI

UP = KPI("Sales", target=100)
DOWN = KPI("Returns", target=100, higher_is_better=False)
TREND = [80.0] + [None] * 10 + [90.0, 120.0]  # 13 months: index 0 = last year, 12 = now


def test_pct_basic():
    assert pct(110, 100) == pytest.approx(10)
    assert pct(90, 100) == pytest.approx(-10)


def test_pct_uses_abs_of_base_for_negative_numbers():
    # -50 -> -40 is an improvement of 20%, not -20%
    assert pct(-40, -50) == pytest.approx(20)


@pytest.mark.parametrize("a,b", [(None, 100), (100, None), (None, None), (100, 0), (0, 0)])
def test_pct_missing_or_zero_base_is_none(a, b):
    assert pct(a, b) is None


def test_pct_zero_value_is_fine():
    assert pct(0, 100) == pytest.approx(-100)


def test_value_at_has_no_negative_indexing():
    assert value_at([1, 2, 3], -1) is None
    assert value_at([1, 2, 3], 3) is None
    assert value_at([1, 2, 3], 2) == 3


def test_vs_target_prev_last_year():
    assert vs_target(UP, TREND, 12) == pytest.approx(20)
    assert vs_prev(TREND, 12) == pytest.approx((120 - 90) / 90 * 100)
    assert vs_last_year(TREND, 12) == pytest.approx(50)


def test_comparisons_with_missing_values():
    assert vs_prev(TREND, 11) is None          # month 10 is missing
    assert vs_last_year(TREND, 11) is None     # index -1: no data that far back
    assert vs_target(KPI("No target"), TREND, 12) is None
    assert vs_target(UP, [], 12) is None


def test_better_flips_sign_when_lower_is_better():
    assert better(UP, 5.0) == 5.0
    assert better(DOWN, 5.0) == -5.0
    assert better(DOWN, -5.0) == 5.0
    assert better(DOWN, None) is None
