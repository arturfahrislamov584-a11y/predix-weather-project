from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class AuditConfig(BaseModel):
    """Параметры аудита этапа 0 (записываются до измерений)."""

    series_id: int
    series_slug: str
    station_id: str
    iem_station: str
    ncei_station: str
    timezone: str
    latitude: float
    longitude: float
    period_start: date
    settlement_sample_size: int = Field(default=40, ge=5, le=200)
    max_closed_events: int = Field(default=800, ge=10)
    size_grid: list[int] = Field(default_factory=lambda: [5, 10, 25, 50, 100, 250])
    decision_moments_local: list[str] = Field(default_factory=list)
    iem_min_interval_s: float = Field(default=1.2, ge=0.0)
    inclusion: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)


def load_audit_config(path: str | Path) -> AuditConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"audit config {path} must contain a YAML mapping")
    return AuditConfig.model_validate(data)
