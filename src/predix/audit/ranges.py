from __future__ import annotations

import re

_BELOW = re.compile(r"(\d+)\s*(?:°\s*)?([CF])\s+or\s+(?:below|lower)", re.I)
_BELOW_ALT = re.compile(r"^(?:≤|<=)\s*(\d+)\s*(?:°\s*)?([CF])?$", re.I)
_HIGHER = re.compile(r"(\d+)\s*(?:°\s*)?([CF])\s+or\s+(?:higher|above)", re.I)
_HIGHER_ALT = re.compile(r"^(?:≥|>=)\s*(\d+)\s*(?:°\s*)?([CF])?$", re.I)
_LT = re.compile(r"^<\s*(\d+)\s*(?:°\s*)?([CF])?$", re.I)
_GT = re.compile(r"^>\s*(\d+)\s*(?:°\s*)?([CF])?$", re.I)
_DASH = re.compile(r"(\d+)\s*[-–—]\s*(\d+)\s*(?:°\s*)?([CF])", re.I)
_TO = re.compile(r"(\d+)\s*(?:°\s*)?([CF])\s+(?:to|-|–)\s+(\d+)", re.I)
_SINGLE = re.compile(r"^(\d+)\s*(?:°\s*)?([CF])$", re.I)


def parse_range_label_with_unit(
    label: str | None,
) -> tuple[int | None, int | None, str, bool] | None:
    """Разобрать подпись диапазона Polymarket в (нижняя, верхняя, единица, exact).

    exact=True — одиночное значение («16°C»), которое на целочисленной сетке задаёт
    полуинтервал [16, 17) и хранится с верхней границей exclusive.

    Поддерживаются форматы: «≤57°F», «57°F or below», «58-59°F», «58°F to 59°F»,
    «≥60°F», «60°F or higher», «16°C», «15°C or below», «25°C or higher»,
    «16-17°C», «16°C to 17°C». None — формат не распознан.
    """
    if not label:
        return None
    s = str(label).strip()
    m = _BELOW.search(s) or _BELOW_ALT.search(s)
    if m:
        return (None, int(m.group(1)), (m.group(2) or "F").upper(), False)
    m = _HIGHER.search(s) or _HIGHER_ALT.search(s)
    if m:
        return (int(m.group(1)), None, (m.group(2) or "F").upper(), False)
    # Для целочисленных опубликованных значений <29°F эквивалентно ≤28°F, >60°F — ≥61°F.
    m = _LT.match(s)
    if m:
        return (None, int(m.group(1)) - 1, (m.group(2) or "F").upper(), False)
    m = _GT.match(s)
    if m:
        return (int(m.group(1)) + 1, None, (m.group(2) or "F").upper(), False)
    m = _DASH.search(s)
    if m:
        return (int(m.group(1)), int(m.group(2)), m.group(3).upper(), False)
    m = _TO.search(s)
    if m:
        return (int(m.group(1)), int(m.group(3)), m.group(2).upper(), False)
    m = _SINGLE.match(s)
    if m:
        n = int(m.group(1))
        return (n, n + 1, m.group(2).upper(), True)
    return None


def parse_range_label(label: str | None) -> tuple[int | None, int | None] | None:
    """Разобрать подпись диапазона Polymarket в (нижняя, верхняя) границы.

    Единица и признак одиночного значения — в `parse_range_label_with_unit`.
    """
    parsed = parse_range_label_with_unit(label)
    return (parsed[0], parsed[1]) if parsed else None


def value_in_range(value: float | None, bounds: tuple[int | None, int | None] | None) -> bool | None:
    if value is None or bounds is None:
        return None
    low, high = bounds
    if low is not None and value < low:
        return False
    if high is not None and value > high:
        return False
    return True
