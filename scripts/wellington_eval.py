"""Оценка MVP для Wellington (NZWN, °C) → data/eval/mvp_nzwn.json + reports/eval/mvp_nzwn.md."""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from predix.models.mvp import evaluate_mvp, render_mvp_report  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402


def main() -> None:
    reg = Registry(ROOT / "data" / "predix.db")
    res = evaluate_mvp(
        reg, station_id="NZWN", timezone_name="Pacific/Auckland",
        start=date(2026, 11, 24), end=date(2026, 12, 23),
        train_start=date(2026, 10, 1), model="ecmwf_ifs", second_model="gfs_global",
    )
    (ROOT / "data" / "eval").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "eval" / "mvp_nzwn.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (ROOT / "reports" / "eval").mkdir(parents=True, exist_ok=True)
    (ROOT / "reports" / "eval" / "mvp_nzwn.md").write_text(render_mvp_report(res), encoding="utf-8")
    m = res.get("metrics", {})
    mk = res.get("market", {})
    ds = res.get("dataset", {})
    brief = {
        "rows": ds.get("rows_used"),
        "events_in_window": ds.get("events_in_window"),
        "events_with_actual": ds.get("events_with_actual"),
        "events_with_forecast": ds.get("events_with_forecast"),
        "metrics": {k: (v.get("brier") if isinstance(v, dict) else v) for k, v in m.items()},
    }
    if isinstance(mk, dict):
        brief["market"] = {k: mk.get(k) for k in ("n_events", "market_brier") if k in mk}
    print(json.dumps(brief, ensure_ascii=False, default=str)[:1200])
    reg.close()


if __name__ == "__main__":
    main()
