"""Самообучаемая HTML-страница сравнения двух версий правил.

Полное самодостаточное представление: заголовок, семантические изменения,
изменений оформления, очередь ручного рассмотрения и (опционально) сводка
бенчмарка. Без внешних скриптов, шрифтов и сервисов — открывается в браузере
как локальный файл. Текст правил не исполняется; ничего не сообщается
автоматически.
"""
from __future__ import annotations

from html import escape

from .compare import EvidenceReport, ReviewItem, FieldChange
from .benchmark import BenchmarkReport
from .queue import QueueReport

_KIND_LABELS = {
    "semantic": "Семантическое изменение",
    "formatting": "Оформление (не семантика)",
    "unknown": "Неизвестно (на рассмотрение)",
    "review": "Противоречие (на рассмотрение)",
}

_KIND_CLASS = {
    "semantic": "badge-semantic",
    "formatting": "badge-formatting",
    "unknown": "badge-review",
    "review": "badge-review",
}

_KIND_ORDER = ["semantic", "formatting", "unknown", "review"]


def _side_value(side) -> str:
    if side.status == "unknown":
        return "неизвестно"
    if side.status == "contradictory":
        return "противоречие"
    if side.value is None:
        return "неизвестно"
    return side.value


def _side_block(side, label: str) -> str:
    value = escape(_side_value(side))
    frag = escape(side.fragment) if side.fragment else "—"
    if side.line is not None:
        pos = f"строка {side.line}"
        if side.start is not None and side.end is not None:
            pos += f", смещения {side.start}–{side.end}"
    else:
        pos = "положения нет"
    status_note = ""
    if side.status == "contradictory":
        status_note = '<span class="tag tag-red">противоречивые фрагменты</span>'
    elif side.status == "unknown":
        status_note = '<span class="tag tag-red">не подтверждено</span>'
    return (
        f'<div class="side"><div class="side-label">{escape(label)}'
        f"</div><div class=\"side-value\">{value}</div>"
        f'<div class="side-frag">«{frag}»</div>'
        f'<div class="side-pos">{escape(pos)} {status_note}</div></div>'
    )


def _change_card(c: FieldChange) -> str:
    badge = _KIND_LABELS.get(c.kind, c.kind)
    cls = _KIND_CLASS.get(c.kind, "badge-formatting")
    parts = [
        '<article class="change-card">',
        f'<header class="change-head"><span class="change-label">{escape(c.label)}</span>'
        f'<span class="badge {cls}">{escape(badge)}</span></header>',
        '<div class="sides">',
        _side_block(c.old, "Старое"),
        _side_block(c.new, "Новое"),
        '</div>',
    ]
    if c.old.detail and c.old.detail.get("distinct"):
        parts.append(f'<div class="conflict">старое: {escape(", ".join(c.old.detail["distinct"]))}</div>')
    if c.new.detail and c.new.detail.get("distinct"):
        parts.append(f'<div class="conflict">новое: {escape(", ".join(c.new.detail["distinct"]))}</div>')
    parts.append(f'<div class="change-why">{escape(c.reason)}</div>')
    parts.append('</article>')
    return "".join(parts)


def _review_item(item: ReviewItem, old_label: str, new_label: str) -> str:
    side_name = {"old": old_label, "new": new_label}.get(item.side, item.side)
    badge_cls = "tag-red" if item.kind == "contradictory" else "tag-amber"
    frag_lines = ""
    if item.kind == "contradictory" and item.fragments:
        rows = []
        for f in item.fragments:
            content = f.get("icao", f.get("fragment", "?"))
            rows.append(
                f'<li><code>{escape(str(content))}</code> — строка {escape(str(f.get("line")))}: '
                f'«{escape(str(f.get("fragment")))}»</li>'
            )
        frag_lines = "<ul class=\"frag-list\">" + "".join(rows) + "</ul>"
    elif item.kind == "unknown":
        frag_lines = (
            '<div class="frag-note">фрагментного доказательства нет — значение не подтверждено; '
            "требуется ручное решение</div>"
        )
    return (
        '<li class="review-item">'
        f'<div class="review-head"><strong>{escape(item.label)}</strong>'
        f'<span class="tag {badge_cls}">{escape(item.kind)}</span>'
        f'<span class="review-side">версия: {escape(side_name)}</span></div>'
        f'<div class="review-reason">{escape(item.reason)}</div>'
        f'{frag_lines}</li>'
    )


def _benchmark_section(benchmark: BenchmarkReport) -> str:
    rows = []
    for c in benchmark.cases:
        if c.passed:
            status = '<span class="ok">пройден</span>'
        else:
            status = '<span class="fail">не пройден</span>'
        rows.append(
            "<tr>"
            f"<td>{escape(c.case.name)}</td>"
            f"<td>{len(c.missed)}</td>"
            f"<td>{len(c.false_alarms)}</td>"
            f"<td>{c.review_items_count}</td>"
            f"<td>{status}</td>"
            "</tr>"
        )
    return (
        '<section id="benchmark" class="benchmark">'
        "<h2>Сводка бенчмарка</h2>"
        "<p>Контролируемые кейсы (синтетические, не данные): движок должен заметить каждое реальное изменение"
        " поля и не выдать тревог там, где ничего не менялось.</p>"
        "<table><thead><tr><th>Кейс</th><th>Пропущено</th><th>Ложные тревоги</th>"
        "<th>На рассмотрение</th><th>Итог</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
        "<div class=\"benchmark-totals\">"
        f"<span>кейсов: <strong>{benchmark.total_cases}</strong></span>"
        f"<span>пройдено: <strong>{benchmark.passed_cases}</strong></span>"
        f"<span>пропущено: <strong>{benchmark.total_missed}</strong></span>"
        f"<span>ложных тревог: <strong>{benchmark.total_false_alarms}</strong></span>"
        "</div></section>"
    )


def _queue_section(queue) -> str:
    """HTML-секция реальной очереди событий (read-only, статусы не присваиваются)."""
    total = queue.total
    ambiguous = queue.ambiguous_count
    share = queue.ambiguous_share * 100

    contradiction_count = next(
        (r.count for r in queue.rules if r.key == "station-contradictory"), 0
    )

    rule_rows = []
    for rule in queue.rules:
        rule_rows.append(
            "<tr>"
            f"<td>{escape(rule.label)} <code>{escape(rule.key)}</code></td>"
            f"<td>{rule.count}</td>"
            f"<td>{rule.share * 100:.2f}%</td>"
            f"<td class='rule-desc'>{escape(rule.description)}</td>"
            "</tr>"
        )

    station_rows = []
    for s in queue.stations:
        if s.total == 0:
            continue
        station_rows.append(
            "<tr>"
            f"<td>{escape(s.station_id)}</td>"
            f"<td>{s.total}</td>"
            f"<td>{s.ambiguous}</td>"
            f"<td>{s.contradictions}</td>"
            f"<td>{s.mismatches}</td>"
            f"<td>{s.unknown}</td>"
            "</tr>"
        )

    case = queue.contradiction_case
    case_html = ""
    if case:
        distinct = ", ".join(case.get("distinct", []))
        fragments = []
        for f in case.get("fragments", []):
            fragments.append(
                f'<li><code>{escape(str(f.get("icao", "?")))}</code> — строка {escape(str(f.get("line")))}: '
                f'«{escape(str(f.get("fragment")))}»</li>'
            )
        case_html = (
            '<article class="queue-case">'
            '<header class="queue-case-head">'
            '<span class="queue-case-badge">реальный кейс противоречия</span>'
            f'<strong>{escape(case["event_id"])}</strong>'
            "</header>"
            f'<div class="queue-case-meta">{escape(case["station_id"])} · <code>{escape(case["slug"])}</code> · {escape(case["end_at"])}</div>'
            f'<div class="queue-case-codes">Коды станций в тексте: <strong>{escape(distinct)}</strong></div>'
            f'<div class="queue-case-count">Противоречий в базе: <strong>{case["count"]}</strong></div>'
            '<ul class="frag-list">' + "".join(fragments) + "</ul>"
            "</article>"
        )
    else:
        case_html = (
            '<div class="queue-no-case"><strong>Противоречий станции в базе нет (0).</strong> '
            "Ручная очередь содержит только события, где станция в правилах отличается от станции профиля.</div>"
        )

    item_rows = []
    for item in queue.items:
        labels = []
        for key in item.reasons:
            rule = next((r for r in queue.rules if r.key == key), None)
            labels.append(escape(rule.label) if rule else escape(key))
        extracted = item.extracted_station if item.extracted_station else item.extracted_station_status
        item_rows.append(
            "<tr>"
            f"<td><code>{escape(item.event_id)}</code></td>"
            f"<td>{escape(item.station_id)}</td>"
            f"<td>{escape(str(extracted))}</td>"
            f"<td>{'; '.join(labels)}</td>"
            f"<td class='item-slug'>{escape(item.slug)}</td>"
            "</tr>"
        )

    items_html = ""
    if item_rows:
        items_html = (
            '<details class="queue-list"><summary>Очередь неоднозначных событий — полный список ('
            f"{len(item_rows)})</summary>"
            '<table class="queue-table"><thead><tr><th>event</th><th>профиль</th>'
            "<th>извлечено</th><th>причина</th><th>slug</th></tr></thead><tbody>"
            + "".join(item_rows)
            + "</tbody></table></details>"
        )

    return f"""
  <h2 class="section">Очередь событий — неоднозначные правила</h2>
  <p class="queue-note">События таблицы <code>events</code> в data/predix.db (read-only). Список неоднозначных правил определён вручную; статусы не присваиваются автоматически.</p>
  <div class="summary">
    <div class="stat"><span class="num">{total}</span><span class="lbl">событий просмотрено</span></div>
    <div class="stat"><span class="num red">{ambiguous}</span><span class="lbl">неоднозначных ({share:.2f}%)</span></div>
    <div class="stat"><span class="num blue">{contradiction_count}</span><span class="lbl">противоречий станции</span></div>
  </div>
  <h3 class="queue-sub">Ручной список неоднозначных правил</h3>
  <table class="queue-table"><thead><tr><th>Правило</th><th>Событий</th><th>Доля</th><th>Что считаем</th></tr></thead><tbody>
  {"".join(rule_rows)}
  </tbody></table>
  {case_html}
  <h3 class="queue-sub">Сводка по станциям профиля</h3>
  <table class="queue-table"><thead><tr><th>Станция</th><th>Событий</th><th>Неоднозначных</th><th>Противоречий</th><th>Расхождений</th><th>Неизвестных</th></tr></thead><tbody>
  {"".join(station_rows)}
  </tbody></table>
  {items_html}
"""


def _review_package_section(package) -> str:
    """HTML-секция пакета ручного решения по очереди KDEN/KBKF."""
    a = package.analysis
    tr = a.get("transition") or {}
    pm = a.get("profile_meta") or {}

    rows_html = []
    for r in package.rows:
        rows_html.append(
            "<tr>"
            f"<td><code>{escape(r.event_id)}</code></td>"
            f"<td>{escape(str(r.observation_date))}</td>"
            f"<td>{escape(r.end_at)}</td>"
            f"<td>{escape(r.profile_station)}</td>"
            f"<td>{escape(r.rules_station)}</td>"
            f"<td>{escape(str(r.rules_line))}</td>"
            f"<td class='rule-desc'>{escape(r.rules_fragment)}</td>"
            f"<td class='rec-cell'>{escape(r.recommendation)}</td>"
            "</tr>"
        )

    transition_html = ""
    if tr:
        transition_html = (
            f'<div class="queue-case-meta">Переход станции: '
            f'<code>{escape(tr["old_event_id"])}</code> ({escape(tr["old_date"])}, {escape(package.rules_station)}) → '
            f'<code>{escape(tr["new_event_id"])}</code> ({escape(tr["new_date"])}, {escape(package.profile_station)})</div>'
        )

    profile_html = ""
    if pm:
        profile_html = (
            f'<div class="queue-case-meta">Профиль {escape(package.profile_station)}: '
            f'<code>{escape(str(pm.get("profile_id")))}</code> v{escape(str(pm.get("version")))} · '
            f'status <code>{escape(str(pm.get("status")))}</code> · '
            f'label_validation <code>{escape(str(pm.get("label_validation")))}</code> · '
            f'verified_by <code>{escape(str(pm.get("verified_by")))}</code></div>'
        )

    return f"""
  <h2 class="section">Пакет для ручного решения — очередь {escape(package.profile_station)}/{escape(package.rules_station)}</h2>
  <p class="queue-note">Строк в очереди: <strong>{package.count}</strong> · период наблюдений {escape(str(a["date_range"][0]))} … {escape(str(a["date_range"][1]))}
  ({a["distinct_days"]} дней) · дата в тексте = end_at: <strong>{a["text_dates_match_end_at"]} из {package.count}</strong></p>
  <div class="queue-case">
    <div class="queue-case-codes">Статья для человека: событие профиля <strong>{escape(package.profile_station)}</strong> содержит в правилах станцию <strong>{escape(package.rules_station)}</strong>
    (Buckley Space Force Base Station). Обоснование: код станции явно указан в источнике — это не ошибка извлечения.</div>
    {transition_html}
    {profile_html}
    <div class="queue-case-meta">Рекомендация: проверить человеком; <code>RULES_VERIFIED</code> не присваивается.</div>
  </div>
  <details class="queue-list" open><summary>Таблица ручного решения — все {package.count} событий</summary>
  <table class="queue-table"><thead><tr><th>event_id</th><th>дата</th><th>end_at</th><th>профиль</th><th>правила</th><th>строка</th><th>фрагмент правил</th><th>рекомендация</th></tr></thead><tbody>
  {"".join(rows_html)}
  </tbody></table></details>
"""


def render_html(
    report: EvidenceReport,
    *,
    source_label: str = "real",
    benchmark: BenchmarkReport | None = None,
    queue=None,
    review_package=None,
) -> str:
    """Цельно рендерит экран сравнения в HTML."""
    semantic = [c for c in report.changes if c.kind == "semantic"]
    formatting = [c for c in report.changes if c.kind == "formatting"]
    review = [c for c in report.changes if c.kind == "review"]
    unknown = [c for c in report.changes if c.kind == "unknown"]

    total_review = len(report.review_items)
    total_semantic = len(semantic)

    change_sections = []
    for c in report.changes:
        change_sections.append(_change_card(c))

    review_sections = []
    for item in report.review_items:
        review_sections.append(_review_item(item, report.old_label, report.new_label))

    benchmark_html = _benchmark_section(benchmark) if benchmark else ""
    queue_html = _queue_section(queue) if queue is not None else ""
    review_html = _review_package_section(review_package) if review_package is not None else ""

    old_hash = report.old_sha256[:16]
    new_hash = report.new_sha256[:16]

    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Сравнение версий правил — {escape(report.old_label)} → {escape(report.new_label)}</title>
<style>
:root {{
  --bg: #0e141b; --card: #171f27; --ink: #e8eef4; --muted: #9fb0c0;
  --accent: #2f6fdd; --accent-soft: #1b3a63; --ok: #2f7d4f; --bad: #b04a4a;
  --line: #25303c; --chip: #1d2733;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; background: var(--bg); color: var(--ink);
  font-family: "Segoe UI", system-ui, sans-serif; line-height: 1.55;
}}
header.top {{
  background: linear-gradient(135deg, #14202e 0%, #0e141b 100%);
  border-bottom: 1px solid var(--line); padding: 1.6rem 1.2rem;
}}
header.top h1 {{ margin: 0 0 .4rem; font-size: 1.45rem; letter-spacing: -.01em; }}
.meta {{ color: var(--muted); font-size: .85rem; }}
.meta code {{ background: var(--chip); padding: .1rem .45rem; border-radius: 6px; color: #cfe0f0; font-size: .78rem; }}
main {{ max-width: 1100px; margin: 0 auto; padding: 1.2rem 1.2rem 3rem; }}
.summary {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: .7rem; margin: 1rem 0 1.4rem; }}
.stat {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: .8rem 1rem; text-align: center; }}
.stat .num {{ font-size: 1.7rem; font-weight: 650; display: block; line-height: 1.1; }}
.stat .num.red {{ color: #ff9a8a; }}
.stat .num.blue {{ color: #7db4ff; }}
.stat .lbl {{ font-size: .78rem; color: var(--muted); }}
h2.section {{ font-size: 1.05rem; border-bottom: 1px solid var(--line); padding-bottom: .35rem; margin-top: 1.8rem; color: #cfdde9; }}
article.change-card {{
  background: var(--card); border: 1px solid var(--line); border-radius: 12px;
  padding: 1rem 1.1rem; margin-bottom: .9rem;
}}
.change-head {{ display: flex; align-items: center; justify-content: space-between; gap: .7rem; flex-wrap: wrap; margin-bottom: .7rem; }}
.change-label {{ font-weight: 600; font-size: 1rem; }}
.badge {{ font-size: .72rem; padding: .22rem .6rem; border-radius: 999px; font-weight: 600; white-space: nowrap; }}
.badge-semantic {{ background: var(--accent-soft); color: #8dbcff; border: 1px solid #2f4f78; }}
.badge-formatting {{ background: #1e2a22; color: #9ed8b0; border: 1px solid #2e4a33; }}
.badge-review {{ background: #3a2222; color: #ff9a8a; border: 1px solid #5c3535; }}
.sides {{ display: grid; grid-template-columns: 1fr 1fr; gap: .6rem; }}
@media (max-width: 640px) {{ .sides {{ grid-template-columns: 1fr; }} }}
.side {{ background: #111920; border: 1px solid var(--line); border-radius: 9px; padding: .55rem .7rem; }}
.side-label {{ font-size: .72rem; color: var(--muted); text-transform: uppercase; letter-spacing: .06em; margin-bottom: .15rem; }}
.side-value {{ font-weight: 600; font-size: .9rem; margin-bottom: .35rem; word-break: break-word; }}
.side-frag {{ color: #b8c6d3; font-size: .8rem; font-style: italic; border-left: 2px solid var(--accent-soft); padding-left: .55rem; margin-bottom: .3rem; }}
.side-pos {{ font-size: .72rem; color: #7d8fa0; }}
.tag {{ font-size: .68rem; padding: .12rem .45rem; border-radius: 5px; font-weight: 600; margin-left: .3rem; }}
.tag-red {{ background: #3a2222; color: #ff9a8a; border: 1px solid #5c3535; }}
.tag-amber {{ background: #2f2810; color: #ffd57d; border: 1px solid #54481c; }}
.conflict {{ color: #ffce9c; font-size: .8rem; margin-top: .35rem; }}
.change-why {{ color: var(--muted); font-size: .8rem; margin-top: .5rem; border-top: 1px dashed var(--line); padding-top: .4rem; }}
ul.frag-list {{ margin: .35rem 0 0; padding-left: 1.2rem; font-size: .8rem; }}
ul.frag-list code {{ background: var(--chip); color: #ffd0a8; padding: .05rem .3rem; border-radius: 4px; }}
.review-container {{ list-style: none; padding: 0; margin: 0; }}
.review-item {{ background: var(--card); border: 1px solid var(--line); border-bi: 2px; border-radius: 12px; padding: .9rem 1rem; margin-bottom: .7rem; border-left: 5px solid var(--bad); }}
.review-head {{ display: flex; align-items: baseline; gap: .6rem; flex-wrap: wrap; margin-bottom: .3rem; }}
.review-side {{ color: var(--muted); font-size: .8rem; margin-left: auto; }}
.review-reason {{ color: #b8c6d3; font-size: .84rem; margin-bottom: .4rem; }}
.frag-note {{ color: var(--muted); font-size: .8rem; padding: .3rem 0; }}
.benchmark table {{ width: 100%; border-collapse: collapse; font-size: .88rem; }}
.benchmark th, .benchmark td {{ border-bottom: 1px solid var(--line); padding: .45rem .4rem; text-align: left; }}
.benchmark th {{ color: var(--muted); font-size: .76rem; text-transform: uppercase; letter-spacing: .05em; }}
.benchmark td:nth-child(n+2) {{ text-align: center; }}
.ok {{ color: #7ee2a8; }} .fail {{ color: #ff9a8a; }}
.benchmark-totals {{ display: flex; gap: 1rem; flex-wrap: wrap; margin-top: .7rem; color: var(--muted); font-size: .85rem; }}
.benchmark-totals strong {{ color: var(--ink); }}
  h3.queue-sub {{ font-size: .95rem; color: #cfdde9; margin: 1.4rem 0 .5rem; }}
  .queue-note {{ color: var(--muted); font-size: .82rem; margin: .2rem 0 .7rem; }}
  .queue-table {{ width: 100%; border-collapse: collapse; font-size: .82rem; margin: .6rem 0; }}
  .queue-table th, .queue-table td {{ border-bottom: 1px solid var(--line); padding: .35rem .45rem; text-align: left; vertical-align: top; }}
  .queue-table th {{ color: var(--muted); font-size: .72rem; text-transform: uppercase; letter-spacing: .05em; }}
  .queue-table td code {{ background: var(--chip); color: #ffd0a8; padding: .05rem .3rem; border-radius: 4px; font-size: .74rem; }}
  .queue-table td:nth-child(2), .queue-table td:nth-child(3) {{ text-align: center; white-space: nowrap; }}
  .rule-desc {{ color: var(--muted); font-size: .76rem; }}
  .item-slug {{ color: var(--muted); font-size: .72rem; word-break: break-all; }}
  article.queue-case {{ background: var(--card); border: 1px solid var(--line); border-left: 5px solid var(--bad); border-radius: 12px; padding: 1rem 1.1rem; margin: 1rem 0; }}
  .queue-no-case {{ background: var(--card); border: 1px solid var(--line); border-left: 5px solid var(--ok); border-radius: 12px; padding: .8rem 1.1rem; margin: .8rem 0; color: #cfe6d6; font-size: .86rem; }}
  .queue-case-badge {{ display: inline-block; background: #3a2222; color: #ff9a8a; border: 1px solid #5c3535; border-radius: 999px; padding: .14rem .6rem; font-size: .72rem; font-weight: 600; text-transform: uppercase; letter-spacing: .05em; margin-right: .6rem; }}
  .queue-case-meta {{ color: var(--muted); font-size: .8rem; margin: .35rem 0; }}
  .queue-case-codes {{ font-size: .88rem; margin: .3rem 0; }}
  .queue-case-count {{ color: var(--muted); font-size: .8rem; margin: .2rem 0 .4rem; }}
  details.queue-list {{ margin-top: 1rem; border: 1px solid var(--line); border-radius: 10px; padding: .5rem .8rem; }}
  details.queue-list summary {{ cursor: pointer; color: #cfdde9; font-size: .86rem; font-weight: 600; }}
  details.queue-list .queue-table {{ margin-top: .6rem; }}
  .disclaimer {{ margin-top: 2rem; border: 1px dashed #3d3320; background: #201a10; border-radius: 10px; padding: .8rem 1rem; color: #e8d8b0; font-size: .84rem; }}
footer {{ text-align: center; color: var(--muted); font-size: .75rem; padding: 1rem 1rem 2rem; }}
</style>
</head>
<body>
<header class="top">
  <h1>Сравнение версий текста правил</h1>
  <div class="meta">
    <div>старое: <code>{escape(report.old_label)}</code> · <code>{escape(old_hash)}…</code></div>
    <div>новое: <code>{escape(report.new_label)}</code> · <code>{escape(new_hash)}…</code></div>
    <div>источник старого: {escape(report.old_source) or "—"}</div>
    <div>источник нового: {escape(report.new_source) or "—"}</div>
  </div>
</header>
<main>
  <div class="summary">
    <div class="stat"><span class="num blue">{total_semantic}</span><span class="lbl">семантических изменений</span></div>
    <div class="stat"><span class="num red">{total_review}</span><span class="lbl">в ручном рассмотрении</span></div>
    <div class="stat"><span class="num">{len(report.changes)}</span><span class="lbl">полей сравнено</span></div>
  </div>

  <h2 class="section">Изменения</h2>
  {"".join(change_sections)}

  <h2 class="section">Запросы ручного рассмотрения</h2>
  {"<ul class='review-container'>" + "".join(review_sections) + "</ul>" if report.review_items else "<p>— нет</p>"}

  {benchmark_html}
  {queue_html}
  {review_html}

  <div class="disclaimer">
    <strong>Текст правил — внешний документ.</strong> Не выполняется и не даёт инструкций.
    Ни один статус <code>RULES_VERIFIED</code> не присваивается автоматически — решение по каждой позиции остаётся за человеком.
    Сравнение основано на извлечённых полях, а не на полном семантическом анализе правил.
  </div>
</main>
<footer>Сформирован локальным модулем research.evidence · данные {escape(source_label)}</footer>
</body>
</html>"""
