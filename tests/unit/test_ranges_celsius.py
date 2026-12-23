from predix.audit.ranges import parse_range_label, parse_range_label_with_unit


def test_parse_celsius_labels():
    assert parse_range_label("15°C or below") == (None, 15)
    assert parse_range_label("25°C or higher") == (25, None)
    assert parse_range_label("16°C") == (16, 17)
    assert parse_range_label("16–17°C") == (16, 17)
    assert parse_range_label("16°C to 17°C") == (16, 17)
    assert parse_range_label("≤15°C") == (None, 15)
    assert parse_range_label("≥25°C") == (25, None)
    assert parse_range_label("<=15°C") == (None, 15)


def test_parse_range_label_with_unit():
    assert parse_range_label_with_unit("15°C or below") == (None, 15, "C", False)
    assert parse_range_label_with_unit("57°F or below") == (None, 57, "F", False)
    assert parse_range_label_with_unit("16°C") == (16, 17, "C", True)
    assert parse_range_label_with_unit("58-59°F") == (58, 59, "F", False)
    assert parse_range_label_with_unit("25°C or higher") == (25, None, "C", False)
    assert parse_range_label_with_unit("58°F to 59°F") == (58, 59, "F", False)
    assert parse_range_label_with_unit("≤15°C") == (None, 15, "C", False)
    assert parse_range_label_with_unit("непонятно") is None
    assert parse_range_label_with_unit("") is None
