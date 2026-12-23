"""Загрузка прогнозов Open-Meteo (ECMWF IFS + GFS) для Wellington (NZWN)."""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from multicity_ingest import ingest_city_forecasts  # noqa: E402
from predix.audit.http import HttpClient  # noqa: E402
from predix.rules.loader import load_station  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402


def main() -> None:
    registry = Registry(ROOT / "data" / "predix.db")
    station = load_station(ROOT / "configs" / "stations" / "nzwn.yaml")
    raw_client = HttpClient(raw_dir=ROOT / "data" / "raw")
    out = ingest_city_forecasts(
        registry, raw_client, station, date(2026, 10, 1), date(2026, 12, 23),
        ("ecmwf_ifs", "gfs_global"),
    )
    print("forecasts NZWN:", json.dumps(out, ensure_ascii=False, default=str))
    registry.close()


if __name__ == "__main__":
    main()
