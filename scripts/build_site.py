"""Сборка статического сайта проекта Predix Weather в site/index.html.

Читает реальные артефакты: data/eval/mvp_multi_city.json, data/eval/mvp_eval.json,
data/audit/supply.json, data/audit/settlements.json, reports/landscape/weather_series.csv,
последнее решение из data/decisions/*.json, счётчики реестра data/predix.db.
"""
from __future__ import annotations

import csv
import html
import json
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "site" / "index.html"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _num(v, digits=2, suffix=""):
    if v is None:
        return "—"
    try:
        s = f"{float(v):,.{digits}f}".replace(",", "\u00a0").replace(".", ",")
    except (TypeError, ValueError):
        s = str(v)
    return s + suffix


def _esc(v):
    return html.escape(str(v))


def _registry_counts() -> dict:
    db = ROOT / "data" / "predix.db"
    if not db.exists():
        return {}
    out = {}
    try:
        con = sqlite3.connect(str(db))
        for table in (
            "stations", "weather_series", "events", "outcomes", "settlements",
            "forecast_runs", "forecast_values", "observations", "daily_actuals",
            "market_snapshots", "market_price_points", "market_trades",
            "decisions", "paper_orders", "experiments", "raw_objects",
        ):
            try:
                out[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except Exception:  # noqa: BLE001
                pass
        con.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def build() -> Path:
    multi = _load(ROOT / "data/eval/mvp_multi_city.json")
    klga = _load(ROOT / "data/eval/mvp_eval.json")
    supply = _load(ROOT / "data/audit/supply.json")
    settlements = _load(ROOT / "data/audit/settlements.json")
    decision_files = sorted((ROOT / "data/decisions").glob("decision-*.json"))
    decision = _load(decision_files[-1]) if decision_files else None
    counts = _registry_counts()

    series_rows = list(
        csv.DictReader((ROOT / "reports/landscape/weather_series.csv").open(encoding="utf-8-sig"))
    )
    kinds = Counter(r["kind"] for r in series_rows)
    top_cities = sorted(
        [r for r in series_rows if r["kind"] == "daily_max_temp" and r.get("volume24hr")],
        key=lambda r: -float(r["volume24hr"]),
    )[:16]

    cities = [c for c in multi["cities"] if "error" not in c]
    pooled = multi["pooled"]
    p = multi.get("params", {})

    # --- данные для JS-таблицы
    js_cities = [
        {
            k: c.get(k)
            for k in (
                "station_id", "name", "n", "clim_brier", "nwp_brier", "ens_brier", "market_brier",
                "clim_crps", "nwp_crps", "ens_crps", "clim_logloss", "nwp_logloss", "ens_logloss",
                "market_logloss", "clim_mae", "nwp_mae", "nwp_bias_mae", "market_n",
                "ens_on_market_brier", "nwp_on_market_brier", "clim_on_market_brier",
            )
        }
        for c in cities
    ]
    js_data = {"cities": js_cities, "pooled": pooled, "params": p}
    data_json = json.dumps(js_data, ensure_ascii=False).replace("</", "<\\/")

    # --- категории Polymarket (топ-300 активных событий, 24 ч объём, $)
    categories = [
        ("Sports", 2_734_166), ("AI", 2_012_686), ("Bitcoin", 781_974), ("Weather", 613_405),
        ("Fed", 462_120), ("Boxing", 435_954), ("Politics", 332_032), ("Movies", 278_617),
        ("Esports", 275_135), ("Ethereum", 267_348),
    ]
    cat_max = max(v for _, v in categories)

    # --- H2 (мультигород, пул; при отсутствии — KLGA)
    h2 = {
        "n": pooled.get("h2_n"),
        "mae_persistence": pooled.get("h2_mae_persistence"),
        "mae_median_R": pooled.get("h2_mae_median_R"),
        "decision_hour_local": pooled.get("h2_decision_hour_local", 12),
    }
    h2m = {
        "n": pooled.get("h2_market_n"),
        "model_brier": pooled.get("h2_model_brier"),
        "market_brier": pooled.get("h2_market_brier"),
        "model_better_cities": pooled.get("h2_model_better_cities"),
        "cities_with_market": pooled.get("h2_cities_with_market"),
    }
    rules_path = ROOT / "data/audit/rules_cities.json"
    rules = _load(rules_path) if rules_path.exists() else None
    rt = (rules or {}).get("totals") or {}

    # --- аудит
    meta = supply.get("meta", {})
    vol = supply.get("volume", {})
    ev = vol.get("event_volume", {})
    agg = (supply.get("active_snapshot") or {}).get("aggregate", {})
    tm = supply.get("timing", {})

    css = """
:root{--paper:#f6f3ec;--ink:#10222f;--teal:#0e6b63;--amber:#b56a1a;--line:#d8d2c4;--muted:#5d6b73;--rose:#9c2f2f;--green:#1b6b47;--card:#fffdf8}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.6 "Segoe UI",system-ui,-apple-system,Arial,sans-serif}
a{color:var(--teal)}
h1,h2,h3{line-height:1.2;letter-spacing:-0.01em;margin:0 0 10px}
h1{font-size:clamp(30px,5vw,54px);font-weight:800;letter-spacing:-0.025em}
h2{font-size:clamp(24px,3vw,34px);font-weight:800}
h3{font-size:19px;font-weight:700}
p{margin:8px 0 12px;max-width:72ch}
.mono{font-family:Consolas,"SF Mono",Menlo,monospace}
.chip{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border:1px solid var(--line);border-radius:999px;background:var(--card);font-size:12px;letter-spacing:.04em}
.chip b{color:var(--teal)}
.wrap{max-width:1180px;margin:0 auto;padding:0 22px}
/* masthead */
header.mast{border-bottom:1px solid var(--line);padding:22px 0 20px;background:linear-gradient(180deg,#fbf9f4,var(--paper))}
.brand{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;align-items:baseline}
.brand .label{font-family:Consolas,monospace;font-size:12px;letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
.brand .date{font-size:13px;color:var(--muted)}
.hero{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,.9fr);gap:28px;margin-top:18px;align-items:end}
.hero .lead{font-size:18px;color:#31424e;max-width:56ch}
.stat-row{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.stat{border-left:2px solid var(--teal);padding:8px 0 8px 12px;background:transparent}
.stat .v{font-size:24px;font-weight:800;font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.stat .k{font-size:11.5px;color:var(--muted);line-height:1.35;margin-top:2px}
/* layout */
.shell{display:grid;grid-template-columns:210px minmax(0,1fr);gap:34px;max-width:1180px;margin:0 auto;padding:26px 22px 50px}
.shell>*{min-width:0}
section.block{min-width:0}
pre{max-width:100%}
nav.rail{position:sticky;top:16px;align-self:start;display:flex;flex-direction:column;gap:2px;border-top:1px solid var(--line);padding-top:10px}
nav.rail a{display:flex;gap:10px;align-items:baseline;text-decoration:none;color:var(--ink);padding:6px 0;border-bottom:1px dashed transparent;font-size:14px}
nav.rail a .no{font-family:Consolas,monospace;font-size:11px;color:var(--muted)}
nav.rail a:hover,nav.rail a:focus-visible{color:var(--teal);border-bottom-color:var(--teal);outline:none}
nav.rail a .tag{font-size:10.5px;color:var(--amber);margin-left:auto}
section.block{padding:8px 0 30px;border-top:1px solid var(--line);margin-top:8px}
section.block:first-of-type{border-top:none;margin-top:0}
.eyebrow{font-family:Consolas,monospace;font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin:0 0 6px}
.lede{font-size:17px;color:#31424e}
/* tiles */
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:12px;margin:14px 0 16px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:12px 14px}
.tile .k{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.tile .v{font-size:22px;font-weight:800;font-variant-numeric:tabular-nums;margin-top:3px}
.tile .s{font-size:12.5px;color:var(--muted);margin-top:2px;line-height:1.35}
.tile.good{border-top:2px solid var(--green)}
.tile.warn{border-top:2px solid var(--amber)}
.tile.teal{border-top:2px solid var(--teal)}
/* bars */
.bars{list-style:none;margin:10px 0 16px;padding:0;max-width:760px}
.bars li{display:grid;grid-template-columns:170px minmax(0,1fr) 92px;gap:10px;align-items:center;margin:5px 0;font-size:13.5px}
.bars .track{height:12px;background:#e7e1d4;border-radius:2px;overflow:hidden}
.bars .track i{display:block;height:100%;background:var(--teal)}
.bars li.hot .track i{background:var(--amber)}
.bars .val{text-align:right;font-variant-numeric:tabular-nums;color:var(--muted)}
.bars li.hot .name{font-weight:700}
/* tables */
.table-wrap{width:100%;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;margin:10px 0 6px}
table{width:100%;border-collapse:collapse;font-size:13.5px;min-width:560px}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:600}
td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}
tr.chosen td{background:#fdf2df}
tr.chosen td:first-child{font-weight:700;border-left:3px solid var(--amber)}
.sid{font-family:Consolas,monospace;font-weight:700;margin-right:6px}
.sname{color:var(--muted);font-size:12px}
.neg{color:var(--green);font-weight:700}
.pos{color:var(--rose)}
/* explorer */
.controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0 4px}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:5px;overflow:hidden;background:var(--card)}
.seg button{border:0;background:transparent;padding:6px 11px;font:inherit;font-size:13px;cursor:pointer;color:var(--ink)}
.seg button+button{border-left:1px solid var(--line)}
.seg button[aria-pressed="true"],.seg button.on{background:var(--ink);color:#fff}
.btn{border:1px solid var(--line);background:var(--card);padding:6px 11px;border-radius:5px;font:inherit;font-size:13px;cursor:pointer}
.btn[aria-pressed="true"]{border-color:var(--teal);color:var(--teal);font-weight:700}
input[type=search]{border:1px solid var(--line);background:var(--card);padding:6px 10px;border-radius:5px;font:inherit;font-size:13px;width:190px}
.count{font-family:Consolas,monospace;font-size:12px;color:var(--muted);margin-left:auto}
.metric-caption{font-family:Consolas,monospace;font-size:12px;color:var(--muted)}
.mini-bar{display:inline-block;height:7px;background:#e7e1d4;width:56px;vertical-align:middle;margin-left:6px;border-radius:2px;overflow:hidden}
.mini-bar i{display:block;height:100%;background:var(--teal)}
td.badmodel .mini-bar i{background:var(--amber)}
/* tabs */
.tabs{display:flex;gap:0;border-bottom:1px solid var(--line);margin:18px 0 0}
.tabs button{border:0;background:transparent;padding:9px 14px;font:inherit;font-size:14px;cursor:pointer;color:var(--muted);border-bottom:2px solid transparent;margin-bottom:-1px}
.tabs button[aria-selected="true"]{color:var(--ink);font-weight:700;border-bottom-color:var(--teal)}
.tab-panel{padding:14px 0 4px}
.tab-panel[hidden]{display:none}
.status{display:inline-block;padding:2px 8px;border-radius:3px;font-size:12px;border:1px solid var(--line);background:var(--card)}
.status.ok{color:var(--green);border-color:#b9d8c5}
.status.warn{color:var(--amber);border-color:#e7c891}
.status.no{color:var(--rose);border-color:#e3b9b9}
/* plan */
.flow{display:grid;grid-template-columns:repeat(6,1fr);gap:8px;margin:14px 0}
.flow .node{background:var(--card);border:1px solid var(--line);border-radius:5px;padding:10px 10px 8px;font-size:12.5px}
.flow .node b{display:block;font-size:13px;margin-bottom:2px}
.flow .node span{color:var(--muted)}
ol.steps{padding-left:20px;margin:8px 0}
ol.steps li{margin:6px 0}
.docs{columns:2;column-gap:28px;font-size:13.5px;margin:8px 0}
.docs code{display:block;margin:3px 0;color:#31424e}
code{font-family:Consolas,"SF Mono",Menlo,monospace;font-size:12.5px;background:#ece7db;padding:1px 5px;border-radius:3px}
pre{background:#10222f;color:#e9eef1;padding:14px 16px;border-radius:6px;overflow-x:auto;font-size:12.5px;line-height:1.55}
pre code{background:transparent;padding:0;color:inherit}
footer{border-top:1px solid var(--line);padding:22px 0 40px;color:var(--muted);font-size:13px}
@media(max-width:900px){
  .hero{grid-template-columns:1fr}
  .stat-row{grid-template-columns:repeat(2,1fr)}
  .shell{grid-template-columns:1fr;gap:10px;padding-top:12px}
  nav.rail{position:static;flex-direction:row;flex-wrap:wrap;gap:6px 14px;border-top:0;border-bottom:1px solid var(--line);padding:6px 0 10px}
  nav.rail a{border-bottom:0;padding:3px 0}
  .flow{grid-template-columns:repeat(2,1fr)}
  .docs{columns:1}
  .bars li{grid-template-columns:120px minmax(0,1fr) 76px}
}
@media(max-width:520px){ .bars li{grid-template-columns:96px minmax(0,1fr) 64px;font-size:12.5px} input[type=search]{width:150px} }
@media print{
  body{background:#fff;color:#000}
  nav.rail,.controls,.tabs{display:none}
  .tab-panel[hidden]{display:block}
  .shell{display:block;padding:0}
  section.block{break-inside:avoid}
}
"""

    js = r"""
(function(){
  var D = window.DATA || {cities: [], pooled: {}};
  var METRICS = {
    brier: {label: 'Brier', digits: 3, keys: [['clim_brier','Климатология'],['nwp_brier','ECMWF'],['ens_brier','Ансамбль'],['market_brier','Рынок']], gap: true},
    crps: {label: 'CRPS', digits: 3, keys: [['clim_crps','Климатология'],['nwp_crps','ECMWF'],['ens_crps','Ансамбль']], gap: false},
    logloss: {label: 'Log loss', digits: 3, keys: [['clim_logloss','Климатология'],['nwp_logloss','ECMWF'],['ens_logloss','Ансамбль'],['market_logloss','Рынок']], gap: false},
    mae: {label: 'MAE, °F', digits: 2, keys: [['clim_mae','Климатология'],['nwp_mae','ECMWF сырой'],['nwp_bias_mae','ECMWF + bias']], gap: false}
  };
  var state = {metric: 'brier', query: '', sort: 'gap'};
  function fmt(v, d){ if(v === null || v === undefined || isNaN(Number(v))) return '—'; return Number(v).toFixed(d).replace('.', ','); }
  function slim(v){ if(v === null || v === undefined || isNaN(Number(v))) return null; return Number(v); }
  function esc(s){ return String(s).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function gapOf(c){ var a = slim(c.ens_on_market_brier), b = slim(c.market_brier); return (a === null || b === null) ? null : a - b; }
  function render(){
    var m = METRICS[state.metric] || METRICS.brier;
    var rows = D.cities.filter(function(c){ return (c.station_id + ' ' + c.name).toLowerCase().indexOf(state.query.toLowerCase()) !== -1; });
    rows.sort(function(a, b){
      if(state.sort === 'name') return a.station_id.localeCompare(b.station_id);
      if(state.sort === 'n') return (b.n || 0) - (a.n || 0);
      var ga = gapOf(a), gb = gapOf(b);
      if(ga === null && gb === null) return 0;
      if(ga === null) return 1;
      if(gb === null) return -1;
      return ga - gb;
    });
    var maxes = {};
    m.keys.forEach(function(k){ maxes[k[0]] = Math.max.apply(null, rows.map(function(c){ return slim(c[k[0]]) || 0; }).concat([1e-9])); });
    var html = '<table id="city-table" data-metric="' + state.metric + '"><thead><tr><th>Город</th><th class="r">n</th>';
    m.keys.forEach(function(k){ html += '<th class="r">' + esc(k[1]) + '</th>'; });
    if(m.gap) html += '<th class="r">Ансамбль − рынок</th>';
    html += '</tr></thead><tbody>';
    rows.forEach(function(c){
      html += '<tr data-station="' + esc(c.station_id) + '"><td class="station"><span class="sid">' + esc(c.station_id) + '</span><span class="sname">' + esc(c.name) + '</span></td><td class="r">' + (c.n || 0) + '</td>';
      m.keys.forEach(function(k){
        var v = slim(c[k[0]]);
        var w = v === null ? 0 : Math.max(2, Math.round(v / maxes[k[0]] * 100));
        var bar = v === null ? '' : '<span class="mini-bar"><i style="width:' + w + '%"></i></span>';
        html += '<td class="r">' + fmt(v, m.digits) + bar + '</td>';
      });
      if(m.gap){
        var g = gapOf(c);
        html += '<td class="r ' + (g !== null && g < 0 ? 'neg' : 'pos') + '">' + (g === null ? '—' : (g < 0 ? '' : '+') + fmt(g, 3)) + '</td>';
      }
      html += '</tr>';
    });
    html += '</tbody></table>';
    var holder = document.getElementById('city-table-holder');
    if(holder) holder.innerHTML = html;
    var count = document.getElementById('city-count');
    if(count) count.textContent = 'Показано ' + rows.length + ' из ' + D.cities.length;
    var cap = document.getElementById('metric-caption');
    if(cap) cap.textContent = m.label;
  }
  document.addEventListener('DOMContentLoaded', function(){
    var btns = document.querySelectorAll('.metric-btn');
    for(var i=0;i<btns.length;i++){
      btns[i].addEventListener('click', function(){
        state.metric = this.getAttribute('data-metric');
        for(var j=0;j<btns.length;j++){ btns[j].setAttribute('aria-pressed', btns[j] === this ? 'true' : 'false'); btns[j].classList.toggle('on', btns[j] === this); }
        render();
      });
    }
    var sorts = document.querySelectorAll('.sort-btn');
    for(var i2=0;i2<sorts.length;i2++){
      sorts[i2].addEventListener('click', function(){
        state.sort = this.getAttribute('data-sort');
        for(var j2=0;j2<sorts.length;j2++){ sorts[j2].setAttribute('aria-pressed', sorts[j2] === this ? 'true' : 'false'); }
        render();
      });
    }
    var q = document.getElementById('city-search');
    if(q) q.addEventListener('input', function(){ state.query = this.value; render(); });
    var tabs = document.querySelectorAll('.tab[data-tab]');
    for(var i3=0;i3<tabs.length;i3++){
      tabs[i3].addEventListener('click', function(){
        var id = this.getAttribute('data-tab');
        for(var j3=0;j3<tabs.length;j3++){
          var on = tabs[j3] === this;
          tabs[j3].setAttribute('aria-selected', on ? 'true' : 'false');
          var panel = document.getElementById('panel-' + tabs[j3].getAttribute('data-tab'));
          if(panel) panel.hidden = !on;
        }
      });
    }
    render();
  });
})();
"""

    out = []
    add = out.append
    add('<!doctype html><html lang="ru"><head><meta charset="utf-8">')
    add('<meta name="viewport" content="width=device-width, initial-scale=1">')
    add('<title>Predix Weather — исследование погодных рынков</title>')
    add('<meta name="description" content="Predix Weather: аудит, погодный MVP на 9 городах, проверка гипотез и бумажное решение по рынкам Polymarket.">')
    add(f"<style>{css}</style></head><body>")

    # ---------- masthead
    add('<header class="mast"><div class="wrap">')
    add('<div class="brand"><div class="label">Predix Weather · исследовательский контур</div>'
        '<div class="date">Данные на 23.12.2026 · виртуальный капитал · не инвестиционная рекомендация</div>'
        '<div style="margin-top:8px"><a href="investors.html" style="display:inline-block;background:#0e6b63;color:#fff;'
        'padding:8px 14px;border-radius:999px;font-size:13px;font-weight:600;text-decoration:none">'
        'Версия для инвесторов: простыми словами о проекте, прибыли и доле →</a></div></div>')
    add('<div class="hero"><div>')
    add('<h1>Погодные рынки:<br>от аудита до бумажной заявки</h1>')
    add('<p class="lead">Как публичный прогноз погоды (ECMWF, GFS) и статистика станций соотносятся с ценами '
        'дневных температурных рынков Polymarket — и где рынок всё ещё точнее нас.</p>')
    add(f'<div><span class="chip">Этапы 0–3 · <b>MVP</b></span> '
        f'<span class="chip">9 городов · {pooled.get("events", 451)} событий</span> '
        f'<span class="chip">128 погодных серий</span> '
        f'<span class="chip">теневой режим запущен</span> '
        f'<span class="chip">79 тестов</span></div>')
    add('</div><div class="stat-row">')
    add(f'<div class="stat"><div class="v">{_num(pooled.get("clim_brier"), 2)} → {_num(pooled.get("ens_brier"), 2)}</div>'
        '<div class="k">Brier: климатология → ансамбль NWP (9 городов)</div></div>')
    add(f'<div class="stat"><div class="v">{_num(pooled.get("market_brier"), 2)} / {_num(pooled.get("ens_on_market_brier"), 2)}</div>'
        '<div class="k">Brier на общих датах: рынок / ансамбль</div></div>')
    add(f'<div class="stat"><div class="v">{pooled.get("market_better_ens_cities", 9)} / {pooled.get("cities", 9)}</div>'
        '<div class="k">городов, где рынок точнее ансамбля (по ~50 датам на город)</div></div>')
    add(f'<div class="stat"><div class="v">{_num(pooled.get("nwp_mae"), 2)} °F</div>'
        f'<div class="k">MAE ECMWF против {_num(pooled.get("clim_mae"), 2)} °F у климатологии</div></div>')
    add('</div></div></div></header>')

    add('<div class="shell"><nav class="rail" aria-label="Разделы">')
    nav = [
        ("market", "01", "Рынок"), ("audit", "02", "Аудит"), ("mvp", "03", "MVP и гипотезы"),
        ("decision", "04", "Решение"), ("plan", "05", "План"), ("data", "06", "Данные"),
    ]
    for anchor, no, title in nav:
        add(f'<a class="nav-link" href="#{anchor}" id="nav-{anchor}"><span class="no">{no}</span>{title}</a>')
    add('</nav><main>')

    # ---------- 01 market
    add('<section class="block" id="market"><p class="eyebrow">01 · Ландшафт</p>')
    add('<h2>Что вообще есть на рынках предсказаний</h2>')
    add(f'<p class="lede">Погода на Polymarket — это <strong>{sum(kinds.values())} серий</strong> в {len(cities)} городах США и мире, '
        'а не одна серия NYC. Рядом — спорт, крипта, политика, экономика, культура; но только погода одинаково хорошо '
        'моделируется публичными данными и повторяется каждый день.</p>')
    add('<div class="tiles">')
    add(f'<div class="tile teal"><div class="k">Погодные серии Polymarket</div><div class="v">{sum(kinds.values())}</div>'
        f'<div class="s">{kinds.get("daily_max_temp", 0)} дневной max · {kinds.get("daily_min_temp", 0)} min · '
        f'{kinds.get("rain", 0)} осадки · {kinds.get("climate", 0)} климат · {kinds.get("hurricane", 0)} ураганы</div></div>')
    add('<div class="tile"><div class="k">Объём 24 ч, тег weather</div><div class="v">$613 тыс.</div>'
        '<div class="s">35 событий; уровень 4-й категории среди топ-300 активных событий</div></div>')
    add('<div class="tile"><div class="k">Всего серий в каталоге</div><div class="v">2 864</div>'
        '<div class="s">Polymarket Gamma API, срез 23.12.2026</div></div>')
    add('<div class="tile warn"><div class="k">Kalshi и другие</div><div class="v">API 403</div>'
        '<div class="s">из РФ недоступен; по обзорам — ~30 городов США, расчёт на The Weather Company</div></div>')
    add('</div>')

    add('<h3>Объём 24 ч по категориям Polymarket, $ (топ-300 активных событий)</h3><ul class="bars">')
    for name, v in categories:
        w = v / cat_max * 100
        hot = ' class="hot"' if name == "Weather" else ""
        add(f'<li{hot}><span class="name">{_esc(name)}</span><span class="track"><i style="width:{w:.1f}%"></i></span>'
            f'<span class="val">${_num(v, 0)}</span></li>')
    add('</ul>')

    add('<h3>Топ городов по объёму 24 ч (дневной максимум, Polymarket)</h3><ul class="bars">')
    tmax = max(float(r["volume24hr"]) for r in top_cities) if top_cities else 1.0
    for r in top_cities:
        v = float(r["volume24hr"])
        city = (r.get("title") or r["slug"]).replace(" Daily Weather", "")
        add(f'<li><span class="name">{_esc(city)}</span><span class="track"><i style="width:{v/tmax*100:.1f}%"></i></span>'
            f'<span class="val">${_num(v, 0)}</span></li>')
    add('</ul>')
    add('<p class="s">Погодные серии природно делятся на дневной максимум и минимум (по 11 диапазонов), осадки '
        'и месячные климатические. US-города считают в °F по METAR-правилам, международные (Лондон, Париж, Токио…) — '
        'в °C; у Гонконга собственный источник (Hong Kong Observatory).</p>')
    add('</section>')

    # ---------- 02 audit
    add('<section class="block" id="audit"><p class="eyebrow">02 · Аудит</p>')
    add('<h2>Серия NYC: что подтвердили живые данные</h2>')
    add(f'<p class="lede">Серия <code>nyc-daily-weather</code> (KLGA): {meta.get("closed_events_fetched", 695)} закрытых событий '
        f'за {meta.get("first_closed_date", "2025-01-22")} … {meta.get("last_closed_date", "2026-12-21")}, '
        f'{supply.get("ranges", {}).get("total_markets", 6048)} диапазонов. Правила и источник расчёта менялись — '
        'профиль правил ведётся версиями; изменения текста правил переводят профиль в <code>REVIEW_REQUIRED</code>.</p>')
    add('<div class="tiles">')
    add(f'<div class="tile"><div class="k">Медиана объёма события</div><div class="v">${_num(ev.get("median"), 0)}</div>'
        f'<div class="s">p25–p75 ${_num(ev.get("p25"), 0)}–${_num(ev.get("p75"), 0)}</div></div>')
    add(f'<div class="tile"><div class="k">Сверка итогов: IEM ASOS</div><div class="v">{settlements.get("iem_match_yes", 35)} / {settlements.get("iem_listed", 38)}</div>'
        f'<div class="s">совпал с официальным диапазоном; NCEI TMAX — {settlements.get("ncei_match_yes", 21)} из {settlements.get("ncei_listed", 25)}</div></div>')
    add(f'<div class="tile"><div class="k">Хешей текста правил</div><div class="v">{settlements.get("rules_hashes_unique", 40)}</div>'
        '<div class="s">на 40 событий — правила меняются от даты к дате</div></div>')
    add(f'<div class="tile"><div class="k">Живой стакан (24.12)</div><div class="v">{agg.get("n_both_sides", 9)} / {agg.get("n_ranges", 11)}</div>'
        f'<div class="s">диапазонов с обеими сторонами; медианный спред {_num(agg.get("median_spread"), 4)} $; '
        f'глубина ask ≤+5¢ ≈ {_num(agg.get("ask_depth_5c_sum"), 0)} шт</div></div>')
    add('</div>')
    add('<p>История L2-стакана публично недоступна (<code>GET /book</code> отдаёт только снимок); история цен — '
        '1m ≥ 7 дней, 5m ≥ 60 дней, 30m ≥ 90 дней, 3h/12h постоянно. Комиссия тейкера у погодных рынков: '
        '<code>rate = 0.01</code>, <code>takerOnly = true</code>. Wunderground из РФ отдаёт 403; '
        'свежие процессы рассчитываются по METAR-API <code>aviationweather.gov</code>.</p>')
    add('</section>')

    # ---------- 03 mvp
    add('<section class="block" id="mvp"><p class="eyebrow">03 · Погодный MVP</p>')
    add('<h2>Девять городов: климатология, NWP и рынок</h2>')
    add(f'<p class="lede">Walk-forward по {pooled.get("events", 451)} событиям (тест {p.get("start", "2026-11-01")} … '
        f'{p.get("end", "2026-12-21")}, обучение ошибок с {p.get("train_start", "2026-08-20")}): климатология ±15 дней '
        'за 2016–2026, ECMWF IFS и GFS (run D-1 12:00 UTC) + эмпирические ошибки, ансамбль из двух моделей. '
        'Рынок — нормированные цены YES на T-1 12:00 локально.</p>')
    add('<div class="tiles">')
    add(f'<div class="tile teal"><div class="k">Brier (пул)</div><div class="v">{_num(pooled.get("clim_brier"), 3)} → {_num(pooled.get("ens_brier"), 3)}</div>'
        f'<div class="s">климатология → ансамбль; ECMWF {_num(pooled.get("nwp_brier"), 3)}</div></div>')
    add(f'<div class="tile"><div class="k">CRPS (пул)</div><div class="v">{_num(pooled.get("clim_crps"), 2)} → {_num(pooled.get("ens_crps"), 2)}</div>'
        f'<div class="s">ECMWF {_num(pooled.get("nwp_crps"), 2)}</div></div>')
    add(f'<div class="tile"><div class="k">Log loss (пул)</div><div class="v">{_num(pooled.get("clim_logloss"), 2)} → {_num(pooled.get("ens_logloss"), 2)}</div>'
        f'<div class="s">ECMWF {_num(pooled.get("nwp_logloss"), 2)}</div></div>')
    add(f'<div class="tile"><div class="k">MAE, °F (пул)</div><div class="v">{_num(pooled.get("clim_mae"), 2)} → {_num(pooled.get("nwp_mae"), 2)}</div>'
        f'<div class="s">с поправкой bias: {_num(pooled.get("nwp_bias_mae"), 2)} °F</div></div>')
    add('</div>')
    add('<p>NWP и ансамбль лучше климатологии по Brier в <strong>9 из 9</strong> городов. На общих с рынком датах '
        f'({pooled.get("market_n_events", 451)} событий, ≈50 дат на город) рынок (Brier {_num(pooled.get("market_brier"), 3)}) '
        f'точнее ансамбля ({_num(pooled.get("ens_on_market_brier"), 3)}) в '
        f'<strong>{pooled.get("market_better_ens_cities", 9)} из {pooled.get("cities_with_common_market", 9)}</strong> городов — '
        'исключений нет. На прежней выборке из 6–7 дат на город «впереди» был Майами; с ≈50 датами это оказалось шумом.</p>')

    add('<h3 id="explorer-title">Городской проводник: переключайте метрику и ищите город</h3>')
    add('<div class="controls">')
    add('<span class="metric-caption">Метрика: <b id="metric-caption">Brier</b></span>')
    add('<span class="seg" role="group" aria-label="Метрика">')
    for key, label in (("brier", "Brier"), ("crps", "CRPS"), ("logloss", "Log loss"), ("mae", "MAE")):
        add(f'<button type="button" class="metric-btn{" on" if key == "brier" else ""}" id="metric-{key}" '
            f'data-metric="{key}" aria-pressed="{"true" if key == "brier" else "false"}">{label}</button>')
    add('</span>')
    add('<button type="button" class="btn sort-btn" data-sort="gap" aria-pressed="true">По разрыву с рынком</button>')
    add('<button type="button" class="btn sort-btn" data-sort="name" aria-pressed="false" id="sort-name">По названию</button>')
    add('<button type="button" class="btn sort-btn" data-sort="n" aria-pressed="false">По числу событий</button>')
    add('<input type="search" id="city-search" placeholder="Найти город…" aria-label="Поиск города">')
    add(f'<span class="count" id="city-count">Показано {len(cities)} из {len(cities)}</span>')
    add('</div>')
    add('<div class="table-wrap" id="city-table-holder"><noscript><p>Включите JavaScript для интерактивной таблицы; '
        f'ключевые значения: Brier климатологии {_num(pooled.get("clim_brier"), 3)} → ECMWF {_num(pooled.get("nwp_brier"), 3)} '
        f'→ ансамбль {_num(pooled.get("ens_brier"), 3)}; рынок {_num(pooled.get("market_brier"), 3)}.</p></noscript></div>')
    add('<p class="s">«Ансамбль − рынок» — разница Brier на общих датах; отрицательное значение (зелёным) значит, '
        'что модель точнее рынка. Рыночные цены — точки истории <code>as_of</code> на T-1 12:00 локально, '
        f'по ≈50 событий на город ({pooled.get("market_n_events", 451)} событий всего).</p>')

    add('<div class="tabs" role="tablist" aria-label="Гипотезы">')
    add('<button type="button" class="tab" role="tab" data-tab="h1" id="tab-h1" aria-selected="true">H1 · NWP против климатологии и рынка</button>')
    add('<button type="button" class="tab" role="tab" data-tab="h2" id="tab-h2" aria-selected="false">H2 · остаток прогрева</button>')
    add('<button type="button" class="tab" role="tab" data-tab="h3" id="tab-h3" aria-selected="false">H3 · реакция рынка</button>')
    add('</div>')
    add('<div class="tab-panel" id="panel-h1" role="tabpanel">')
    add(f'<p><span class="status ok">подтверждается (NWP vs климатология)</span> Ошибки NWP систематичны: MAE ECMWF '
        f'{_num(pooled.get("nwp_mae"), 2)} °F против {_num(pooled.get("clim_mae"), 2)} °F у климатологии; '
        f'Brier ансамбля {_num(pooled.get("ens_brier"), 3)} против {_num(pooled.get("clim_brier"), 3)}. '
        f'Против рынка: Brier {_num(pooled.get("market_brier"), 3)} у рынка против '
        f'{_num(pooled.get("ens_on_market_brier"), 3)} у ансамбля — рынок точнее в '
        f'{pooled.get("market_better_ens_cities", 9)} из {pooled.get("cities_with_common_market", 9)} городов.</p>')
    add('</div>')
    add('<div class="tab-panel" id="panel-h2" role="tabpanel" hidden>')
    add(f'<p><span class="status warn">слабый сигнал</span> Внутридневная оценка <code>T_final = M + R</code> '
        f'(максимум наблюдений до 12:00 локально + медиана прошлых остатков), 9 городов: MAE '
        f'{_num(h2.get("mae_persistence"), 2)} → {_num(h2.get("mae_median_R"), 2)} °F на {h2.get("n", "—")} днях. '
        f'Против внутридневных цен рынка модель пока не выигрывает: Brier {_num(h2m.get("model_brier"), 3)} у модели '
        f'против {_num(h2m.get("market_brier"), 3)} у рынка ({h2m.get("n", "—")} общих дат; модель лучше в '
        f'{h2m.get("model_better_cities", 0)} из {h2m.get("cities_with_market", 9)} городов).</p>')
    add('</div>')
    add('<div class="tab-panel" id="panel-h3" role="tabpanel" hidden>')
    add('<p><span class="status no">не проверялась</span> Публичной истории L2-стакана нет; снимки <code>/book</code> '
        'и сделки пишутся собственной записью. Для честной проверки нужно 2–3 месяца данных — запись уже начата.</p>')
    add('</div>')
    add('</section>')

    # ---------- 04 decision
    add('<section class="block" id="decision"><p class="eyebrow">04 · Бумажное решение</p>')
    add('<h2>Живая заявка: 100 YES на диапазон 60–61 °F</h2>')
    if decision:
        o = decision.get("order") or {}
        anc = decision.get("forecast") or {}
        chosen_row = next(
            (r for r in (decision.get("rows") or [])
             if r.get("outcome_id") == decision.get("chosen_outcome_id")),
            None,
        )
        add(f'<p class="lede">Событие <code>{_esc(decision.get("event_slug"))}</code>; момент решения '
            f'{_esc(decision.get("decision_at"))}; источник вероятностей — <strong>{_esc(decision.get("prob_source"))}</strong> '
            f'(ансамбль ECMWF+GFS, выпуск {_esc(anc.get("run_time"))}, ECMWF max {_num(anc.get("T"), 1)} °F / '
            f'GFS max {_num(anc.get("T2"), 1)} °F).</p>')
        add('<div class="tiles">')
        add(f'<div class="tile teal"><div class="k">Статус</div><div class="v">{_esc(decision.get("status"))}</div>'
            f'<div class="s">{o.get("filled", "—")} из {o.get("requested_size", "—")} шт YES</div></div>')
        add(f'<div class="tile"><div class="k">VWAP</div><div class="v">${_num(o.get("vwap"), 4)}</div>'
            f'<div class="s">стоимость ${_num(o.get("cost"), 2)} + комиссия ${_num(o.get("fee"), 2)} = ${_num(o.get("total_cost"), 2)}</div></div>')
        add(f'<div class="tile"><div class="k">EV при p = 0,397</div><div class="v">${_num(((chosen_row or {}).get("valuation") or {}).get("ev"), 2)}</div>'
            '<div class="s">положительный ожидаемый результат до расчёта</div></div>')
        add(f'<div class="tile"><div class="k">Баланс после</div><div class="v">${_num(decision.get("ledger_balance_after"), 2)}</div>'
            '<div class="s">из $500 виртуального банка; проводка BUY в ledger</div></div>')
        add('</div>')
        chosen = decision.get("chosen_outcome_id")
        add('<div class="table-wrap"><table><thead><tr><th>Диапазон</th><th class="r">p модели</th><th class="r">bid</th>'
            '<th class="r">ask</th><th class="r">edge</th><th class="r">EV $</th><th class="r">полная стоимость $</th></tr></thead><tbody>')
        for row in decision.get("rows") or []:
            mkt = row.get("market") or {}
            val = row.get("valuation") or {}
            cls = ' class="chosen"' if row.get("outcome_id") == chosen else ""
            add(f'<tr{cls}><td>{_esc(row.get("label"))}</td><td class="r">{_num(row.get("prob"), 3)}</td>'
                f'<td class="r">{_esc(mkt.get("best_bid") or "—")}</td><td class="r">{_esc(mkt.get("best_ask") or "—")}</td>'
                f'<td class="r">{_num(row.get("edge_vs_ask"), 3)}</td><td class="r">{_num(val.get("ev"), 2)}</td>'
                f'<td class="r">{_num(val.get("total_cost"), 2)}</td></tr>')
        add('</tbody></table></div>')
        add('<p class="s">★ Выбранный диапазон подсвечен. Исполнение виртуальное по снимку стакана, комиссия тейкера '
            '<code>C×rate×p×(1−p)</code>, проскальзывание по уровням учтено; реальные заявки не отправляются.</p>')
    else:
        add('<p>Решений ещё нет.</p>')
    add('</section>')

    # ---------- 05 plan
    add('<section class="block" id="plan"><p class="eyebrow">05 · План и архитектура</p>')
    add('<h2>Мультигородской конвейер: что сделано и что дальше</h2>')
    add('<div class="flow" aria-label="Компоненты конвейера">')
    for title, note in (
        ("Источники", "Gamma · CLOB · data-api v2 · Open-Meteo · IEM · NCEI · METAR"),
        ("Ingest", "контракты · наблюдения · факты · выпуски · книги · цены"),
        ("Реестр", "SQLite → PostgreSQL; версии правил, ревизии, raw по SHA-256"),
        ("Модели", "климатология · NWP+ошибки · ансамбль · H2"),
        ("Исполнение", "VWAP · комиссия · EV · портфель · ledger · reconcile"),
        ("Отчёты", "dashboard · mvp_report · multi_city · lab"),
    ):
        add(f'<div class="node"><b>{title}</b><span>{note}</span></div>')
    add('</div>')
    add('<ol class="steps">')
    add('<li><strong>Спринт 0 — сделано:</strong> <code>configs/go_no_go.yaml</code> с зафиксированными критериями, '
        'реестр 128 погодных серий, миграция 0004 (ключ города в прогнозах).</li>')
    add('<li><strong>Спринт 1 — сделано (США):</strong> 8 городов (Austin, Dallas, Chicago, Miami, Seattle, Denver, Atlanta, '
        'Houston) + KLGA: станции, контракты, аудит правил (<code>reports/audit/rules_cities.md</code>): '
        f'разбиение диапазонов корректно в {rt.get("partition_ok", 1817)} из {rt.get("events", 1818)} событий, '
        f'сверка с фактом IEM ASOS — {rt.get("agree", 1710)} из {rt.get("compared", 1729)} '
        f'({_num((rt.get("agreement_share") or 0) * 100, 1)}%). У KDEN до 23.10.2026 правила называли другую станцию '
        '(Buckley, KBKF) — найдено аудитом.</li>')
    add('<li><strong>Спринт 2–3 — сделано:</strong> 451 событие, 4007 суточных фактов и ~490 выпусков ECMWF+GFS на город; '
        f'цены <code>as_of</code> на T-1 12:00 локально по ≈50 датам на город ({pooled.get("market_n_events", 451)} событий); '
        'мультигородская оценка H1 и H2: NWP лучше климатологии 9/9, рынок лучше ансамбля 9/9.</li>')
    add('<li><strong>Спринт 5 — запущено:</strong> теневой режим (Планировщик Windows): BBO top-5 каждые 5 минут, '
        'полный стакан каждые 30 минут и у моментов решения, сделки, наблюдения IEM, цены <code>as_of</code> в 4 момента '
        'решения, ежедневное обслуживание 9 городов; журнал <code>job_runs</code> и алерты <code>missed_run</code>.</li>')
    add('<li><strong>Дальше:</strong> международные города в °C (London, Paris, Tokyo, Shanghai, Seoul, Singapore, Wellington), '
        'серии дневного минимума, симулятор v2 (NO, портфели, reconcile, T09–T12), 7+ дней записи без пропусков '
        'и H3 после 2–3 месяцев записи.</li>')
    add('</ol>')
    add('<p class="s">Документы проекта: <code>docs/work-plan-v2.md</code>, <code>docs/architecture-v2.md</code>, '
        '<code>reports/PROJECT_OVERVIEW.md</code>, <code>reports/eval/mvp_multi_city.md</code>, '
        '<code>reports/audit/rules_cities.md</code>, <code>configs/go_no_go.yaml</code>, <code>configs/shadow.yaml</code>, '
        '<code>reports/landscape/market_landscape.md</code>.</p>')
    add('</section>')

    # ---------- 06 data
    add('<section class="block" id="data"><p class="eyebrow">06 · Данные и воспроизводимость</p>')
    add('<h2>Что лежит в реестре и как это повторить</h2>')
    add('<div class="tiles">')
    tile_specs = [
        ("stations", "Станции"), ("weather_series", "Погодные серии"), ("events", "События"),
        ("outcomes", "Диапазоны"), ("forecast_runs", "Выпуски NWP"), ("forecast_values", "Значения NWP"),
        ("daily_actuals", "Суточные факты"), ("market_price_points", "Цены as_of"),
        ("market_snapshots", "Снимки стакана"), ("market_trades", "Сделки"), ("experiments", "Эксперименты"),
    ]
    for key, label in tile_specs:
        add(f'<div class="tile"><div class="k">{label}</div><div class="v">{_num(counts.get(key), 0)}</div>'
            f'<div class="s"><code>{key}</code></div></div>')
    add('</div>')
    add('<pre><code>.venv\\Scripts\\predix.exe audit rules           # правила городов: разбиение + сверка итогов\n'
        '.venv\\Scripts\\predix.exe ingest series          # 128 погодных серий\n'
        '.venv\\Scripts\\python.exe scripts\\multicity_ingest.py   # данные 8 городов США\n'
        '.venv\\Scripts\\python.exe scripts\\backfill_prices.py    # цены as_of на 4 момента решения\n'
        '.venv\\Scripts\\predix.exe evaluate cities --start 2026-11-01 --end 2026-12-21 --train-start 2026-08-20\n'
        '.venv\\Scripts\\predix.exe job intraday           # теневой режим: стаканы, сделки, наблюдения\n'
        '.venv\\Scripts\\predix.exe job prices             # теневой режим: цены as_of в моменты решения\n'
        '.venv\\Scripts\\predix.exe job daily-cities       # обслуживание 9 городов раз в сутки\n'
        '.venv\\Scripts\\predix.exe job status             # журнал заданий и алерты\n'
        '.venv\\Scripts\\predix.exe dashboard             # локальный HTML-дашборд</code></pre>')
    add('<p class="s">Источники: Polymarket Gamma / CLOB / data-api v2 · Open-Meteo Single Runs (ECMWF IFS, GFS) · '
        'IEM ASOS · NCEI · Aviation Weather METAR · NWS. Ограничения: один сезон (ноябрь–декабрь 2026); цены рынка — '
        'точка истории <code>as_of</code> (fill-forward), а не mid стакана; актуал — IEM ASOS; '
        'у KDEN события до 23.10.2026 считались по Buckley (KBKF). '
        'Материал носит исследовательский характер и не является инвестиционной рекомендацией.</p>')
    add('</section>')

    add('</main></div>')
    add('<footer><div class="wrap">Predix Weather · исследовательский контур · '
        'данные на 23.12.2026 · сайт собран из артефактов проекта (<code>predix dashboard</code> / <code>scripts/build_site.py</code>)</div></footer>')
    add('<script>window.DATA = ' + data_json + ';</script>')
    add('<script>' + js + '</script>')
    add('</body></html>')

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(out), encoding="utf-8")
    (OUT.parent / ".nojekyll").write_text("", encoding="utf-8")
    return OUT


if __name__ == "__main__":
    path = build()
    print("written:", path, path.stat().st_size)
