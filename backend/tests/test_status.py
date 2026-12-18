import pytest

from koc_review.analysis.status import status
from koc_review.config import KPI

UP = KPI("Sales", target=100, warn_pct=10)
DOWN = KPI("Turnaround days", target=4, higher_is_better=False, warn_pct=25)


@pytest.mark.parametrize("value,expected", [
    (120, "good"), (100, "good"),    # at or above target
    (95, "watch"), (90, "watch"),    # within warn_pct (gap -10% is still watch)
    (89.9, "bad"), (0, "bad"),
])
def test_higher_is_better(value, expected):
    assert status(UP, value) == expected


@pytest.mark.parametrize("value,expected", [
    (3, "good"), (4, "good"),        # at or below target
    (4.5, "watch"), (5, "watch"),    # 25% over target is still watch
    (5.1, "bad"),
])
def test_lower_is_better(value, expected):
    assert status(DOWN, value) == expected


def test_negative_target():
    # gap uses |target|: -100 -> -95 is 5% better
    k = KPI("Net margin", target=-100)
    assert status(k, -95) == "good"
    assert status(k, -105) == "watch"
    assert status(k, -120) == "bad"


def test_missing_value_is_none():
    assert status(UP, None) == "none"


def test_no_target_is_none():
    assert status(KPI("Headcount"), 50) == "none"


def test_zero_target_is_none_like_the_dashboard():
    # The dashboard checks `!k.target`, so 0 counts as "no target".
    assert status(KPI("Defects", target=0, higher_is_better=False), 3) == "none"
