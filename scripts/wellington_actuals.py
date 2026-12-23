"""Загрузка суточных фактических максимумов NZWN (IEM ASOS) и пробный аудит."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from predix.audit.http import HttpClient  # noqa: E402
from predix.ingestion.observations import ingest_daily_actuals  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402


def main() -> None:
    registry = Registry(ROOT / "data" / "predix.db")
    client = HttpClient(raw_dir=ROOT / "data" / "raw", timeout=150.0, retries=4, backoff=3.0, min_interval=2.0)
    out = ingest_daily_actuals(
        registry, client, station_code="NZWN", station_id="NZWN",
        timezone_name="Pacific/Auckland", start=date(2026, 11, 1), end=date(2026, 12, 26),
    )
    print("daily_actuals NZWN:", out)
    rows = registry.conn.execute(
        "SELECT date, tmax_f, n_values, max_time_local FROM daily_actuals WHERE station_id='NZWN' ORDER BY date"
    ).fetchall()
    print("sample:", [dict(r) for r in rows[:3]], "...", [dict(r) for r in rows[-3:]], "n=", len(rows))
    registry.close()


if __name__ == "__main__":
    main()
