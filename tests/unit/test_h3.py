from predix.models.h3 import tvd, _mid


def test_tvd_is_symmetric_and_bounded():
    a = {"x": 0.6, "y": 0.4}
    b = {"x": 0.7, "y": 0.3}
    assert tvd(a, b) == tvd(b, a)
    assert abs(tvd(a, b) - 0.1) < 1e-12
    full = tvd({"x": 1.0, "y": 0.0}, {"x": 0.0, "y": 1.0})
    assert abs(full - 1.0) < 1e-12


def test_tvd_common_outcomes_only():
    assert tvd({"x": 0.5}, {"y": 0.5}) is None
    assert tvd({"x": 0.5}, {"x": 0.5, "y": 0.5}) == 0.0


def test_mid_price():
    assert abs(_mid("0.40", "0.44") - 0.42) < 1e-9
    assert _mid(None, "0.44") == 0.44
    assert _mid("0.40", None) == 0.40
    assert _mid("", "") is None
