from __future__ import annotations

from ..audit.http import HttpClient
from ..audit.polymarket import fetch_series_events, summarize_event
from ..domain.models import ResolutionProfile, Station
from ..storage.registry import Registry


def ingest_contracts(
    client: HttpClient,
    registry: Registry,
    *,
    station: Station,
    profile: ResolutionProfile,
    series_id: int,
    max_events: int | None = None,
    include_open: bool = True,
) -> dict:
    """Загрузить события серии Polymarket в реестр (идемпотентно).

    Повторный запуск с теми же данными не создаёт дубликатов; изменение правил
    или состава диапазонов обновляет запись события (first_seen_at сохраняется).
    """
    registry.upsert_station(station)
    registry.upsert_profile(profile)

    calls_before = len(client.responses)
    closed_raw = fetch_series_events(
        client, series_id, closed=True, max_events=max_events or 1000
    )
    open_raw = (
        fetch_series_events(client, series_id, closed=False, max_events=20)
        if include_open
        else []
    )

    counts = {"inserted": 0, "updated": 0, "unchanged": 0, "outcomes": 0, "settlements": 0}
    for raw_event in list(closed_raw) + list(open_raw):
        event = summarize_event(raw_event)
        event["series_id"] = str(series_id)
        event["series_slug"] = raw_event.get("seriesSlug")
        key, action = registry.upsert_event(
            event,
            station_id=station.station_id,
            profile_id=profile.profile_id,
            profile_version=profile.version,
            raw_sha256=None,
        )
        counts[action] += 1
        counts["outcomes"] += registry.upsert_outcomes(key, event["markets"])
        if event["closed"]:
            counts["settlements"] += registry.upsert_settlement(
                key, event["markets"], closed=True
            )

    for resp in client.responses[calls_before:]:
        registry.register_raw(resp, source="polymarket", product="gamma_events")
    return counts
