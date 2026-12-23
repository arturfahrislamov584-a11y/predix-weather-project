from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from pydantic import BaseModel, Field

from ..domain.enums import SettlementStatus
from ..domain.models import ResolutionProfile
from ..rules.mapping import MappingError, ProfileBlocked, map_value_to_outcome


class Settlement(BaseModel):
    """Запись об итоге события с вычисленным и официальным диапазонами."""

    event_id: str
    version: int = Field(default=1, ge=1)
    status: SettlementStatus
    final_value: Decimal | None = None
    unit: str | None = None
    computed_outcome_id: str | None = None
    computed_label: str | None = None
    official_winner_outcome_id: str | None = None
    source: str | None = None
    published_at: datetime | None = None
    received_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    evidence_url: str | None = None
    discrepancy_reason: str | None = None


def settle(
    event_id: str,
    profile: ResolutionProfile,
    *,
    final_value: int | float | str | Decimal | None = None,
    unit: str | None = None,
    official_winner_outcome_id: str | None = None,
    source: str | None = None,
    published_at: datetime | None = None,
    evidence_url: str | None = None,
    version: int = 1,
) -> Settlement:
    """Строит запись итога: вычисляет диапазон и сверяет с официальным победителем.

    Отсутствие значения даёт MISSING, ошибка отображения — AMBIGUOUS,
    расхождение вычисленного и официального диапазонов — DISPUTED.
    Автоматически проигрыш не выводится.
    """
    if final_value is None:
        return Settlement(
            event_id=event_id,
            version=version,
            status=SettlementStatus.MISSING,
            official_winner_outcome_id=official_winner_outcome_id,
            source=source,
            published_at=published_at,
            evidence_url=evidence_url,
        )

    try:
        outcome = map_value_to_outcome(final_value, profile, unit=unit)
    except (MappingError, ProfileBlocked) as exc:
        return Settlement(
            event_id=event_id,
            version=version,
            status=SettlementStatus.AMBIGUOUS,
            final_value=Decimal(str(final_value)),
            unit=unit or profile.unit,
            official_winner_outcome_id=official_winner_outcome_id,
            source=source,
            published_at=published_at,
            evidence_url=evidence_url,
            discrepancy_reason=str(exc),
        )

    status = SettlementStatus.RESOLVED
    discrepancy_reason = None
    if official_winner_outcome_id is not None and official_winner_outcome_id != outcome.outcome_id:
        status = SettlementStatus.DISPUTED
        discrepancy_reason = (
            f"computed_winner={outcome.outcome_id}, official_winner={official_winner_outcome_id}"
        )

    return Settlement(
        event_id=event_id,
        version=version,
        status=status,
        final_value=Decimal(str(final_value)),
        unit=unit or profile.unit,
        computed_outcome_id=outcome.outcome_id,
        computed_label=outcome.label,
        official_winner_outcome_id=official_winner_outcome_id,
        source=source,
        published_at=published_at,
        evidence_url=evidence_url,
        discrepancy_reason=discrepancy_reason,
    )
