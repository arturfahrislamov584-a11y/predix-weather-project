"""Сборка инвесторской страницы сайта Predix Weather: site/investors.html.

Шаблон — scripts/investor_template.html (тёмный «метео-терминал», Chart.js + GSAP + ползунки).
Данные подставляются JSON-блоком `window.DATA = ...` из реальных артефактов проекта:
data/eval/mvp_multi_city.json, data/audit/rules_cities.json, последнее решение из data/decisions/*.json,
reports/landscape/weather_series.csv, счётчики data/predix.db.
"""
from __future__ import annotations

import csv
import glob
import json
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "scripts" / "investor_template.html"
OUT = ROOT / "site" / "investors.html"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _load_db_counts() -> dict:
    out: dict = {}
    db = ROOT / "data" / "predix.db"
    if not db.exists():
        return out
    try:
        con = sqlite3.connect(str(db))
        for t in ("market_snapshots", "market_trades", "market_price_points"):
            try:
                out[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except Exception:  # noqa: BLE001
                pass
        con.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def build_data() -> dict:
    multi = _load(ROOT / "data" / "eval" / "mvp_multi_city.json")
    pooled = multi["pooled"]
    rules = _load(ROOT / "data" / "audit" / "rules_cities.json")["totals"]
    decision_files = sorted(glob.glob(str(ROOT / "data" / "decisions" / "decision-*.json")))
    decision = _load(Path(decision_files[-1])) if decision_files else None
    counts = _load_db_counts()
    series_rows = list(
        csv.DictReader((ROOT / "reports" / "landscape" / "weather_series.csv").open(encoding="utf-8-sig"))
    )
    kinds = Counter(r["kind"] for r in series_rows)

    trade = None
    if decision and decision.get("order"):
        order = decision["order"]
        ch = next(
            (r for r in decision.get("rows", []) if r.get("outcome_id") == decision.get("chosen_outcome_id")),
            None,
        )
        filled = int(order.get("filled") or 0)
        total_cost = float(order.get("total_cost") or 0)
        profit = float(filled) - total_cost
        trade = {
            "label": str((ch or {}).get("label") or "60°F to 61°F").replace(" to ", "–"),
            "prob": round(float(((ch or {}).get("prob") or 0)) * 100, 1),
            "ask_c": round(float((((ch or {}).get("market") or {}).get("best_ask")) or 0) * 100, 1),
            "filled": filled,
            "vwap": round(float(order.get("vwap") or 0), 4),
            "cost": round(total_cost, 2),
            "profit": round(profit, 2),
            "ev": round(float(((ch or {}).get("valuation") or {}).get("ev") or 0), 2),
        }

    return {
        "n_series": sum(kinds.values()),
        "kinds": {
            "max": kinds.get("daily_max_temp", 0),
            "min": kinds.get("daily_min_temp", 0),
            "rain": kinds.get("rain", 0),
            "climate": kinds.get("climate", 0),
            "hurricane": kinds.get("hurricane", 0),
        },
        "cities": pooled.get("cities"),
        "events": pooled.get("events"),
        "market_brier": pooled.get("market_brier"),
        "ens_brier": pooled.get("ens_brier"),
        "clim_brier": pooled.get("clim_brier"),
        "clim_mae": pooled.get("clim_mae"),
        "nwp_mae": pooled.get("nwp_mae"),
        "nwp_bias": pooled.get("nwp_bias_mae"),
        "rules_share": round(float(rules.get("agreement_share") or 0) * 100, 1),
        "snapshots": counts.get("market_snapshots", 0),
        "trades": counts.get("market_trades", 0),
        "points": counts.get("market_price_points", 0),
        "trade": trade,
    }


def _data_uri(path: Path) -> str:
    import base64

    return "data:font/woff2;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _inline_assets(html: str) -> str:
    """Встроить локальные шрифты и библиотеки, чтобы investors.html был автономным файлом."""
    import re

    css_path = ROOT / "site" / "assets" / "fonts.css"
    css = css_path.read_text(encoding="utf-8")
    for name in sorted(set(re.findall(r"fonts/([\w\-]+\.woff2)", css))):
        css = css.replace(f"fonts/{name}", _data_uri(css_path.parent / "fonts" / name))
    html = html.replace('<link rel="stylesheet" href="assets/fonts.css">', f"<style>\n{css}\n</style>")
    for name in ("chart.umd.min.js", "gsap.min.js", "ScrollTrigger.min.js"):
        tag = f'<script src="vendor/{name}"></script>'
        js = (ROOT / "site" / "vendor" / name).read_text(encoding="utf-8")
        js = js.replace("</script>", "<\\/script>")
        html = html.replace(tag, f"<script>\n{js}\n</script>")
    return html


def build() -> Path:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    data = build_data()
    html = tpl.replace("/*__DATA__*/{}", json.dumps(data, ensure_ascii=False))
    html = _inline_assets(html)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    return OUT


if __name__ == "__main__":
    path = build()
    print("written:", path, path.stat().st_size)
