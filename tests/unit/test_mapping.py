from __future__ import annotations

from decimal import Decimal

import pytest

from predix.domain.models import Outcome, ResolutionProfile
from predix.rules.mapping import MappingError, ProfileBlocked, map_value_to_outcome


def _outcome(oid, lower, upper, *, lo_inc, up_inc, order, unit="F"):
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


def t01_profile(status="RULES_PARSED"):
    return ResolutionProfile(
        profile_id="t01",
        version=1,
        station_id="KLGA",
        product="test",
        unit="F",
        precision=0,
        outcomes=[
            _outcome("le_57", None, 57, lo_inc=False, up_inc=True, order=1),
            _outcome("58_59", 58, 59, lo_inc=True, up_inc=True, order=2),
            _outcome("ge_60", 60, None, lo_inc=True, up_inc=False, order=3),
        ],
        status=status,
    )


def test_t01_boundaries_map_to_expected_ranges():
    profile = t01_profile()
    for value, expected in [(57, "le_57"), (58, "58_59"), (59, "58_59"), (60, "ge_60")]:
        assert map_value_to_outcome(value, profile).outcome_id == expected
    assert map_value_to_outcome(28, profile).outcome_id == "le_57"
    assert map_value_to_outcome(75, profile).outcome_id == "ge_60"


def test_t01_profile_with_gap_or_overlap_is_blocked():
    gap = t01_profile().model_copy(
        update={
            "outcomes": [
                _outcome("le_57", None, 57, lo_inc=False, up_inc=True, order=1),
                _outcome("58_59", 58, 59, lo_inc=True, up_inc=True, order=2),
                _outcome("ge_60", 60, None, lo_inc=True, up_inc=False, order=3),
            ]
        }
    )
    # искусственно убираем диапазон 58-59: остаётся пробел 57..60
    gap = gap.model_copy(update={"outcomes": [gap.outcomes[0], gap.outcomes[2]]})
    with pytest.raises(ProfileBlocked) as exc:
        map_value_to_outcome(58, gap)
    assert any("gap" in i for i in exc.value.issues)

    overlap = t01_profile().model_copy(
        update={
            "outcomes": [
                _outcome("le_58", None, 58, lo_inc=False, up_inc=True, order=1),
                _outcome("58_59", 58, 59, lo_inc=True, up_inc=True, order=2),
                _outcome("ge_60", 60, None, lo_inc=True, up_inc=False, order=3),
            ]
        }
    )
    with pytest.raises(ProfileBlocked) as exc:
        map_value_to_outcome(58, overlap)
    assert any("overlap" in i for i in exc.value.issues)


def test_t02_negative_and_fractional_boundaries():
    profile = ResolutionProfile(
        profile_id="t02-frac",
        version=1,
        station_id="S",
        product="test",
        unit="C",
        precision=1,
        outcomes=[
            _outcome("lt_m05", None, -0.5, lo_inc=False, up_inc=False, order=1, unit="C"),
            _outcome("m05_05", -0.5, 0.5, lo_inc=True, up_inc=False, order=2, unit="C"),
            _outcome("ge_05", 0.5, None, lo_inc=True, up_inc=False, order=3, unit="C"),
        ],
    )
    assert map_value_to_outcome("-0.5", profile).outcome_id == "m05_05"
    assert map_value_to_outcome("-0.6", profile).outcome_id == "lt_m05"
    assert map_value_to_outcome("0.4", profile).outcome_id == "m05_05"
    assert map_value_to_outcome("0.5", profile).outcome_id == "ge_05"


def test_t02_single_exact_conversion_from_fahrenheit():
    profile = ResolutionProfile(
        profile_id="t02-conv",
        version=1,
        station_id="S",
        product="test",
        unit="C",
        precision=1,
        outcomes=[
            _outcome("le_m1", None, -1.0, lo_inc=False, up_inc=True, order=1, unit="C"),
            _outcome("gt_m1", -1.0, None, lo_inc=False, up_inc=False, order=2, unit="C"),
        ],
    )
    # 30.2 °F == -1.0 °C точно: значение на границе попадает в le_m1 (верх включён)
    assert map_value_to_outcome("30.2", profile, unit="F").outcome_id == "le_m1"
    # 32.9 °F == 0.5 °C точно; без округления до целого
    assert map_value_to_outcome("32.9", profile, unit="F").outcome_id == "gt_m1"
    # 58 °F = 14.444... °C не помещается в точность 1 → ошибка, не угадываем
    with pytest.raises(MappingError) as exc:
        map_value_to_outcome(58, profile, unit="F")
    assert exc.value.code == "VALUE_PRECISION_MISMATCH"


def test_t02_explicit_rounding_applied_once():
    profile = t01_profile().model_copy(update={"rounding": "half_up"})
    # 58.4 °F с объявленным округлением half_up → 58 → 58_59
    assert map_value_to_outcome("58.4", profile).outcome_id == "58_59"
    # 59.5 → 60 (half_up) → ge_60
    assert map_value_to_outcome("59.5", profile).outcome_id == "ge_60"


def test_rejects_nan_and_garbage():
    profile = t01_profile()
    with pytest.raises(MappingError) as exc:
        map_value_to_outcome("nan", profile)
    assert exc.value.code == "VALUE_INVALID"
