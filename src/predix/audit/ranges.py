from __future__ import annotations

import re

_BELOW = re.compile(r"(\d+)\s*°?\s*F\s+or\s+(?:below|lower)", re.I)
_BELOW_ALT = re.compile(r"^(?:≤|<=)\s*(\d+)\s*°?\s*F?$", re.I)
_HIGHER = re.compile(r"(\d+)\s*°?\s*F\s+or\s+(?:higher|above)", re.I)
_HIGHER_ALT = re.compile(r"^(?:≥|>=)\s*(\d+)\s*°?\s*F?$", re.I)
_LT = re.compile(r"^<\s*(\d+)\s*°?\s*F?$", re.I)
_GT = re.compile(r"^>\s*(\d+)\s*°?\s*F?$", re.I)
_DASH = re.compile(r"(\d+)\s*[-–—]\s*(\d+)\s*°?\s*F", re.I)
_TO = re.compile(r"(\d+)\s*°?\s*F\s+(?:to|-|–)\s+(\d+)", re.I)


def parse_range_label(label: str | None) -> tuple[int | None, int | None] | None:
    """Разобрать подпись диапазона Polymarket в (нижняя, верхняя) границы °F.

    Поддерживаются форматы: «≤57°F», «57°F or below», «58-59°F»,
    «58°F to 59°F», «≥60°F», «60°F or higher». None — формат не распознан.
    """
    if not label:
        return None
    s = str(label).strip()
    m = _BELOW.search(s) or _BELOW_ALT.search(s)
    if m:
        return (None, int(m.group(1)))
    m = _HIGHER.search(s) or _HIGHER_ALT.search(s)
    if m:
        return (int(m.group(1)), None)
    # Для целочисленных опубликованных значений <29°F эквивалентно ≤28°F, >60°F — ≥61°F.
    m = _LT.match(s)
    if m:
        return (None, int(m.group(1)) - 1)
    m = _GT.match(s)
    if m:
        return (int(m.group(1)) + 1, None)
    m = _DASH.search(s) or _TO.search(s)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    return None


def value_in_range(value: float | None, bounds: tuple[int | None, int | None] | None) -> bool | None:
    if value is None or bounds is None:
        return None
    low, high = bounds
    if low is not None and value < low:
        return False
    if high is not None and value > high:
        return False
    return True
