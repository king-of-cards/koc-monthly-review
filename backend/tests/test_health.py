from koc_review.analysis.health import count_statuses, health, js_round


def test_weights():
    assert health(["good", "good"]) == 100
    assert health(["good", "watch"]) == 75
    assert health(["good", "bad"]) == 50
    assert health(["watch", "bad"]) == 25
    assert health(["bad"]) == 0


def test_none_is_excluded():
    assert health(["good", "none", "none"]) == 100


def test_no_targets_gives_none():
    assert health([]) is None
    assert health(["none", "none"]) is None


def test_rounds_half_up_like_javascript():
    # 2.5 / 4 = 62.5 -> 63 (Math.round), where Python's round() would give 62
    assert health(["good", "good", "watch", "bad"]) == 63
    assert js_round(62.5) == 63
    assert js_round(0.5) == 1
    assert js_round(-0.5) == 0  # Math.round(-0.5) is -0


def test_count_statuses():
    assert count_statuses(["good", "bad", "good", "none"]) == {"good": 2, "watch": 0, "bad": 1, "none": 1}
