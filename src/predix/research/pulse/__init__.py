"""Market Pulse — детектор ценовых эпизодов (исследовательский модуль, источник 02).

Собирает ленту эпизодов по двусторонним снимкам YES: проверка книги и возраст,
ряд середин спреда, порог изменения в процентных пунктах за окно, объединение
повторов одного всплеска, результат через 15 и 30 минут, контрольные периоды.
"""
from .core import (
    DEFAULT_HORIZON_MAX_AGE_MINUTES,
    DEFAULT_HORIZONS_MINUTES,
    DEFAULT_MAX_GAP_MINUTES,
    DEFAULT_MERGE_GAP_MINUTES,
    DEFAULT_THRESHOLD_PP,
    DEFAULT_WINDOW_MINUTES,
    ControlComparison,
    DetectionResult,
    Episode,
    HorizonResult,
    Issue,
    SnapshotRow,
    ValidSnapshot,
    control_comparison,
    dedupe_snapshots,
    detect_episodes,
    parse_utc,
    validate_snapshots,
)

__all__ = [
    "DEFAULT_HORIZON_MAX_AGE_MINUTES",
    "DEFAULT_HORIZONS_MINUTES",
    "DEFAULT_MAX_GAP_MINUTES",
    "DEFAULT_MERGE_GAP_MINUTES",
    "DEFAULT_THRESHOLD_PP",
    "DEFAULT_WINDOW_MINUTES",
    "ControlComparison",
    "DetectionResult",
    "Episode",
    "HorizonResult",
    "Issue",
    "SnapshotRow",
    "ValidSnapshot",
    "control_comparison",
    "dedupe_snapshots",
    "detect_episodes",
    "parse_utc",
    "validate_snapshots",
]
