"""Полный цикл международного города (°C): контракты, факты, прогнозы, цены, аудит, оценка.

Запуск: .venv\\Scripts\\python.exe scripts\\international_city.py <slug> <series_id>
Пример: .venv\\Scripts\\python.exe scripts\\international_city.py rjtt 10740

Ожидает configs/stations/<slug>.yaml и configs/resolution_profiles/<slug>_daily_max_v1.yaml.
"""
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
from predix.audit.rules_audit import audit_station_rules, render_rules_report  # noqa: E402
from predix.ingestion.contracts import ingest_contracts  # noqa: E402
from predix.ingestion.markets import ingest_prices_for_closed  # noqa: E402
from predix.ingestion.observations import ingest_daily_actuals  # noqa: E402
from predix.models.mvp import evaluate_mvp, render_mvp_report  # noqa: E402
from predix.rules.loader import load_profile, load_station  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402

ACTUAL_START = date(2025, 1, 1)
ACTUAL_END = date(2026, 12, 26)
FORECAST_START = date(2026, 10, 1)
FORECAST_END = date(2026, 12, 23)


def main() -> None:
    slug = sys.argv[1]
    series_id = int(sys.argv[2])
    station = load_station(ROOT / "configs" / "stations" / f"{slug}.yaml")
    profile = load_profile(
        ROOT / "configs" / "resolution_profiles" / f"{slug}_daily_max_v1.yaml"
    ).profile
    sid, tz = station.station_id, station.timezone
    reg = Registry(ROOT / "data" / "predix.db")
    out: dict = {"station_id": sid, "series_id": series_id}

    client = HttpClient(raw_dir=ROOT / "data" / "raw")
    out["contracts"] = ingest_contracts(
        client, reg, station=station, profile=profile, series_id=series_id, max_events=30
    )

    iem = HttpClient(raw_dir=ROOT / "data" / "raw", timeout=150.0, retries=4, backoff=3.0, min_interval=2.0)
    out["actuals"] = ingest_daily_actuals(
        reg, iem, station_code=sid, station_id=sid, timezone_name=tz,
        start=ACTUAL_START, end=ACTUAL_END,
    )

    fc = HttpClient(raw_dir=ROOT / "data" / "raw")
    out["forecasts"] = ingest_city_forecasts(
        reg, fc, station, FORECAST_START, FORECAST_END, ("ecmwf_ifs", "gfs_global")
    )

    price_client = HttpClient(raw_dir=ROOT / "data" / "raw")
    out["prices"] = ingest_prices_for_closed(price_client, reg, station_id=sid, n_events=30)

    res = audit_station_rules(reg, sid, tz)
    res["name"] = station.name
    report = {
        "method": (
            f"{sid} (°C): подписи диапазонов из реестра (outcomes) проверяются check_partition(precision=0); "
            "факт — суточный максимум IEM ASOS, переведённый °F→°C для °C-исходов; сверка с official_winner_outcome_id."
        ),
        "totals": {
            "stations": 1, "events": res["events"], "partition_ok": res["partition_ok"],
            "compared": res["compared"], "agree": res["agree"], "other_station": res["other_station"],
            "agreement_share": res["agreement_share"],
        },
        "stations": [res],
    }
    (ROOT / "data" / "audit").mkdir(parents=True, exist_ok=True)
    (ROOT / "reports" / "audit").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "audit" / f"rules_{slug}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (ROOT / "reports" / "audit" / f"rules_{slug}.md").write_text(
        render_rules_report(report), encoding="utf-8")
    out["audit"] = {k: res.get(k) for k in (
        "events", "partition_ok", "compared", "agree", "disagree", "missing_actual",
        "other_station", "agreement_share", "period")}

    row = reg.conn.execute(
        "SELECT MIN(end_at) AS t0, MAX(end_at) AS t1 FROM events WHERE station_id=? AND closed=1 AND end_at IS NOT NULL",
        (sid,),
    ).fetchone()
    eval_start = date.fromisoformat(row["t0"][:10]) if row and row["t0"] else date(2026, 11, 24)
    eval_end = date.fromisoformat(row["t1"][:10]) if row and row["t1"] else date(2026, 12, 23)
    ev = evaluate_mvp(
        reg, station_id=sid, timezone_name=tz, start=eval_start, end=eval_end,
        train_start=FORECAST_START, model="ecmwf_ifs", second_model="gfs_global",
    )
    (ROOT / "data" / "eval").mkdir(parents=True, exist_ok=True)
    (ROOT / "reports" / "eval").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "eval" / f"mvp_{slug}.json").write_text(
        json.dumps(ev, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (ROOT / "reports" / "eval" / f"mvp_{slug}.md").write_text(render_mvp_report(ev), encoding="utf-8")
    m = ev.get("metrics") or {}
    mk = ev.get("market") or {}
    out["eval"] = {
        "window": [eval_start.isoformat(), eval_end.isoformat()],
        "rows": ev["dataset"]["rows_used"],
        "with_actual": ev["dataset"]["events_with_actual"],
        "with_forecast": ev["dataset"]["events_with_forecast"],
        "brier": {k: ((m.get(k) or {}).get("brier") if isinstance(m.get(k), dict) else m.get(k))
                  for k in ("clim", "nwp", "nwp2", "ens")},
        "market_n": mk.get("n_events"),
    }
    print(json.dumps(out, ensure_ascii=False, default=str))
    reg.close()


if __name__ == "__main__":
    main()
