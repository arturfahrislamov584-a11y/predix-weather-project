from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path

from ..storage.registry import Registry


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value, digits: int = 2) -> str:
    v = _num(value)
    if v is None:
        return "—"
    text = f"{v:,.{digits}f}".replace(",", "\u00a0").replace(".", ",")
    return text


def _esc(value) -> str:
    return html.escape(str(value))


CSS = """
:root{--ink:#17212b;--muted:#5b6b7c;--line:#d9e1e8;--bg:#f4f6f8;--card:#fff;--accent:#0f5c63;--accent2:#b45309;--good:#166534;--bad:#9a1c1c;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 "Segoe UI",system-ui,-apple-system,Arial,sans-serif}
header{background:#0f2a3a;color:#eef4f7;padding:28px 20px 22px}
header .wrap,main{max-width:1080px;margin:0 auto;padding:0 20px}
header h1{margin:0 0 6px;font-size:28px;line-height:1.2;font-weight:650}
header p{margin:4px 0;color:#bfd0db;font-size:14px}
main{padding:22px 20px 40px}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:20px 22px;margin:0 0 18px}
h2{font-size:20px;margin:0 0 12px;color:var(--accent)}
h3{font-size:16px;margin:18px 0 8px}
p{margin:8px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin:6px 0 4px}
.card{border:1px solid var(--line);border-left:4px solid var(--accent);border-radius:8px;padding:12px 14px;background:#fbfcfd}
.card .k{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
.card .v{font-size:22px;font-weight:650;margin:4px 0 2px}
.card .s{font-size:13px;color:var(--muted)}
.card.warn{border-left-color:var(--accent2)}
.card.bad{border-left-color:var(--bad)}
.table-wrap{width:100%;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse;font-size:14px;margin:8px 0 4px}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;overflow-wrap:anywhere}
th{font-weight:600;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.03em}
td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}
tr.chosen td{background:#eef7f1;font-weight:600}
.bar{height:12px;background:#dfe7ed;border-radius:6px;overflow:hidden;min-width:80px}
.bar>span{display:block;height:100%;background:var(--accent)}
.bar.mkt>span{background:var(--accent2)}
.note{color:var(--muted);font-size:13px}
.tag{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line);background:#f1f5f8}
.tag.ok{background:#e9f6ee;color:var(--good);border-color:#b8dfc6}
.tag.warn{background:#fdf3e4;color:var(--accent2);border-color:#f0d3a4}
.tag.bad{background:#fdecec;color:var(--bad);border-color:#efc1c1}
code{background:#eef2f5;padding:1px 5px;border-radius:4px;font-size:13px}
ul{margin:6px 0 6px 20px;padding:0}
li{margin:3px 0}
footer{max-width:1080px;margin:0 auto;padding:0 20px 30px;color:var(--muted);font-size:13px}
@media(max-width:640px){table{font-size:12.5px}th,td{padding:4px 5px}header h1{font-size:22px}}
@media print{
  body{background:#fff;color:#000}
  header{background:#fff;color:#000;border-bottom:2px solid #000}
  header p{color:#000}
  section{break-inside:avoid;border-color:#999;background:#fff}
  .cards{grid-template-columns:repeat(2,1fr)}
}
"""


def _table(headers: list[str], rows: list[list[str]], numeric_from: int = 1) -> str:
    out = ['<div class="table-wrap"><table><thead><tr>']
    for i, h in enumerate(headers):
        cls = ' class="r"' if i >= numeric_from else ""
        out.append(f"<th{cls}>{h}</th>")
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>")
        for i, cell in enumerate(row):
            cls = ' class="r"' if i >= numeric_from else ""
            out.append(f"<td{cls}>{cell}</td>")
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def build_dashboard_html(
    *,
    data_dir: Path = Path("data"),
    db_path: Path = Path("data/predix.db"),
) -> str:
    supply = _load_json(data_dir / "audit" / "supply.json") or {}
    settlements = _load_json(data_dir / "audit" / "settlements.json") or {}
    mvp = _load_json(data_dir / "eval" / "mvp_eval.json") or {}
    decisions = sorted((data_dir / "decisions").glob("decision-*.json"))
    decision = _load_json(decisions[-1]) if decisions else None
    counts: dict = {}
    try:
        reg = Registry(db_path)
        counts = reg.counts()
        reg.close()
    except Exception:  # noqa: BLE001
        counts = {}

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    p = mvp.get("params", {})
    m = mvp.get("metrics", {})
    mk = mvp.get("market", {})
    ds = mvp.get("dataset", {})
    h2 = mvp.get("intraday_H2", {})
    h2m = mvp.get("intraday_H2_vs_market", {})
    cm = h2m.get("common_with_market") or {}
    meta = supply.get("meta", {})
    vol = supply.get("volume", {})
    agg = (supply.get("active_snapshot") or {}).get("aggregate", {})

    out: list[str] = []
    add = out.append
    add("<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\">")
    add("<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">")
    add("<title>Predix Weather — дашборд исследования (KLGA)</title>")
    add(f"<style>{CSS}</style></head><body>")
    add("<header><div class=\"wrap\"><h1>Predix Weather — исследовательский дашборд</h1>")
    add(f"<p>Станция KLGA (LaGuardia, New York) · серия <code>nyc-daily-weather</code> · "
        f"сформирован {now}</p>")
    add("<p>Виртуальный капитал, реальные заявки не отправляются. Все оценки — предварительные "
        "и не являются инвестиционной рекомендацией.</p></div></header><main>")

    # ---------------- summary cards
    add("<section id=\"summary\"><h2>Главное</h2><div class=\"cards\">")
    if mk.get("n_events"):
        add(f"<div class=\"card bad\"><div class=\"k\">Рынок против моделей</div>"
            f"<div class=\"v\">Brier {_fmt(mk['market']['brier'])} vs {_fmt((mk.get('ens_on_market_subset') or {}).get('brier'))}</div>"
            f"<div class=\"s\">рынок vs ансамбль на {mk['n_events']} общих датах (канун, 12:00 локально)</div></div>")
    if m.get("clim") and m.get("ens"):
        add(f"<div class=\"card\"><div class=\"k\">NWP против климатологии</div>"
            f"<div class=\"v\">{_fmt(m['clim']['brier'])} → {_fmt(m['ens']['brier'])}</div>"
            f"<div class=\"s\">Brier: климатология → ансамбль ECMWF+GFS, n={m['ens'].get('n')}</div></div>")
    if h2.get("n"):
        add(f"<div class=\"card warn\"><div class=\"k\">H2: остаток прогрева</div>"
            f"<div class=\"v\">{_fmt(h2.get('mae_persistence'), 2)} → {_fmt(h2.get('mae_median_R'), 2)} °F</div>"
            f"<div class=\"s\">MAE персистентности → «M + медиана R», n={h2['n']}; против рынка "
            f"{_fmt(cm.get('model_brier'))} vs {_fmt(cm.get('market_brier'))}</div></div>")
    if decision:
        o = decision.get("order") or {}
        add(f"<div class=\"card\"><div class=\"k\">Живое решение (бумага)</div>"
            f"<div class=\"v\">{_esc(decision.get('status'))}</div>"
            f"<div class=\"s\">{_esc(decision.get('event_slug'))}; "
            + (f"{o.get('filled')} YES, VWAP ${_fmt(o.get('vwap'), 4)}, всего ${_fmt(o.get('total_cost'))}" if o else "без заявки")
            + "</div></div>")
    add("</div>")
    if mvp and p:
        add(f"<p class=\"note\">Окно теста MVP: {_esc(p.get('start'))} … {_esc(p.get('end'))}; обучение ошибок с "
            f"{_esc(p.get('train_start'))}; модели: {_esc(p.get('model'))} + {_esc(p.get('second_model') or '—')}; "
            f"событий в окне: {ds.get('events_in_window')}.</p>")
    add("</section>")

    # ---------------- audit
    add("<section id=\"audit\"><h2>1. Аудит рынка и итогов</h2>")
    if meta:
        rng = supply.get("ranges", {})
        tm = supply.get("timing", {})
        ev = vol.get("event_volume", {})
        add(f"<p>Серия <code>{_esc(meta.get('series_slug'))}</code>: закрытых событий "
            f"<strong>{meta.get('closed_events_fetched')}</strong> за период {_esc(meta.get('first_closed_date'))} … "
            f"{_esc(meta.get('last_closed_date'))}, диапазонов <strong>{rng.get('total_markets')}</strong> "
            f"(распознано подписей: {rng.get('labels_parsed')}).</p>")
        add(_table(
            ["Показатель", "Значение"],
            [
                ["Медиана объёма события (Gamma, сумма диапазонов)", f"${_fmt(ev.get('median'), 0)}"],
                ["p25–p75 объёма события", f"${_fmt(ev.get('p25'), 0)}–${_fmt(ev.get('p75'), 0)}"],
                ["Медиана задержки закрытия (closedTime − endDate)", f"{_fmt((tm.get('resolution_delay_hours_after_end') or {}).get('median'), 2)} ч"],
                ["Активный снимок: диапазонов с обеими сторонами", f"{agg.get('n_both_sides', '—')} из {agg.get('n_ranges', '—')}"],
                ["Медианный спред (снимок)", f"{_fmt(agg.get('median_spread'), 4)} $"],
                ["Глубина ask YES ≤+5¢ (суммарно)", f"{_fmt(agg.get('ask_depth_5c_sum'), 0)} шт"],
            ],
        ))
        if supply.get("history_availability"):
            add("<p class=\"note\">История L2-стакана публично недоступна (<code>GET /book</code> — только текущий снимок); "
                "история цен v2: 1m ≥ 7 дней, 5m ≥ 60 дней, 30m ≥ 90 дней, 3h/12h — постоянно; "
                "старые CLOB <code>/prices-history</code> и data-api v1 отключены (HTTP 410).</p>")
    else:
        add("<p class=\"note\">Нет данных аудита — выполните <code>predix audit all</code>.</p>")
    if settlements:
        add("<h3>Сверка итогов (выборка последних закрытых событий)</h3>")
        add(_table(
            ["Проверка", "Результат"],
            [
                ["Событий в выборке", str(settlements.get("sample_size"))],
                ["Победитель определён однозначно", f"{settlements.get('winners_determined')} из {settlements.get('sample_size')}"],
                ["IEM ASOS совпал с официальным диапазоном", f"{settlements.get('iem_match_yes')} из {settlements.get('iem_listed')} (расхождений {settlements.get('iem_match_no')})"],
                ["NCEI TMAX совпал (климатические сутки)", f"{settlements.get('ncei_match_yes')} из {settlements.get('ncei_listed')} (расхождений {settlements.get('ncei_match_no')})"],
                ["Уникальных хешей текста правил", str(settlements.get("rules_hashes_unique"))],
            ],
        ))
        add("<p class=\"note\">Правила и источник расчёта менялись во времени (Wunderground → aviationweather METAR), "
            "поэтому профиль правил ведётся версиями; Wunderground из РФ отдаёт HTTP 403.</p>")
    add("</section>")

    # ---------------- MVP metrics
    add("<section id=\"mvp\"><h2>2. Погодный MVP: вероятности диапазонов</h2>")
    if m:
        model_rows = []
        specs = [
            ("clim", "Климатология (±15 дн., 2016–2026)"),
            ("nwp", f"{p.get('model')} + эмпир. ошибки"),
            ("nwp2", f"{p.get('second_model')} + эмпир. ошибки"),
            ("ens", "Ансамбль (среднее моделей) + эмпир. ошибки"),
        ]
        max_brier = max([_num(m.get(k, {}).get("brier")) or 0 for k, _ in specs] + [1e-9])
        for key, label in specs:
            if not m.get(key):
                continue
            b = _num(m[key].get("brier"))
            width = (b / max_brier * 100) if b is not None else 0
            model_rows.append([
                _esc(label), str(m[key].get("n")),
                f"{_fmt(m[key].get('brier'))} <div class=\"bar\"><span style=\"width:{width:.1f}%\"></span></div>",
                _fmt(m[key].get("crps")), _fmt(m[key].get("logloss")),
                _fmt((m[key].get("zero_prob_winners"))),
            ])
        add(_table(["Модель", "n", "Brier (меньше — лучше)", "CRPS", "Log loss", "Победителей с p=0"], model_rows, numeric_from=1))
        point_rows = []
        for name, label in (
            ("climatology_median", "Климатология (медиана)"),
            ("nwp_raw", f"{p.get('model')} сырой"),
            ("nwp_bias_adjusted", f"{p.get('model')} + поправка bias"),
            ("nwp2_raw", f"{p.get('second_model')} сырой"),
            ("ens_raw", "Ансамбль сырой"),
        ):
            if name in m:
                point_rows.append([_esc(label), str(m[name].get("n")), _fmt(m[name].get("mae")), _fmt(m[name].get("rmse")), _fmt(m[name].get("bias"))])
        add("<h3>Точечные прогнозы</h3>")
        add(_table(["Модель", "n", "MAE, °F", "RMSE, °F", "Bias, °F"], point_rows, numeric_from=1))

        if mk.get("n_events"):
            add(f"<h3>Сравнение с рынком на общих датах ({mk['n_events']} событий, "
                f"{_esc((mk.get('dates') or ['—', '—'])[0])} … {_esc((mk.get('dates') or ['—', '—'])[1])})</h3>")
            mrows = [["Рынок (нормированные цены history as_of)", str(mk["n_events"]),
                      f"{_fmt(mk['market']['brier'])} <div class=\"bar mkt\"><span style=\"width:"
                      f"{( _num(mk['market']['brier']) or 0) / max_brier * 100:.1f}%\"></span></div>",
                      _fmt(mk["market"]["logloss"])]]
            for key, label in (("clim_on_market_subset", "Климатология"), ("nwp_on_market_subset", p.get("model")),
                               ("nwp2_on_market_subset", p.get("second_model")), ("ens_on_market_subset", "Ансамбль")):
                sub = mk.get(key) or {}
                if sub:
                    b = _num(sub.get("brier"))
                    width = (b / max_brier * 100) if b is not None else 0
                    mrows.append([_esc(label), str(sub.get("n", 0)),
                                  f"{_fmt(sub.get('brier'))} <div class=\"bar\"><span style=\"width:{width:.1f}%\"></span></div>",
                                  _fmt(sub.get("logloss"))])
            add(_table(["Прогноз", "n", "Brier (меньше — лучше)", "Log loss"], mrows, numeric_from=1))
            add("<p class=\"note\">Рыночная цена — точка истории <code>as_of</code> на T-1 12:00 локально, нормированная на сумму 1; "
                "это ориентир, а не цена исполнения. Короткое пересечение дат.</p>")

        bl = mvp.get("blocks") or {}
        if bl.get("blocks"):
            add("<h3>Устойчивость по временным блокам</h3>")
            brows = []
            for b in bl["blocks"]:
                brows.append([f"{_esc(b['from'])} … {_esc(b['to'])}", str(b["n"]),
                              f"{_fmt(b['clim_brier'])} → {_fmt(b['nwp_brier'])}",
                              f"{_fmt(b['clim_crps'])} → {_fmt(b['nwp_crps'])}"])
            add(_table(["Блок", "n", "Brier: климатология → NWP", "CRPS: климатология → NWP"], brows, numeric_from=1))

        cb = m["clim"].get("calibration") or []
        nb = m["nwp"].get("calibration") or []
        if cb and nb:
            add("<h3>Калибровка (доля исходов по группам вероятности)</h3>")
            crows = []
            for c, n in zip(cb, nb):
                crows.append([_esc(c["bin"]), f"{c['n']} / {_fmt(c.get('mean_p'), 2)} / {_fmt(c.get('freq'), 2)}",
                              f"{n['n']} / {_fmt(n.get('mean_p'), 2)} / {_fmt(n.get('freq'), 2)}"])
            add(_table(["Группа p", "Климатология: n / средняя p / частота", "NWP: n / средняя p / частота"], crows, numeric_from=9))
        add("<p class=\"note\">Допущения: непрерывные сценарии округляются до целого °F half-up; "
            f"log loss с отсечкой p ≥ {_fmt((p.get('clip') or 0), 0) if p.get('clip') else 'evidence'}; "
            "актуал — суточный максимум °F по IEM ASOS (часовые METAR + SPECIAL).</p>")
    else:
        add("<p class=\"note\">Нет метрик MVP — выполните <code>predix evaluate mvp ...</code>.</p>")
    add("</section>")

    # ---------------- live decision
    add("<section id=\"decision\"><h2>3. Живое бумажное решение</h2>")
    if decision:
        anc = decision.get("forecast") or {}
        add(f"<p>Событие <code>{_esc(decision.get('event_slug'))}</code>; момент решения "
            f"{_esc(decision.get('decision_at'))}; источник вероятностей: <strong>{_esc(decision.get('prob_source'))}</strong>. "
            f"Прогноз на {_esc(anc.get('day'))} (выпуск {_esc(anc.get('run_time'))}): ECMWF max "
            f"{_fmt(anc.get('T'), 1)} °F, GFS max {_fmt(anc.get('T2'), 1)} °F.</p>")
        add(f"<p>Статус: <span class=\"tag ok\">{_esc(decision.get('status'))}</span>"
            + (f" · причины: {_esc(', '.join(decision.get('reasons') or []))}" if decision.get("reasons") else "")
            + f" · порог edge ≥ {_esc(decision.get('min_edge'))}, EV ≥ ${_esc(decision.get('min_ev'))}, "
              f"размер {decision.get('size')} шт, банк ${_esc(decision.get('bankroll'))}</p>")
        chosen = decision.get("chosen_outcome_id")
        drows = []
        for row in decision.get("rows", []):
            mkt = row.get("market") or {}
            val = row.get("valuation") or {}
            cells = [
                _esc(row.get("label")),
                _fmt(row.get("prob"), 3),
                _esc(mkt.get("best_bid") if mkt.get("best_bid") is not None else "—"),
                _esc(mkt.get("best_ask") if mkt.get("best_ask") is not None else "—"),
                _fmt(row.get("edge_vs_ask"), 3),
                _fmt(val.get("ev"), 2),
                _fmt(val.get("total_cost"), 2),
            ]
            if row.get("outcome_id") == chosen:
                drows.append(["<strong>" + cells[0] + " ★</strong>"] + cells[1:])
            else:
                drows.append(cells)
        add(_table(["Диапазон", "p модели", "bid", "ask", "edge", "EV $", "полная стоимость $"], drows, numeric_from=1))
        if decision.get("order"):
            o = decision["order"]
            add("<h3>Виртуальная заявка</h3>")
            add(f"<p><code>{_esc(o.get('order_id'))}</code> · {_esc(o.get('status'))} · "
                f"{o.get('filled')} из {o.get('requested_size')} шт · VWAP ${_fmt(o.get('vwap'), 4)} · "
                f"стоимость ${_fmt(o.get('cost'), 4)} · комиссия ${_fmt(o.get('fee'), 4)} · "
                f"всего ${_fmt(o.get('total_cost'), 4)} · баланс после ${_fmt(decision.get('ledger_balance_after'), 2)}</p>")
        add("<p class=\"note\">Исполнение виртуальное по снимку стакана; комиссия тейкера по формуле C×rate×p×(1−p); "
            "проскальзывание по уровням учтено; реальные заявки не отправляются.</p>")
    else:
        add("<p class=\"note\">Решений ещё нет — выполните <code>predix decide --event-slug ...</code>.</p>")
    add("</section>")

    # ---------------- hypotheses
    add("<section id=\"hypotheses\"><h2>4. Гипотезы</h2><ul>")
    if m.get("clim") and m.get("ens"):
        add(f"<li><strong>H1 (ошибки NWP зависят от станции и погоды):</strong> <span class=\"tag ok\">предварительно подтверждается</span> — "
            f"Brier климатологии {_fmt(m['clim']['brier'])} → ECMWF {_fmt(m['nwp']['brier'])} → ансамбль {_fmt(m['ens']['brier'])}; "
            f"MAE климатологии {_fmt(m['climatology_median']['mae'], 2)} °F → ECMWF {_fmt(m['nwp_raw']['mae'], 2)} °F. "
            f"Но рынок на общих датах точнее (Brier {_fmt(mk.get('market', {}).get('brier'))} против "
            f"{_fmt((mk.get('ens_on_market_subset') or {}).get('brier'))}).</li>")
    if h2.get("n"):
        add(f"<li><strong>H2 (остаток прогрева внутри дня):</strong> <span class=\"tag warn\">слабый сигнал</span> — "
            f"MAE {_fmt(h2.get('mae_persistence'), 2)} → {_fmt(h2.get('mae_median_R'), 2)} °F; против внутридневных цен "
            f"модель Brier {_fmt(cm.get('model_brier'))} против рынка {_fmt(cm.get('market_brier'))}. "
            "Нужна собственная запись внутридневных цен.</li>")
    add("<li><strong>H3 (задержка реакции рынка):</strong> <span class=\"tag warn\">не проверялась</span> — "
        "публичной истории L2-стакана нет; снимки <code>/book</code> и сделки пишутся с этого прогона; "
        "проверка после 2–3 месяцев записи.</li>")
    add("</ul></section>")

    # ---------------- sources & reproducibility
    add("<section id=\"sources\"><h2>5. Воспроизводимость и источники</h2>")
    if counts:
        add("<p class=\"note\">Реестр (<code>data/predix.db</code>): "
            + ", ".join(f"{k} {v}" for k, v in counts.items() if v)
            + ".</p>")
    add("<ul>")
    add("<li>Аудит: <code>predix audit all</code> → <code>reports/audit/decision.md</code>, <code>market_supply.md</code>, "
        "<code>settlement_audit.md</code>, <code>economics.md</code>.</li>")
    add("<li>Сбор: <code>predix ingest contracts|observations|daily-actuals|forecast-eve|market|prices</code>; "
        "ежедневное задание <code>predix job daily</code>.</li>")
    add("<li>Оценка: <code>predix evaluate mvp --start 2026-11-01 --end 2026-12-21 --train-start 2026-08-20 "
        "--second-model gfs_global</code> → <code>reports/eval/mvp_report.md</code>.</li>")
    add("<li>Решение: <code>predix decide --event-slug highest-temperature-in-nyc-on-december-24-2026</code> → "
        "<code>reports/decisions/</code>.</li>")
    add("<li>Источники данных: Polymarket Gamma / CLOB / data-api v2, IEM ASOS, NCEI, Open-Meteo Single Runs "
        "(ECMWF IFS, GFS), NWS, Aviation Weather.</li>")
    add("</ul>")
    add("<p class=\"note\">Ограничения: один город (KLGA) и один сезон; короткое пересечение с рынком; "
        "рыночная цена — точка истории, не mid стакана; издержки вне оценок MVP; "
        "итоговый тест с заранее зафиксированными критериями не проводился.</p>")
    add("</section>")

    add("</main><footer>Predix Weather · автоотчёт <code>predix dashboard</code> · "
        f"{now}</footer></body></html>")
    return "\n".join(out)


def write_dashboard(
    out_path: Path = Path("reports/dashboard.html"),
    *,
    data_dir: Path = Path("data"),
    db_path: Path = Path("data/predix.db"),
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(build_dashboard_html(data_dir=data_dir, db_path=db_path), encoding="utf-8")
    return out_path
