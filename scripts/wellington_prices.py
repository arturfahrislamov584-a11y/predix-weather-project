"""Загрузка рыночных цен (price points) по закрытым событиям Wellington (NZWN)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from predix.audit.http import HttpClient  # noqa: E402
from predix.ingestion.markets import ingest_prices_for_closed  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402


def main() -> None:
    reg = Registry(ROOT / "data" / "predix.db")
    client = HttpClient(raw_dir=ROOT / "data" / "raw")
    out = ingest_prices_for_closed(client, reg, station_id="NZWN", n_events=30)
    print("prices NZWN:", json.dumps(out, ensure_ascii=False, default=str))
    reg.close()


if __name__ == "__main__":
    main()
