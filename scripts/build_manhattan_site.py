"""Сборка страницы Manhattan: site/manhattan.html (план — design/MANHATTAN_PLAN.md, макет №2).

Шаблон — scripts/manhattan_template.html (светлая editorial-тема «бумага/медь/сланец»,
Literata + Manrope, Chart.js + GSAP + ползунки). Данные подставляются из реальных артефактов:
data/eval/mvp_multi_city.json, data/audit/rules_cities.json, reports/landscape/weather_series.csv.
Панорама героя — manhattan-pano.jpg. Все шрифты, библиотеки и изображение встраиваются в файл.
"""
from __future__ import annotations

import base64
import csv
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "scripts" / "manhattan_template.html"
OUT = ROOT / "site" / "manhattan.html"
PANO = ROOT / "manhattan-pano.jpg"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def build_data() -> dict:
    multi = _load(ROOT / "data" / "eval" / "mvp_multi_city.json")
    pooled = multi["pooled"]
    params = multi["params"]
    rules = _load(ROOT / "data" / "audit" / "rules_cities.json")["totals"]
    series_rows = list(
        csv.DictReader((ROOT / "reports" / "landscape" / "weather_series.csv").open(encoding="utf-8-sig"))
    )
    kinds = Counter(r["kind"] for r in series_rows)
    start = params["start"][8:10] + "." + params["start"][5:7]
    end = params["end"][8:10] + "." + params["end"][5:7] + "." + params["end"][:4]
    return {
        "cities": str(pooled["cities"]),
        "events": str(pooled["events"]),
        "period": f"{start}–{end}",
        "market_brier": f"{pooled['market_brier']:.2f}".replace(".", ","),
        "ens_brier": f"{pooled['ens_brier']:.2f}".replace(".", ","),
        "clim_brier": f"{pooled['clim_brier']:.2f}".replace(".", ","),
        "clim_mae": f"{pooled['clim_mae']:.1f}".replace(".", ","),
        "nwp_mae": f"{pooled['nwp_mae']:.1f}".replace(".", ","),
        "nwp_corr_mae": f"{pooled['nwp_bias_mae']:.1f}".replace(".", ","),
        "market_brier_n": f"{pooled['market_brier']:.2f}",
        "ens_brier_n": f"{pooled['ens_brier']:.2f}",
        "clim_brier_n": f"{pooled['clim_brier']:.2f}",
        "clim_mae_n": f"{pooled['clim_mae']:.1f}",
        "nwp_mae_n": f"{pooled['nwp_mae']:.1f}",
        "nwp_corr_mae_n": f"{pooled['nwp_bias_mae']:.1f}",
        "n_series": str(sum(kinds.values())),
        "kind_max": str(kinds.get("daily_max_temp", 0)),
        "kind_min": str(kinds.get("daily_min_temp", 0)),
        "kind_rain": str(kinds.get("rain", 0)),
        "kind_climate": str(kinds.get("climate", 0)),
        "kind_hurricane": str(kinds.get("hurricane", 0)),
        "rules_share": f"{float(rules.get('agreement_share') or 0) * 100:.1f}".replace(".", ","),
    }


def _data_uri(path: Path, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _fonts_css() -> str:
    base = ROOT / "site" / "assets"
    css = (base / "fonts.css").read_text(encoding="utf-8") + "\n" + (base / "manhattan-fonts.css").read_text(encoding="utf-8")
    blocks = re.split(r"(?=@font-face)", css)
    keep = [b for b in blocks if "@font-face" in b and ("'Manrope'" in b or "'Literata'" in b)]
    css = "".join(keep)
    names = sorted(set(re.findall(r"fonts/([\w\-.]+\.woff2)", css)))
    for name in names:
        uri = _data_uri(base / "fonts" / name, "font/woff2")
        css = re.sub(rf"url\(['\"]?fonts/{re.escape(name)}['\"]?\)", f"url({uri})", css)
    return css


def build() -> Path:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    for key, value in build_data().items():
        tpl = tpl.replace("{{" + key + "}}", value)
    tpl = tpl.replace("/*__FONTS__*/", _fonts_css())
    tpl = tpl.replace("__PANO__", _data_uri(PANO, "image/jpeg"))
    for token, name in (
        ("/*__CHARTJS__*/", "chart.umd.min.js"),
        ("/*__GSAP__*/", "gsap.min.js"),
        ("/*__SCROLLTRIGGER__*/", "ScrollTrigger.min.js"),
    ):
        js = (ROOT / "site" / "vendor" / name).read_text(encoding="utf-8").replace("</script>", "<\\/script>")
        tpl = tpl.replace(token, js)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(tpl, encoding="utf-8")
    return OUT


if __name__ == "__main__":
    path = build()
    text = path.read_text(encoding="utf-8")
    left = sorted(set(re.findall(r"\{\{[\w]+\}\}", text)))
    print("written:", path, path.stat().st_size, "| unresolved tokens:", left[:10])
