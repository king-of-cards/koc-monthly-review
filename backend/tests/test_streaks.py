from koc_review.analysis.streaks import change_streak, on_target_streak, streak
from koc_review.config import KPI

UP = KPI("Sales", target=100)
DOWN = KPI("Turnaround", target=4, higher_is_better=False)


def test_improving_streak():
    assert change_streak(UP, [50, 60, 70, 80], 3) == ("improving", 3)


def test_worse_streak_stops_at_direction_change():
    assert change_streak(UP, [10, 90, 80, 70, 60], 4) == ("worse", 3)


def test_lower_is_better_flips_direction():
    # falling turnaround days = improving
    assert change_streak(DOWN, [8, 7, 6, 5], 3) == ("improving", 3)
    assert change_streak(DOWN, [5, 6, 7], 2) == ("worse", 2)


def test_flat_month_ends_streak():
    assert change_streak(UP, [50, 60, 60], 2) == (None, 0)
    assert change_streak(UP, [50, 50, 60, 70], 3) == ("improving", 2)


def test_missing_values_end_streak():
    assert change_streak(UP, [50, None, 60, 70], 3) == ("improving", 1)
    assert change_streak(UP, [50, 60, None], 2) == (None, 0)


def test_zero_base_ends_streak():
    # pct(x, 0) is undefined, so a move away from 0 can't be rated
    assert change_streak(UP, [10, 0, 5, 8], 3) == ("improving", 1)


def test_single_month_has_no_streak():
    assert change_streak(UP, [50], 0) == (None, 0)


def test_on_target_streak():
    assert on_target_streak(UP, [120, 90, 100, 110, 105], 4) == 3
    assert on_target_streak(UP, [120, 90], 1) == 0
    assert on_target_streak(DOWN, [3, 3.5, 4], 2) == 3


def test_on_target_needs_a_target():
    assert on_target_streak(KPI("Headcount"), [10, 11, 12], 2) == 0


def test_streak_combines_both():
    s = streak(UP, [90, 95, 101, 105], 3)
    assert (s.direction, s.months, s.on_target) == ("improving", 3, 2)
