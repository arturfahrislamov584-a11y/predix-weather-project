from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..audit.http import HttpClient
from ..audit.polymarket import (
    fetch_book,
    fetch_price_history,
    fetch_series_events,
    fetch_trades,
    summarize_event,
)
from ..audit.timeutil import iso_utc, parse_utc
from ..storage.registry import Registry


def _trading_event(client: HttpClient, series_id: int, now: datetime) -> dict | None:
    raw_open = fetch_series_events(client, series_id, closed=False, max_events=10)
    open_events = [summarize_event(e) for e in raw_open]
    trading = [e for e in open_events if (parse_utc(e.get("end_date")) or now) > now]
    chosen = (trading or open_events or [None])[0]
    return chosen


def ingest_market_snapshot(
    client: HttpClient, registry: Registry, *, series_id: int, trades_limit: int = 200
) -> dict:
    """Снять текущий стакан YES/NO по всем диапазонам торгующегося события и сделки."""
    now = datetime.now(timezone.utc)
    fetched_at = iso_utc(now)
    chosen = _trading_event(client, series_id, now)
    if chosen is None:
        return {"event": None, "snapshots": 0, "trades": 0}
    event_key = f"polymarket:{chosen['event_id']}"
    counts = {"event": chosen["slug"], "snapshots": 0, "trades": 0}
    for m in chosen["markets"]:
        outcome_id = str(m["market_id"])
        for side, token in (("YES", m.get("token_yes")), ("NO", m.get("token_no"))):
            if not token:
                continue
            try:
                book = fetch_book(client, token)
            except Exception:  # noqa: BLE001
                counts["snapshots_failed"] = counts.get("snapshots_failed", 0) + 1
                continue
            counts["snapshots"] += registry.upsert_market_snapshot(
                event_id=event_key, outcome_id=outcome_id, token_id=token, side=side,
                book=book, fetched_at=fetched_at,
            )
        if m.get("condition_id"):
            try:
                trades = fetch_trades(client, m["condition_id"], limit=trades_limit)
            except Exception:  # noqa: BLE001
                trades = []
            counts["trades"] += registry.insert_trades(trades, event_id=event_key)
    for resp in client.drain_responses():
        registry.register_raw(resp, source="polymarket", product="market_snapshot")
    return counts


def ingest_prices_for_closed(
    client: HttpClient,
    registry: Registry,
    *,
    station_id: str,
    n_events: int,
    decision_hour_local: int = 12,
    decision_offset_days: int = -1,
) -> dict:
    """Запросить цены YES-токенов всех диапазонов на момент решения (as_of) для N последних
    закрытых событий и сохранить точки в market_price_points."""
    tz = ZoneInfo(registry_station_timezone(registry, station_id))
    rows = registry.conn.execute(
        """
        SELECT e.event_id, e.end_at, s.official_winner_outcome_id
        FROM events e JOIN settlements s ON s.event_id = e.event_id AND s.version = 1
        WHERE e.station_id=? AND e.closed=1 AND s.status='RESOLVED'
        ORDER BY e.end_at DESC LIMIT ?
        """,
        (station_id, n_events),
    ).fetchall()
    now = datetime.now(timezone.utc)
    fetched_at = iso_utc(now)
    counts = {"events": 0, "points_new": 0, "points_missing": 0}
    for ev in rows:
        end_dt = parse_utc(ev["end_at"])
        if end_dt is None:
            continue
        day = end_dt.date()
        decision_local = datetime.combine(
            day + timedelta(days=decision_offset_days),
            datetime.min.time().replace(hour=decision_hour_local),
            tzinfo=tz,
        )
        as_of_ts = int(decision_local.timestamp())
        as_of_iso = iso_utc(decision_local.astimezone(timezone.utc))
        outcomes = registry.conn.execute(
            "SELECT outcome_id, token_yes FROM outcomes WHERE event_id=? ORDER BY sort_order",
            (ev["event_id"],),
        ).fetchall()
        counts["events"] += 1
        for o in outcomes:
            if not o["token_yes"]:
                continue
            try:
                ph = fetch_price_history(client, o["token_yes"], as_of=as_of_ts)
            except Exception:  # noqa: BLE001
                counts["points_missing"] += 1
                continue
            data = ph.get("data", []) if isinstance(ph, dict) else []
            raw_sha = client.responses[-1].sha256 if client.responses else None
            if not data:
                counts["points_missing"] += 1
                continue
            point = data[0]
            counts["points_new"] += registry.upsert_price_point(
                token_id=o["token_yes"], event_id=ev["event_id"], outcome_id=o["outcome_id"],
                as_of=as_of_iso, ts=point.get("timestamp"), price=str(point.get("price")),
                resolution_seconds=point.get("resolution_seconds"), fetched_at=fetched_at,
                raw_sha256=raw_sha,
            )
    for resp in client.drain_responses():
        registry.register_raw(resp, source="polymarket", product="prices_history_as_of")
    return counts


def registry_station_timezone(registry: Registry, station_id: str) -> str:
    row = registry.conn.execute(
        "SELECT timezone FROM stations WHERE station_id=?", (station_id,)
    ).fetchone()
    return row["timezone"] if row else "America/New_York"
