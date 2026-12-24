"""Исследование проката (направление 05 «Box Office»).

Схема релиза и сеанса, локальный загрузчик CSV, демо-набор, журнал повторов.
Реальные наблюдения здесь не хранятся: модуль работает с синтетическими
примерами и с любыми CSV, которые пользователь явно указал.
"""
from .model import (
    ReleaseInfo,
    Session,
    GrossRange,
    gross_range,
    compare_to_official,
    local_service_time,
)
from .loader import CinemaLoadError, load_release, load_sessions
from .official import (
    DailyGross,
    ReproductionResult,
    OfficialLoadError,
    first_weekend_window,
    load_daily_gross,
    reproduce_window_gross,
)
from .replay import SessionLog, release_summary, ReleaseSummary
from .demo import demo_release, demo_sessions, demo_utc_session, SYNTHETIC_NOTE

__all__ = [
    "ReleaseInfo",
    "Session",
    "GrossRange",
    "gross_range",
    "compare_to_official",
    "local_service_time",
    "CinemaLoadError",
    "load_release",
    "load_sessions",
    "DailyGross",
    "ReproductionResult",
    "OfficialLoadError",
    "first_weekend_window",
    "load_daily_gross",
    "reproduce_window_gross",
    "SessionLog",
    "release_summary",
    "ReleaseSummary",
    "demo_release",
    "demo_sessions",
    "demo_utc_session",
    "SYNTHETIC_NOTE",
]

__version__ = "0.1.0"
