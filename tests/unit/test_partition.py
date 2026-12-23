from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from predix.domain.models import Outcome, ResolutionProfile
from predix.rules.partition import check_partition


def _o(oid, lower, upper, *, lo_inc=True, up_inc=True, order=1, unit="F"):
    return Outcome(
        outcome_id=oid,
        label=oid,
        lower=None if lower is None else Decimal(str(lower)),
        upper=None if upper is None else Decimal(str(upper)),
        lower_inclusive=lo_inc,
        upper_inclusive=up_inc,
        unit=unit,
        sort_order=order,
    )


def valid_outcomes():
    return [
        _o("a", None, 57, lo_inc=False, up_inc=True, order=1),
        _o("b", 57, 60, lo_inc=False, up_inc=False, order=2),
        _o("c", 60, None, lo_inc=True, up_inc=False, order=3),
    ]


def test_valid_partition_has_no_issues():
    assert check_partition(valid_outcomes()) == []


def test_gap_is_detected():
    # целочисленный профиль: 57 включён, следующий диапазон с 59 → 58 потеряно
    outcomes = [
        _o("a", None, 57, lo_inc=False, up_inc=True, order=1),
        _o("b", 59, None, lo_inc=True, up_inc=False, order=2),
    ]
    issues = check_partition(outcomes)
    assert any("gap" in i for i in issues)


def test_adjacent_integer_ranges_have_no_gap():
    # ≤57 и 58–59 стыкуются на целочисленной сетке
    outcomes = [
        _o("a", None, 57, lo_inc=False, up_inc=True, order=1),
        _o("b", 58, 59, lo_inc=True, up_inc=True, order=2),
        _o("c", 60, None, lo_inc=True, up_inc=False, order=3),
    ]
    assert check_partition(outcomes, precision=0) == []
    # а на дробной сетке между 57 и 58 появляется пробел
    assert any("gap" in i for i in check_partition(outcomes, precision=1))


def test_overlap_is_detected():
    outcomes = [
        _o("a", None, 58, lo_inc=False, up_inc=True, order=1),
        _o("b", 57, None, lo_inc=True, up_inc=False, order=2),
    ]
    issues = check_partition(outcomes)
    assert any("overlap" in i for i in issues)


def test_boundary_belongs_to_both_is_overlap():
    outcomes = [
        _o("a", None, 57, lo_inc=False, up_inc=True, order=1),
        _o("b", 57, None, lo_inc=True, up_inc=False, order=2),
    ]
    issues = check_partition(outcomes)
    assert any("overlap at boundary" in i for i in issues)


def test_boundary_belongs_to_neither_is_gap():
    outcomes = [
        _o("a", None, 57, lo_inc=False, up_inc=False, order=1),
        _o("b", 57, None, lo_inc=False, up_inc=False, order=2),
    ]
    issues = check_partition(outcomes)
    assert any("gap at boundary" in i for i in issues)


def test_closed_edges_are_blocked():
    outcomes = [
        _o("a", 0, 10, lo_inc=True, up_inc=True, order=1),
    ]
    issues = check_partition(outcomes)
    assert any("low side" in i for i in issues)
    assert any("high side" in i for i in issues)


def test_duplicate_ids_and_bad_order():
    outcomes = [
        _o("a", None, 57, lo_inc=False, up_inc=True, order=2),
        _o("a", 57, None, lo_inc=False, up_inc=False, order=1),
    ]
    issues = check_partition(outcomes)
    assert any("duplicate" in i for i in issues)
    assert any("sort_order" in i for i in issues)


def test_outcome_rejects_inverted_and_unbounded():
    with pytest.raises(ValidationError):
        _o("a", None, None, lo_inc=False, up_inc=False)
    with pytest.raises(ValidationError):
        _o("a", 10, 5, lo_inc=True, up_inc=True)
    with pytest.raises(ValidationError):
        _o("a", None, 5, lo_inc=True, up_inc=True)


def test_profile_rejects_outcome_unit_mismatch():
    with pytest.raises(ValidationError):
        ResolutionProfile(
            profile_id="x",
            version=1,
            station_id="S",
            product="p",
            unit="F",
            precision=0,
            outcomes=[_o("a", None, None, lo_inc=False, up_inc=False, unit="C")],
        )
