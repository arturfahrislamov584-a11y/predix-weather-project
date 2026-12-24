"""Рендерер автономной HTML-страницы панели события и журнала отказов.

Страница самодостаточна: встроенные стили и скрипты, без CDN и без внешних
ресурсов. Данные события встраиваются как JSON; внешние строки экранируются
перед вставкой. JavaScript фильтрует и открывает карточки; без JS показывается
запасной текст.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .core import REPO_ROOT, DashboardEvent, esc, fmt_money, fmt_prob, fmt_price, fmt_dt, fmt_snapshot
from .demo import demo_failure


# ---------------------------------------------------------------------------
# Текст Telegram-сообщения
# ---------------------------------------------------------------------------

def telegram_message(ev: dict) -> str:
    """Текст уведомления по событию (для предпросмотра, не отправляется)."""
    kind = ev.get("kind")
    status = ev.get("status") or "—"
    station = ev.get("station") or "—"
    day = ev.get("day") or "—"
    title = ev.get("event_slug") or ev.get("event_id") or ev.get("title") or "—"
    decision_at = ev.get("decision_at") or "—"
    lines: list[str] = []

    if kind == "demo":
        lines.append("🚫 Predix · ОТКАЗ (демо)")
        lines.append(f"Статус: ОТКАЗАН · причина: {ev.get('reject_reason') or '—'}")
        lines.append(f"Событие: {title} · {station} · {day}")
        lines.append("Не факт — синтетическая запись, не настоящая заявка.")
        return "\n".join(lines)

    if kind == "paper":
        lines.append("🛰 Predix · бумажная заявка")
        lines.append(f"Событие: {title}")
        lines.append(f"Станция: {station} · день: {day}")
        lines.append(f"Решение: {decision_at}")
        fc = ev.get("forecast") or {}
        if fc:
            label = fc.get("label") or "—"
            prob = fmt_prob(fc.get("prob"))
            T = fc.get("T")
            lines.append(f"Прогноз (ensemble): P({label}) = {prob}" + (f" · T_ecmwf {T:.1f}°F" if isinstance(T, (int, float)) else ""))
        price = fmt_price(ev.get("price"))
        volume = ev.get("volume")
        volume_txt = f"{volume:.0f} шт" if isinstance(volume, (int, float)) else "—"
        lines.append(f"Цена: VWAP {price} · объём {volume_txt}")
        settlement = ev.get("settlement") or "—"
        lines.append(f"Статус: {status} · расчёт: {settlement}")
        if ev.get("settlement") == "PENDING":
            lines.append("Событие ожидается — расчёт не завершён.")
        return "\n".join(lines)

    # archive
    lines.append("🛰 Predix · архивная оценка")
    lines.append(f"Станция: {station} · день: {day}")
    if ev.get("selected_moment"):
        lines.append(f"Момент: {ev.get('selected_moment')}")
    price = fmt_price(ev.get("price"))
    lines.append(f"Цена: {price}")
    pnl = ev.get("pnl")
    if isinstance(pnl, (int, float)):
        lines.append(f"PnL (момент): {pnl:+.2f}")
    if ev.get("hit") is True:
        lines.append("Исход: диапазон выиграл")
    elif ev.get("hit") is False:
        lines.append("Исход: диапазон не выиграл")
    else:
        lines.append("Исход: —")
    lines.append("Архивная оценка — не факт; исходы и цены реконструированы.")
    return "\n".join(lines)


def telegram_default(payload: dict) -> str:
    meta = payload.get("meta") or {}
    counts = meta.get("total_events", 0)
    demo_note = " · демо-отказ {d}".format(d=meta.get("demo_count", 0)) if meta.get("demo_count") else ""
    lines = [
        "🛰 Predix · срез данных",
        f"Срез: {meta.get('snapshot_at') or '—'}",
        f"События: {counts}{demo_note} · бумажных: {meta.get('real_count', 0)} · архивных: {meta.get('archive_count', 0)}",
        "Выберите строку, чтобы получить карточку и сообщение.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CSS и JS
# ---------------------------------------------------------------------------

CSS = """
:root{
  --bg:#f5f2ea; --card:#fffdf7; --ink:#1c2328; --muted:#5d6b73; --line:#ddd6c8;
  --teal:#0e6b63; --teal-soft:#e7f0ee; --amber:#b45309; --amber-soft:#fdf3e4;
  --purple:#6b4fa0; --purple-soft:#f0ecf7; --rose:#9c2f2f; --rose-soft:#f9e9e5;
  --green:#1b6b47; --shadow:0 1px 2px rgba(28,35,40,.06),0 8px 24px rgba(28,35,40,.06);
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Arial,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:0 20px}
header.mast{border-bottom:1px solid var(--line);background:linear-gradient(180deg,#faf8f2,var(--bg));padding:18px 0 16px}
.brand{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.brand .logo{font-weight:800;letter-spacing:-.02em;font-size:19px}
.brand .logo small{display:block;font-weight:600;font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.badges{display:flex;gap:6px;flex-wrap:wrap}
h1{font-size:clamp(22px,3.4vw,32px);line-height:1.15;letter-spacing:-.02em;margin:0 0 6px;font-weight:800}
.lead{color:#31424e;margin:0 0 4px;max-width:64ch}
.lead b{color:var(--ink)}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:700;letter-spacing:.03em;border:1px solid var(--line);background:var(--card);white-space:nowrap}
.badge.paper{background:var(--teal-soft);border-color:#b6d4cc;color:var(--teal)}
.badge.archive{background:var(--amber-soft);border-color:#ecc98f;color:var(--amber)}
.badge.demo{background:var(--purple-soft);border-color:#d5cbe8;color:var(--purple)}
.badge.status-ok{background:#e9f6ee;border-color:#b8dfc6;color:var(--green)}
.badge.status-pending{background:#fdf3e4;border-color:#f0d3a4;color:#8a5a16}
.badge.status-rejected{background:var(--rose-soft);border-color:#e3b3a8;color:var(--rose)}
.badge.status-archive{background:var(--amber-soft);border-color:#ecc98f;color:var(--amber)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:16px 0}
.tile{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;box-shadow:var(--shadow)}
.tile .k{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.tile .v{font-size:20px;font-weight:800;margin-top:3px;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.tile .s{font-size:12px;color:var(--muted);margin-top:2px;line-height:1.4}
.tile.warn .v{color:var(--amber)}
.tile.rose .v{color:var(--rose)}
.tile.purple .v{color:var(--purple)}
section h2{font-size:19px;margin:18px 0 8px}
.filters{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;margin:12px 0;display:flex;flex-wrap:wrap;gap:10px;align-items:end}
.filter-item{display:flex;flex-direction:column;gap:4px;min-width:140px;flex:1 1 140px}
.filter-item label{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);font-weight:700}
.filter-item input,.filter-item select{font:inherit;font-size:14px;padding:8px 10px;border:1px solid var(--line);border-radius:6px;background:#fff;color:var(--ink)}
.filter-item input:focus-visible,.filter-item select:focus-visible,button:focus-visible,a:focus-visible,[tabindex]:focus-visible{outline:3px solid #8ec7c0;outline-offset:2px;border-radius:4px}
button.reset{border:1px solid var(--line);background:var(--card);border-radius:6px;padding:9px 14px;font:inherit;font-size:13.5px;cursor:pointer;color:var(--ink)}
button.reset:hover{border-color:var(--teal);color:var(--teal)}
.count{margin-left:auto;align-self:center;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px;color:var(--muted)}
.events{display:flex;flex-direction:column;gap:8px}
button.event-row{display:grid;grid-template-columns:124px minmax(0,1fr) auto 24px;gap:14px;align-items:center;width:100%;padding:12px 14px;text-align:left;background:var(--card);border:1px solid var(--line);border-radius:8px;cursor:pointer;font:inherit;color:inherit;box-shadow:var(--shadow)}
button.event-row:hover{border-color:#b9ab90;box-shadow:0 2px 6px rgba(28,35,40,.08)}
button.event-row:focus-visible{outline:3px solid #8ec7c0;outline-offset:2px}
.row-badge{display:flex;flex-direction:column;align-items:flex-start;gap:4px;line-height:1.4;flex-shrink:0}
.row-main{display:block;min-width:0}
.row-title{display:block;font-weight:700;font-size:14.5px;line-height:1.3;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row-sub{display:block;font-size:12px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:2px}
.row-meta{display:flex;align-items:center;gap:16px;justify-content:flex-end;flex-shrink:0}
.row-price{font-variant-numeric:tabular-nums;font-weight:700;text-align:right;min-width:64px}
.row-volume{font-variant-numeric:tabular-nums;text-align:right;font-size:13.5px;color:#31424e;min-width:56px}
.row-comp{display:flex;flex-direction:column;align-items:flex-end;gap:3px;min-width:60px}
.row-comp .bar{width:56px;height:7px;background:#e7e1d4;border-radius:2px;overflow:hidden}
.row-comp .bar i{display:block;height:100%;background:var(--teal)}
.row-comp .pct{font-size:11.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.row-chev{text-align:right;color:var(--muted);font-size:19px;line-height:1}
.empty{padding:28px;text-align:center;border:1px dashed var(--line);border-radius:10px;background:var(--card);color:var(--muted)}
.legend{font-size:12px;color:var(--muted);border-top:1px solid var(--line);padding-top:10px;margin-top:10px}
.legend span{display:inline-block;margin:0 6px 4px 0}
.card-backdrop{position:fixed;inset:0;background:rgba(20,25,29,.45);display:flex;align-items:center;justify-content:center;padding:16px;z-index:50}
.card-backdrop[hidden]{display:none}
.card{background:var(--card);border-radius:14px;max-width:640px;width:100%;max-height:min(88vh,820px);overflow-y:auto;border:1px solid var(--line);box-shadow:0 24px 60px rgba(20,25,29,.35);padding:20px 20px 22px;position:relative}
.card h3{margin:0 0 2px;font-size:20px;letter-spacing:-.01em;padding-right:44px}
.card .sub{color:var(--muted);font-size:13px;margin:0 0 14px;line-height:1.45}
.card dl{display:grid;grid-template-columns:minmax(0,1fr);margin:0}
.card .field{display:grid;grid-template-columns:130px minmax(0,1fr);gap:10px;padding:9px 0;border-top:1px solid var(--line)}
.card .field dt{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);font-weight:700;padding-top:2px}
.card .field dd{margin:0;font-size:14px;overflow-wrap:anywhere}
.card .field dd.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px}
.badge-note{display:block;margin-top:8px;font-size:12px;color:var(--muted)}
.badge-note.demo{color:var(--purple);font-weight:700}
.card-close{position:absolute;top:12px;right:12px;width:40px;height:40px;border-radius:8px;border:1px solid var(--line);background:var(--bg);font-size:22px;line-height:1;cursor:pointer;color:var(--ink)}
.card-close:hover{border-color:var(--rose);color:var(--rose)}
.modes{display:flex;gap:6px;flex-wrap:wrap;margin:16px 0 0}
.mode-btn{border:1px solid var(--line);background:var(--card);border-radius:8px;padding:9px 14px;font:inherit;font-size:13.5px;font-weight:700;cursor:pointer;color:var(--ink);display:inline-flex;align-items:center;gap:8px}
.mode-btn:hover{border-color:var(--teal);color:var(--teal)}
.mode-btn[aria-selected="true"]{background:var(--teal-soft);border-color:#b6d4cc;color:var(--teal)}
.mode-btn .mode-count{font-weight:600;font-size:12px;opacity:.8}
.archive-note{font-size:12.5px;color:var(--muted);margin:8px 0 0}
.pager{display:flex;align-items:center;justify-content:center;gap:12px;margin:12px 0 0}
.pager[hidden]{display:none}
.pager button{border:1px solid var(--line);background:var(--card);border-radius:6px;padding:8px 12px;font:inherit;font-size:13px;cursor:pointer;color:var(--ink)}
.pager button:disabled{opacity:.45;cursor:default}
.pager .page-info{font-size:12.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.tg{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px;box-shadow:var(--shadow);margin-top:18px}
.tg h2{margin:0 0 4px;font-size:18px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.tg .sub{margin:0 0 10px;color:var(--muted);font-size:12.5px}
.tg-modes{display:flex;gap:14px;flex-wrap:wrap;margin:0 0 8px;font-size:13px}
.tg-modes label{display:inline-flex;align-items:center;gap:6px;cursor:pointer}
.tg-send-note{margin:0 0 10px;padding:8px 10px;border:1px solid #e3b3a8;border-radius:6px;background:var(--rose-soft);color:var(--rose);font-size:12.5px}
.tg-send-note[hidden]{display:none}
.tg-bubble{background:#f2fbf1;border:1px solid #d8ecd2;border-radius:12px;padding:12px 14px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;line-height:1.55;white-space:pre-wrap;overflow-wrap:anywhere;max-height:340px;overflow-y:auto}
.tg-note{font-size:11.5px;color:var(--muted);margin:8px 0 0}
.tg button{margin-top:10px;border:1px solid var(--line);background:var(--bg);border-radius:6px;padding:9px 14px;font:inherit;font-size:13px;cursor:pointer;color:var(--ink)}
.tg button:hover{border-color:var(--teal);color:var(--teal)}
.tg button.copied{border-color:var(--green);color:var(--green);font-weight:700}
footer{border-top:1px solid var(--line);padding:18px 0 36px;color:var(--muted);font-size:12.5px}
.banner{padding:10px 12px;border-radius:8px;border:1px solid var(--line);background:var(--card);margin:10px 0;font-size:13px}
.banner.demo{background:#f6f0fb;border-color:#d5cbe8;color:#4a356b}
@media(max-width:900px){
  header.mast{padding:14px 0 12px}
  .wrap{padding:0 14px}
  button.event-row{grid-template-columns:minmax(0,1fr) 24px;grid-template-areas:'badge chev' 'main chev' 'meta chev';row-gap:5px;column-gap:10px;padding:12px 12px}
  .row-badge{grid-area:badge;flex-direction:row;flex-wrap:wrap}
  .row-main{grid-area:main}
  .row-meta{grid-area:meta;justify-content:flex-start;gap:10px;flex-wrap:wrap}
  .row-chev{grid-area:chev;align-self:center;font-size:17px}
  .row-price{min-width:0}
  .row-volume{min-width:0}
  .row-comp{flex-direction:row;align-items:center;gap:6px}
  .row-comp .bar{width:44px}
  .tiles{grid-template-columns:repeat(2,1fr)}
  .card .field{grid-template-columns:1fr;gap:3px}
  .card-backdrop{align-items:flex-end;padding:0}
  .card{border-radius:16px 16px 0 0;max-height:88vh;width:100%}
}
@media(prefers-reduced-motion:reduce){
  html{scroll-behavior:auto}
}
@media print{
  .filters,.tg button,.card-backdrop,.row-chev{display:none}
  body{background:#fff}
  button.event-row{box-shadow:none;border-color:#bbb}
}
"""

JS = """
(function(){
  "use strict";
  var dataEl = document.getElementById('dashboard-data');
  var tgEl = document.getElementById('telegram-messages');
  if(!dataEl || !tgEl) return;
  var payload = JSON.parse(dataEl.textContent);
  var telegram = JSON.parse(tgEl.textContent);
  var events = payload.events || [];
  var PAGE_SIZE = 25;
  var state = { q: '', kind: 'all', station: 'all', status: 'all', from: '', to: '', mode: 'events', page: 1 };

  var rows = Array.prototype.slice.call(document.querySelectorAll('button.event-row'));
  var countEl = document.getElementById('count');
  var emptyEl = document.getElementById('empty-state');
  var tgBubble = document.getElementById('tg-bubble');
  var copyBtn = document.getElementById('copy-btn');
  var modeBtnEvents = document.getElementById('mode-events');
  var modeBtnArchive = document.getElementById('mode-archive');
  var pager = document.getElementById('pager');
  var pageInfo = document.getElementById('page-info');
  var prevBtn = document.getElementById('page-prev');
  var nextBtn = document.getElementById('page-next');
  var tgStatus = document.getElementById('tg-status');
  var tgSendNote = document.getElementById('tg-send-note');
  var tgRadios = Array.prototype.slice.call(document.querySelectorAll('input[name="tg-mode"]'));

  function fmtPrice(v){ if(v === null || v === undefined || isNaN(Number(v))) return '—'; return '$' + Number(v).toFixed(4).replace('.', ','); }
  function fmtProb(v){ if(v === null || v === undefined || isNaN(Number(v))) return '—'; return (Number(v) * 100).toFixed(1).replace('.', ',') + '%'; }
  function fmtMoney(v, d){ if(v === null || v === undefined || isNaN(Number(v))) return '—'; d = d === undefined ? 2 : d; return '$' + Number(v).toFixed(d).replace('.', ','); }
  function fmtVol(v){ if(v === null || v === undefined || isNaN(Number(v))) return '—'; return Number(v).toFixed(0) + ' шт'; }

  function fillSelect(id, values, labelAll){
    var sel = document.getElementById(id);
    if(!sel) return;
    var cur = sel.value;
    sel.innerHTML = '';
    var o = document.createElement('option');
    o.value = 'all'; o.textContent = labelAll; sel.appendChild(o);
    values.forEach(function(v){
      var opt = document.createElement('option');
      opt.value = v; opt.textContent = v; sel.appendChild(opt);
    });
    sel.value = (values.indexOf(cur) !== -1) ? cur : 'all';
  }

  var stations = [];
  var statuses = [];
  events.forEach(function(ev){
    if(ev.station && stations.indexOf(ev.station) === -1) stations.push(ev.station);
    if(ev.status && statuses.indexOf(ev.status) === -1) statuses.push(ev.status);
  });
  stations.sort(); statuses.sort();
  fillSelect('station-filter', stations, 'Все станции');
  fillSelect('status-filter', statuses, 'Все статусы');

  var qInput = document.getElementById('q-filter');
  var kindSel = document.getElementById('kind-filter');
  var fromInput = document.getElementById('from-filter');
  var toInput = document.getElementById('to-filter');
  var resetBtn = document.getElementById('reset-filters');
  var resetEmpty = document.getElementById('reset-empty');
  var stSel = document.getElementById('station-filter');
  var st2 = document.getElementById('status-filter');

  function applyFilters(){
    if(state.kind === 'archive' && state.mode !== 'archive'){
      state.kind = 'all';
      if(kindSel) kindSel.value = 'all';
    }
    var filtered = [];
    rows.forEach(function(row){
      var idx = Number(row.getAttribute('data-idx'));
      var ev = events[idx];
      row.style.display = 'none';
      if(!ev) return;
      var ok = true;
      if(state.mode === 'events' && ev.kind === 'archive') ok = false;
      if(state.mode === 'archive' && ev.kind !== 'archive') ok = false;
      if(ok && state.q && (ev.search_text || '').indexOf(state.q) === -1) ok = false;
      if(ok && state.kind !== 'all' && ev.kind !== state.kind) ok = false;
      if(ok && state.station !== 'all' && ev.station !== state.station) ok = false;
      if(ok && state.status !== 'all' && ev.status !== state.status) ok = false;
      if(ok && state.from && (ev.day || '') < state.from) ok = false;
      if(ok && state.to && (ev.day || '') > state.to) ok = false;
      if(ok) filtered.push(row);
    });
    var pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
    if(state.page > pages) state.page = pages;
    if(state.page < 1) state.page = 1;
    var start = (state.page - 1) * PAGE_SIZE;
    filtered.slice(start, start + PAGE_SIZE).forEach(function(row){ row.style.display = ''; });
    if(countEl) countEl.textContent = 'Показано ' + filtered.length + ' из ' + events.length;
    if(emptyEl) emptyEl.hidden = filtered.length > 0;
    if(pager) pager.hidden = filtered.length <= PAGE_SIZE;
    if(pageInfo) pageInfo.textContent = 'Страница ' + state.page + ' из ' + pages + ' · по ' + PAGE_SIZE;
    if(prevBtn) prevBtn.disabled = state.page <= 1;
    if(nextBtn) nextBtn.disabled = state.page >= pages;
  }

  function setMode(mode){
    state.mode = mode;
    state.page = 1;
    if(mode === 'archive'){
      state.kind = 'all';
      if(kindSel) kindSel.value = 'all';
    }
    if(modeBtnEvents) modeBtnEvents.setAttribute('aria-selected', mode === 'events' ? 'true' : 'false');
    if(modeBtnArchive) modeBtnArchive.setAttribute('aria-selected', mode === 'archive' ? 'true' : 'false');
    applyFilters();
  }

  function doReset(){
    state = { q: '', kind: 'all', station: 'all', status: 'all', from: '', to: '', mode: state.mode, page: 1 };
    if(qInput) qInput.value = '';
    if(kindSel) kindSel.value = 'all';
    if(fromInput) fromInput.value = '';
    if(toInput) toInput.value = '';
    if(stSel) stSel.value = 'all';
    if(st2) st2.value = 'all';
    applyFilters();
  }

  if(modeBtnEvents) modeBtnEvents.addEventListener('click', function(){ setMode('events'); });
  if(modeBtnArchive) modeBtnArchive.addEventListener('click', function(){ setMode('archive'); });
  if(prevBtn) prevBtn.addEventListener('click', function(){ state.page--; applyFilters(); });
  if(nextBtn) nextBtn.addEventListener('click', function(){ state.page++; applyFilters(); });
  if(qInput) qInput.addEventListener('input', function(){ state.q = this.value.trim().toLowerCase(); state.page = 1; applyFilters(); });
  if(kindSel) kindSel.addEventListener('change', function(){ state.kind = this.value; state.page = 1; applyFilters(); });
  if(stSel) stSel.addEventListener('change', function(){ state.station = this.value; state.page = 1; applyFilters(); });
  if(st2) st2.addEventListener('change', function(){ state.status = this.value; state.page = 1; applyFilters(); });
  if(fromInput) fromInput.addEventListener('change', function(){ state.from = this.value; state.page = 1; applyFilters(); });
  if(toInput) toInput.addEventListener('change', function(){ state.to = this.value; state.page = 1; applyFilters(); });
  if(resetBtn) resetBtn.addEventListener('click', doReset);
  if(resetEmpty) resetEmpty.addEventListener('click', doReset);

  // ---------------- переключатель предпросмотр / отправка (отправка отключена)
  tgRadios.forEach(function(radio){
    radio.addEventListener('change', function(){
      if(!this.checked) return;
      if(this.value === 'send'){
        if(tgSendNote) tgSendNote.hidden = false;
        if(tgStatus) tgStatus.textContent = 'отправка отключена';
      } else {
        if(tgSendNote) tgSendNote.hidden = true;
        if(tgStatus) tgStatus.textContent = 'не отправлено';
      }
    });
  });

  // ---------------- предпросмотр Telegram
  function renderTelegram(ev){
    if(!tgBubble) return;
    if(ev){
      tgBubble.textContent = telegram.per_event[ev.uid] || telegram.default;
    } else {
      tgBubble.textContent = telegram.default;
    }
  }

  // ---------------- карточка
  var backdrop = document.getElementById('card-backdrop');
  var card = document.getElementById('card');
  var cardTitle = document.getElementById('card-title');
  var cardSub = document.getElementById('card-sub');
  var cardBody = document.getElementById('card-body');
  var lastFocus = null;

  function field(label, value, mono){
    var wrap = document.createElement('div');
    wrap.className = 'field';
    var dt = document.createElement('dt');
    dt.textContent = label;
    var dd = document.createElement('dd');
    if(mono) dd.className = 'mono';
    dd.textContent = value;
    wrap.appendChild(dt);
    wrap.appendChild(dd);
    return wrap;
  }

  function openCard(ev, trigger){
    if(!backdrop || !card) return;
    lastFocus = trigger || document.activeElement;
    var kindLabel = ev.kind === 'demo' ? 'Демонстрация' : ev.kind === 'paper' ? 'Бумажная запись' : 'Архивная оценка';
    cardTitle.textContent = ev.title || ev.event_id || '—';
    cardSub.textContent = kindLabel + (ev.note ? ' · ' + ev.note : '');

    cardBody.innerHTML = '';
    cardBody.appendChild(field('Источник', ev.source_file || '—', true));
    cardBody.appendChild(field('Тип записи', ev.source_label || kindLabel));
    cardBody.appendChild(field('Станция', ev.station || '—', true));
    cardBody.appendChild(field('Событие', ev.event_slug || ev.event_id || '—', true));
    cardBody.appendChild(field('День', ev.day || '—', true));
    cardBody.appendChild(field('Время решения', ev.decision_at || '—', true));
    cardBody.appendChild(field('Статус', (ev.status_label || ev.status || '—') + (ev.settlement ? ' · расчёт: ' + ev.settlement : '')));

    if(ev.forecast){
      var fc = ev.forecast;
      var parts = [];
      if(fc.run_time) parts.push('выпуск ' + fc.run_time);
      if(typeof fc.T === 'number') parts.push('T ecmwf ' + fc.T.toFixed(1) + '°F');
      if(typeof fc.T2 === 'number' && fc.T2 !== fc.T) parts.push('T gfs ' + fc.T2.toFixed(1) + '°F');
      if(fc.label) parts.push('диапазон: ' + fc.label);
      if(fc.prob !== null && fc.prob !== undefined) parts.push('P ' + fmtProb(fc.prob));
      cardBody.appendChild(field('Прогноз', parts.join(' · ') || '—'));
    } else {
      cardBody.appendChild(field('Прогноз', '— (нет в архивной записи)'));
    }

    if(ev.kind === 'paper'){
      cardBody.appendChild(field('Цена (VWAP)', (ev.price !== null && ev.price !== undefined ? fmtPrice(ev.price) : '—') + (ev.price_note ? ' (' + ev.price_note + ')' : ''), true));
      cardBody.appendChild(field('Объём', (ev.volume !== null && ev.volume !== undefined ? fmtVol(ev.volume) : '—')));
      cardBody.appendChild(field('Причина отказа', ev.reject_reason || '— (заявка исполнена)'));
    } else if(ev.kind === 'archive'){
      cardBody.appendChild(field('Момент выбора', ev.selected_moment || '—'));
      cardBody.appendChild(field('Цена момента', (ev.price !== null && ev.price !== undefined ? fmtPrice(ev.price) : '—') + (ev.price_note ? ' (' + ev.price_note + ')' : ''), true));
      cardBody.appendChild(field('PnL (момент)', (ev.pnl !== null && ev.pnl !== undefined ? fmtMoney(ev.pnl, 2) : '—'), true));
      cardBody.appendChild(field('Исход', ev.hit === true ? 'диапазон выиграл' : ev.hit === false ? 'диапазон не выиграл' : '—'));
      cardBody.appendChild(field('Прогноз', '— (нет в архивной записи)'));
      cardBody.appendChild(field('Объём', '— (нет в архивной записи)'));
      cardBody.appendChild(field('Причина отказа', '— (это наблюдение, не отказ)'));
    } else {
      cardBody.appendChild(field('Цена (ask)', (ev.price !== null && ev.price !== undefined ? fmtPrice(ev.price) : '—') + (ev.price_note ? ' (' + ev.price_note + ')' : ''), true));
      cardBody.appendChild(field('Объём', (ev.volume !== null && ev.volume !== undefined ? fmtVol(ev.volume) : '—')));
      cardBody.appendChild(field('Причина отказа', ev.reject_reason || '—'));
    }

    cardBody.appendChild(field('Полнота данных', (ev.completeness_present + '/' + ev.completeness_total + ' · ' + (ev.completeness_share !== null && ev.completeness_share !== undefined ? Math.round(ev.completeness_share * 100) + '%' : '—'))));
    if(ev.fields_missing && ev.fields_missing.length){
      cardBody.appendChild(field('Недостающие поля', ev.fields_missing.join(', ')));
    }
    var note = document.createElement('div');
    note.className = 'badge-note ' + (ev.kind === 'demo' ? 'demo' : '');
    note.textContent = ev.kind === 'demo'
      ? 'Демонстрационная запись — не данные настоящего события.'
      : ev.kind === 'archive'
        ? 'Архивная реконструкция — не доказательство своевременности.'
        : 'Бумажная (виртуальная) заявка — не отправлена, не факт.';
    cardBody.appendChild(note);

    renderTelegram(ev);
    backdrop.hidden = false;
    var closeBtn = document.getElementById('card-close');
    if(closeBtn) closeBtn.focus();
  }

  function closeCard(){
    backdrop.hidden = true;
    renderTelegram(null);
    if(lastFocus && lastFocus.focus) lastFocus.focus();
  }

  var closeBtn = document.getElementById('card-close');
  if(closeBtn) closeBtn.addEventListener('click', closeCard);
  if(backdrop) backdrop.addEventListener('click', function(e){ if(e.target === backdrop) closeCard(); });
  document.addEventListener('keydown', function(e){
    if(e.key === 'Escape'){
      if(backdrop && !backdrop.hidden) closeCard();
    }
    if(e.key === 'Tab' && backdrop && !backdrop.hidden){
      var focusables = card.querySelectorAll('button, a[href], [tabindex]:not([tabindex="-1"])');
      if(!focusables.length) return;
      var first = focusables[0], last = focusables[focusables.length - 1];
      if(e.shiftKey && document.activeElement === first){ e.preventDefault(); last.focus(); }
      else if(!e.shiftKey && document.activeElement === last){ e.preventDefault(); first.focus(); }
    }
  });

  rows.forEach(function(row){
    row.addEventListener('click', function(){
      var idx = Number(row.getAttribute('data-idx'));
      var ev = events[idx];
      if(ev) openCard(ev, row);
    });
  });

  // ---------------- копия в буфер
  if(copyBtn){
    copyBtn.addEventListener('click', function(){
      var text = tgBubble ? tgBubble.textContent : '';
      var done = function(){
        copyBtn.textContent = 'Скопировано';
        copyBtn.classList.add('copied');
        setTimeout(function(){ copyBtn.textContent = 'Скопировать текст'; copyBtn.classList.remove('copied'); }, 1800);
      };
      if(navigator.clipboard && navigator.clipboard.writeText){
        navigator.clipboard.writeText(text).then(done, function(){ legacyCopy(text, done); });
      } else {
        legacyCopy(text, done);
      }
    });
  }
  function legacyCopy(text, done){
    try{
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      done();
    } catch(e) {
      copyBtn.textContent = 'Не удалось скопировать — выделите текст вручную';
      copyBtn.classList.remove('copied');
    }
  }

  renderTelegram(null);
  applyFilters();
})();
"""


# ---------------------------------------------------------------------------
# HTML-генерация
# ---------------------------------------------------------------------------

def _row_html(ev: dict, idx: int) -> str:
    kind = ev["kind"]
    badge_cls = {"paper": "paper", "archive": "archive", "demo": "demo"}[kind]
    kind_badge = esc(ev["kind_label"])
    status_badge_cls = {
        "FILLED": "status-ok",
        "PENDING": "status-pending",
        "REJECTED": "status-rejected",
        "ARCHIVE": "status-archive",
    }.get(ev["status"], "status-pending")
    status_badge = esc(ev.get("status_label") or ev["status"])

    price = fmt_price(ev.get("price")) if ev.get("price") is not None else "—"
    volume = f"{ev['volume']:.0f} шт" if ev.get("volume") is not None else "—"
    comp = ev.get("completeness_share")
    comp_pct = f"{round(comp * 100)}%" if comp is not None else "—"
    comp_w = f"{round(comp * 100)}" if comp is not None else "0"

    if ev.get("kind") == "archive":
        sub_parts = []
        if ev.get("event_id"): sub_parts.append(esc(ev["event_id"]))
        if ev.get("selected_moment"): sub_parts.append(esc(ev["selected_moment"]))
        sub_text = " · ".join(sub_parts) if sub_parts else esc(ev.get("source_label") or "")
    else:
        sub_parts = []
        if ev.get("station"): sub_parts.append(esc(ev["station"]))
        if ev.get("day"): sub_parts.append(esc(ev["day"]))
        if ev.get("decision_at"): sub_parts.append(esc(fmt_dt(ev["decision_at"])))
        sub_text = " · ".join(sub_parts) if sub_parts else esc(ev.get("source_label") or "")

    title = esc(ev.get("event_slug") or ev.get("title") or ev["event_id"])

    station = esc(ev.get("station") or "")
    day = esc(ev.get("day") or "")
    return (
        f'<button type="button" class="event-row" role="listitem" data-idx="{idx}" '
        f'data-kind="{esc(kind)}" data-station="{station}" data-status="{esc(ev["status"])}" data-day="{day}" '
        f'aria-label="{esc(ev.get("title") or "")} — открыть карточку">'
        f'<span class="row-badge"><span class="badge {badge_cls}">{kind_badge}</span> '
        f'<span class="badge {status_badge_cls}">{status_badge}</span></span>'
        f'<span class="row-main"><span class="row-title">{title}</span>'
        f'<span class="row-sub">{sub_text}</span></span>'
        f'<span class="row-meta"><span class="row-price">{esc(price)}</span> '
        f'<span class="row-volume">{esc(volume)}</span> '
        f'<span class="row-comp"><span class="bar" aria-hidden="true"><i style="width:{comp_w}%"></i></span>'
        f'<span class="pct">{esc(comp_pct)}</span></span></span>'
        f'<span class="row-chev" aria-hidden="true">›</span>'
        f'</button>'
    )


def _tile_html(kind_cls: str, key: str, value: str, note: str) -> str:
    return (
        f'<div class="tile {kind_cls}"><div class="k">{esc(key)}</div>'
        f'<div class="v">{esc(value)}</div><div class="s">{esc(note)}</div></div>'
    )


def _page_template() -> str:
    return """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<meta name="description" content="Локальная панель одного события и журнала отказов: реальные бумажные записи и архивные оценки, явно маркированные демо-отказы.">
<title>Predix Weather — Панель события и журнала отказов</title>
<style>__CSS__</style>
</head>
<body>
<header class="mast"><div class="wrap">
  <div class="brand">
    <span class="logo">Predix Weather<small>09 · Панель и уведомления</small></span>
    <span class="badges">
      <span class="badge paper">Бумажное</span>
      <span class="badge archive">Архив</span>
      <span class="badge demo">Демо</span>
    </span>
  </div>
  <h1>Панель одного события и журнала отказов</h1>
  <p class="lead">Срез: <b>__SNAPSHOT__</b> · источник: __SRC_LIST__ · данные только для чтения, не отправляются.</p>
</div></header>

<main class="wrap">
  __DEMO_BANNER__
  <section aria-label="Режим списка">
    <div class="modes" role="tablist" aria-label="Режим списка">
      <button type="button" class="mode-btn" id="mode-events" role="tab" aria-selected="true">События и отказы <span class="mode-count">__MODE_EVENTS_COUNT__</span></button>
      <button type="button" class="mode-btn" id="mode-archive" role="tab" aria-selected="false">Архив оценок <span class="mode-count">__MODE_ARCHIVE_COUNT__</span></button>
    </div>
    __ARCHIVE_NOTE__
  </section>

  <section aria-label="Сводка">
    <div class="tiles" id="tiles">__TILES__</div>
  </section>

  <section aria-label="Фильтры">
    <div class="filters" role="group" aria-label="Фильтры по событиям">
      <div class="filter-item">
        <label for="q-filter">Поиск</label>
        <input id="q-filter" type="search" placeholder="Станция, событие, ID…" autocomplete="off">
      </div>
      <div class="filter-item">
        <label for="kind-filter">Тип записи</label>
        <select id="kind-filter">
          <option value="all">Все записи</option>
          <option value="paper">Бумажные</option>
          <option value="archive">Архивные</option>
          <option value="demo">Демо</option>
        </select>
      </div>
      <div class="filter-item">
        <label for="station-filter">Станция</label>
        <select id="station-filter"><option value="all">Все станции</option></select>
      </div>
      <div class="filter-item">
        <label for="status-filter">Статус</label>
        <select id="status-filter"><option value="all">Все статусы</option></select>
      </div>
      <div class="filter-item">
        <label for="from-filter">С</label>
        <input id="from-filter" type="date">
      </div>
      <div class="filter-item">
        <label for="to-filter">По</label>
        <input id="to-filter" type="date">
      </div>
      <button type="button" class="reset" id="reset-filters">Сбросить</button>
      <span class="count" id="count" role="status" aria-live="polite">__COUNT__</span>
    </div>
  </section>

  <section aria-label="События">
    <h2>События</h2>
    <p class="lead">Сроки и статусы: <b>бумажные</b> — виртуальные заявки (не отправлены); <b>архивные</b> — оценка, реконструированная из отчёта eval; <b>демо</b> — синтетические записи, не факты.</p>
    <div class="events" role="list" aria-label="Список событий">
      __ROWS_HTML__
    </div>
    <nav class="pager" id="pager" role="navigation" aria-label="Страницы списка" hidden>
      <button type="button" id="page-prev">← Назад</button>
      <span class="page-info" id="page-info">Страница 1 из 1</span>
      <button type="button" id="page-next">Вперёд →</button>
    </nav>
    <div id="empty-state" class="empty" hidden>
      <p>Ничего не найдено по текущим фильтрам.</p>
      <button type="button" class="reset" id="reset-empty">Сбросить фильтры</button>
    </div>
    <div class="legend">
      <span><span class="badge paper">Бумажное</span> виртуальная заявка — не отправлена</span>
      <span><span class="badge archive">Архив</span> оценка реконструирована из отчёта eval</span>
      <span><span class="badge demo">Демо</span> синтетическая запись</span>
    </div>
    <noscript><p>JavaScript выключен: карточка события и фильтры недоступны. Список событий доступен только в браузере с включённым JS.</p></noscript>
  </section>

  <section class="tg" aria-label="Предпросмотр Telegram-сообщения">
    <h2>Предпросмотр Telegram-сообщения
      <span class="badge status-archive" id="tg-status">не отправлено</span>
    </h2>
    <p class="sub">Сообщение формируется из выбранного события (или сводки по умолчанию). По умолчанию — предпросмотр; отправка не выполняется.</p>
    <div class="tg-modes" role="radiogroup" aria-label="Режим уведомлений">
      <label><input type="radio" name="tg-mode" value="preview" checked> Предпросмотр</label>
      <label><input type="radio" name="tg-mode" value="send"> Отправка</label>
    </div>
    <p class="tg-send-note" id="tg-send-note" hidden>Отправка отключена: нужен адаптер с явным согласием человека (флаг --notify-mode send --notify-consent). Сообщение не отправлено.</p>
    <div class="tg-bubble" id="tg-bubble">__DEFAULT_MESSAGE__</div>
    <p class="tg-note">Кнопка копирует текст в буфер обмена — ничего не отправляется.</p>
    <button type="button" id="copy-btn">Скопировать текст</button>
  </section>
</main>

<footer class="wrap">
  <p>Predix Weather · исследовательский контур · данные только для чтения · <b>не инвестиционная рекомендация</b>. Архивные оценки и демо-записи не являются фактами. Источник: __SRC_LIST__.</p>
</footer>

<div class="card-backdrop" id="card-backdrop" hidden>
  <div class="card" id="card" role="dialog" aria-modal="true" aria-labelledby="card-title">
    <button type="button" class="card-close" id="card-close" aria-label="Закрыть карточку">×</button>
    <h3 id="card-title">—</h3>
    <p class="sub" id="card-sub">—</p>
    <dl id="card-body"></dl>
  </div>
</div>

<script type="application/json" id="dashboard-data">__DATA_JSON__</script>
<script type="application/json" id="telegram-messages">__TG_JSON__</script>
<script>__JS__</script>
</body>
</html>"""


def render_html(payload: dict) -> str:
    meta = payload.get("meta") or {}
    events = payload.get("events") or []

    paper_count = meta.get("real_count", 0)
    archive_count = meta.get("archive_count", 0)
    archive_total = meta.get("archive_total", archive_count)
    archive_truncated = bool(meta.get("archive_truncated"))
    demo_count = meta.get("demo_count", 0)
    total = meta.get("total_events", len(events))
    events_count = paper_count + demo_count
    archive_label = f"{archive_count} из {archive_total}" if archive_truncated else str(archive_count)
    archive_note = ""
    if archive_truncated:
        archive_note = (
            '<p class="archive-note" role="note"><b>Архив усечён:</b> в отдельном режиме показаны '
            f"последние {archive_count} из {archive_total} архивных оценок "
            f"(--archive-limit {meta.get('archive_limit')}; --all-archive — все).</p>"
        )
    elif archive_count:
        archive_note = (
            '<p class="archive-note" role="note"><b>Архив:</b> '
            f"{archive_count} архивных оценок (реконструкция из eval, не факт) вынесены в отдельный режим «Архив оценок».</p>"
        )

    snapshot = meta.get("snapshot_at")
    snapshot_display = fmt_snapshot(snapshot) if snapshot else "неизвестен"

    def kind_share(kind: str):
        shares = [ev.get("completeness_share") for ev in events if ev.get("kind") == kind and ev.get("completeness_share") is not None]
        return round(sum(shares) / len(shares) * 100) if shares else None

    shares = [ev.get("completeness_share") for ev in events if ev.get("completeness_share") is not None]
    completeness = f"{round(sum(shares) / len(shares) * 100)}%" if shares else "—"
    kind_parts = []
    for kind, label in (("paper", "бумага"), ("archive", "архив"), ("demo", "демо")):
        s = kind_share(kind)
        if s is not None:
            kind_parts.append(f"{label} {s}%")
    completeness_note = " · ".join(kind_parts) if kind_parts else "нет событий"

    rows_html = "\n".join(_row_html(ev, i) for i, ev in enumerate(events))
    default_message = telegram_default(payload)

    data_json = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    per_event = {ev["uid"]: telegram_message(ev) for ev in events}
    tg_json = json.dumps({"default": default_message, "per_event": per_event}, ensure_ascii=False).replace("<", "\\u003c")

    demo_banner = ""
    if demo_count:
        demo_banner = (
            '<div class="banner demo" role="note"><b>Демо.</b> На странице есть демонстрационная запись отказа '
            "(синтетический отказ, не факт). Она отмечена фиолетовым бейджем «Демо» и не должна считаться реальным событием.</div>"
        )

    tiles = [
        _tile_html("", "Срез данных", snapshot_display, "дата и момент среза по локальным источникам"),
        _tile_html("", "События", str(total), f"в выборке: {paper_count} бумажных · {archive_count} архивных" + (f" · {demo_count} демо" if demo_count else "")),
        _tile_html("warn", "Архивных", str(archive_count), "оценки реконструированы, не факт" + (f" (из {archive_total})" if archive_truncated else "")),
        _tile_html("purple", "Демо-отказ", str(demo_count), "синтетическая запись, не факт" if demo_count else "нет демонстрационных записей"),
        _tile_html("", "Полнота данных", completeness, completeness_note),
    ]
    tiles_html = "\n".join(tiles)

    src_files = meta.get("source_files") or []
    src_list = ", ".join(esc(f) for f in src_files) if src_files else "нет источников"

    page = _page_template()
    replacements = {
        "__CSS__": CSS,
        "__JS__": JS,
        "__SNAPSHOT__": esc(snapshot_display),
        "__SRC_LIST__": src_list,
        "__DEMO_BANNER__": demo_banner,
        "__TILES__": tiles_html,
        "__COUNT__": f"Показано {len(events)} из {len(events)}",
        "__MODE_EVENTS_COUNT__": str(events_count),
        "__MODE_ARCHIVE_COUNT__": archive_label,
        "__ARCHIVE_NOTE__": archive_note,
        "__ROWS_HTML__": rows_html,
        "__DEFAULT_MESSAGE__": esc(default_message),
        "__DATA_JSON__": data_json,
        "__TG_JSON__": tg_json,
    }
    for key, value in replacements.items():
        page = page.replace(key, value)
    return page


# ---------------------------------------------------------------------------
# Запись страницы
# ---------------------------------------------------------------------------

def write_page(payload: dict, out_path: "Path | str") -> "Path":
    from pathlib import Path
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(payload), encoding="utf-8")
    return out
