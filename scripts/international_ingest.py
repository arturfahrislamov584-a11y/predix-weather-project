"""Загрузка контрактов международной серии Wellington (NZWN, °C) в реестр."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from predix.audit.http import HttpClient  # noqa: E402
from predix.ingestion.contracts import ingest_contracts  # noqa: E402
from predix.rules.loader import load_profile, load_station  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402


def main() -> None:
    registry = Registry(ROOT / "data" / "predix.db")
    station = load_station(ROOT / "configs" / "stations" / "nzwn.yaml")
    profile = load_profile(ROOT / "configs" / "resolution_profiles" / "nzwn_daily_max_v1.yaml").profile
    client = HttpClient(raw_dir=ROOT / "data" / "raw")
    out = ingest_contracts(
        client, registry, station=station, profile=profile, series_id=10902, max_events=30
    )
    print("ingest:", json.dumps(out, ensure_ascii=False, default=str))
    row = registry.conn.execute(
        "SELECT COUNT(*) AS n, MIN(end_at) AS t0, MAX(end_at) AS t1 FROM events WHERE station_id='NZWN'"
    ).fetchone()
    print("events NZWN:", dict(row))
    rows = registry.conn.execute(
        "SELECT COUNT(*) AS n, SUM(CASE WHEN lower IS NOT NULL OR upper IS NOT NULL THEN 1 ELSE 0 END) AS parsed, "
        "GROUP_CONCAT(DISTINCT unit) AS units FROM outcomes WHERE event_id IN (SELECT event_id FROM events WHERE station_id='NZWN')"
    ).fetchone()
    print("outcomes NZWN:", dict(rows))
    for r in registry.conn.execute(
        "SELECT o.event_id, o.label, o.lower, o.upper, o.lower_inclusive, o.upper_inclusive, o.unit "
        "FROM outcomes o JOIN events e ON e.event_id=o.event_id WHERE e.station_id='NZWN' "
        "ORDER BY e.end_at DESC, o.sort_order LIMIT 13"
    ):
        print(dict(r))
    registry.close()


if __name__ == "__main__":
    main()
