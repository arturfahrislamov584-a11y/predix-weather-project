"""Точка входа локального сравнения версий текста правил.

Запуск из корня репозитория:
    python -m predix.research.evidence
    python -m predix.research.evidence --json
    python -m predix.research.evidence --synthetic
    python -m predix.research.evidence --station KDEN --out report.md
    python -m predix.research.evidence --old-event polymarket:123 --new-event polymarket:456

Данные (единственные): events.description из data/predix.db — база открывается
только для чтения (SQLite mode=ro). Текст правил не исполняется.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from ..health.core import open_readonly
from ...audit.rules_audit import station_hint_from_rules
from .compare import compare_versions
from .benchmark import run_benchmark, render_benchmark
from .screen import render_html
from .queue import build_queue, render_queue_text
from .review import build_review_package, write_review_package

DEFAULT_STATION = "KDEN"


def _load_events(conn, station_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT event_id, slug, end_at, description FROM events "
        "WHERE station_id=? AND description IS NOT NULL ORDER BY end_at",
        (station_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _groups_by_hint(rows: list[dict]) -> list[tuple[str | None, list[dict]]]:
    """Группирует события по станции в тексте правил (hint), сохраняя порядок."""
    groups: list[tuple] = []
    for r in rows:
        hint = station_hint_from_rules(r["description"])
        if groups and groups[-1][0] == hint:
            groups[-1][1].append(r)
        else:
            groups.append((hint, [r]))
    return groups


def pick_real_pair(conn, station_id: str):
    """Выбирает старую/новую версии: смена станции (KBKF→KDEN) или первая/последняя.

    Возвращает (old_row, new_row, kind_label). kind_label = "switch" | "stable".
    """
    rows = _load_events(conn, station_id)
    if not rows:
        return None, None, None
    groups = _groups_by_hint(rows)
    if len(groups) >= 2:
        # смена станции: последний событие первой группы и первое из последней
        old_row = groups[0][1][-1]
        new_row = groups[-1][1][0]
        return old_row, new_row, "switch"
    return rows[0], rows[-1], "stable"


def _get_event(conn, event_id: str):
    row = conn.execute(
        "SELECT event_id, slug, end_at, description FROM events WHERE event_id=?",
        (event_id,),
    ).fetchone()
    return dict(row) if row else None


def _annotate(report, kind: str, station: str, old_row: dict, new_row: dict):
    """Добавляет строку «Наблюдение» в начало текстового отчёта (без дублей)."""
    header = (
        f"**Наблюдение (реальная база, станция {station})**\n\n"
        f"- пара: `{old_row['event_id']}` → `{new_row['event_id']}`\n"
        f"- старый текст: {old_row['slug']} ({old_row['end_at']})\n"
        f"- новый текст: {new_row['slug']} ({new_row['end_at']})\n"
        f"- тип сравнения: {kind}\n\n"
    )
    parts = report.text.split("\n", 1)
    if parts and parts[0].startswith("#"):
        report.text = parts[0] + "\n\n" + header + parts[1]
    else:
        report.text = header + report.text
    return report


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(
        description="Сравнение двух версий текста правил (локально).",
    )
    parser.add_argument("--db", default="data/predix.db", help="путь к базе SQLite (только чтение)")
    parser.add_argument("--station", default=DEFAULT_STATION,
                        help="станция для выбора пары (по умолчанию KDEN)")
    parser.add_argument("--old-event", help="event_id старой версии (по умолчанию — автоподбор)")
    parser.add_argument("--new-event", help="event_id новой версии (по умолчанию — автоподбор)")
    parser.add_argument("--synthetic", action="store_true",
                        help="только синтетические проверки (не данные): пробелы, противоречия, неизвестные поля")
    parser.add_argument("--benchmark", action="store_true",
                        help="измерение качества сравнения на контролируемых кейсах (не данные)")
    parser.add_argument("--html", help="путь файла HTML-экрана (по умолчанию не создаётся)")
    parser.add_argument("--review-out",
                        help="путь файла пакета ручного решения (.md; рядом пишется .csv)")
    parser.add_argument("--json", action="store_true", help="печать JSON-отчёта")
    parser.add_argument("--out", help="путь файла, куда писать текстовый отчёт")
    args = parser.parse_args(argv)

    if args.benchmark:
        b_report = run_benchmark()
        print(render_benchmark(b_report))
        if args.json:
            print(json.dumps(b_report.to_dict(), ensure_ascii=False, indent=2, default=str))
        return 0

    if args.synthetic:
        return _run_synthetic(args)

    root = Path(__file__).resolve().parents[4]
    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = root / db_path

    if not db_path.exists():
        print(f"База не найдена: {db_path}. Используйте --synthetic для проверки логики без данных.",
              file=sys.stderr)
        return 2

    conn = open_readonly(db_path)
    try:
        if args.old_event or args.new_event:
            old_row = _get_event(conn, args.old_event) if args.old_event else None
            new_row = _get_event(conn, args.new_event) if args.new_event else None
            kind = "override"
            if (args.old_event and old_row is None) or (args.new_event and new_row is None):
                print("Событие не найдено (проверьте event_id).", file=sys.stderr)
                return 2
            # если указан только один — берём автоподбор второй
            if old_row is None or new_row is None:
                auto_old, auto_new, auto_kind = pick_real_pair(conn, args.station)
                if old_row is None:
                    old_row = auto_old
                if new_row is None:
                    new_row = auto_new
                kind = auto_kind if not (args.old_event and args.new_event) else "override"
            if old_row is None or new_row is None:
                print("Не удалось подобрать пару событий.", file=sys.stderr)
                return 2
        else:
            old_row, new_row, kind = pick_real_pair(conn, args.station)
            if old_row is None:
                print(f"Нет событий для станции {args.station} в {db_path}.", file=sys.stderr)
                return 2

        report = compare_versions(
            old_row["description"], new_row["description"],
            old_label=f"{old_row['slug']}",
            new_label=f"{new_row['slug']}",
            old_source=f"data/predix.db: events[{old_row['event_id']}]",
            new_source=f"data/predix.db: events[{new_row['event_id']}]",
        )
        report = _annotate(report, kind, args.station, old_row, new_row)
        queue_report = build_queue(conn)
        review_package = build_review_package(conn)
    finally:
        conn.close()

    if args.out:
        Path(args.out).write_text(report.text + "\n\n" + render_queue_text(queue_report),
                                  encoding="utf-8")
        print(f"Отчёт записан: {args.out}")
    else:
        print(report.text)
        print()
        print(render_queue_text(queue_report))
    if args.review_out:
        review_path = Path(args.review_out)
        if not review_path.is_absolute():
            review_path = root / review_path
        md_path, csv_path = write_review_package(review_package, review_path)
        print(f"Пакет ручного решения записан: {md_path} и {csv_path}")
    if args.html:
        html_path = Path(args.html)
        if not html_path.is_absolute():
            html_path = root / html_path
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html = render_html(report, source_label="real" if not args.synthetic else "synthetic",
                           benchmark=run_benchmark(), queue=queue_report,
                           review_package=review_package)
        html_path.write_text(html, encoding="utf-8")
        print(f"Экран записан: {html_path}")
    if args.json:
        payload = report.to_dict()
        payload["queue"] = queue_report.to_dict()
        payload["review"] = review_package.to_dict()
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0


def _synthetic_texts():
    old_text = (
        "This market will resolve to the temperature range that contains the highest temperature recorded "
        "by NOAA at the Buckley Space Force Base Station in degrees Fahrenheit on 22 Oct '26.\n\n"
        "The resolution source for this market will be information from NOAA, specifically the highest reading "
        "under the \"Temp\" column for all times on this day, available here: "
        "https://www.weather.gov/wrh/timeseries?site=kbkf\n\n"
        "This market will resolve once the first data point for the following date has been published "
        "on the resolution source, or by 11:59 PM ET on the day following the observation date.\n\n"
        "The resolution source for this market measures temperatures to whole degrees Fahrenheit (eg, 21°F)."
    )
    # тот же текст с изменёнными пробелами/переносами — станция не должна меняться
    old_ws = " ".join(old_text.split())

    new_text = (
        "This market will resolve to the temperature range that contains the highest temperature reported at "
        "Denver International Airport (KDEN) on 23 Oct '26.\n\n"
        "The qualifying value is the highest temperature reported in the hourly temperature remark of any "
        "routine (METAR) observation for Denver International Airport (KDEN) on that date, in tenths of a degree "
        "Celsius as reported.\n\n"
        "Each market in this event states its range in whole degrees Fahrenheit. The qualifying value is converted "
        "using °F = °C × 9/5 + 32 and rounded to the nearest whole degree, with a value ending in exactly half "
        "rounded up to the next higher whole degree.\n\n"
        "An observation counts if its time stamp, converted to the station's local time (including any daylight-saving "
        "shift in effect), falls on the observation date.\n\n"
        "The resolution source for this market will be the routine observations for Denver International Airport "
        "(KDEN) published here:\n"
        "https://aviationweather.gov/api/data/metar?ids=KDEN&format=raw&date=2026-10-24T06:00:00Z&hours=27"
    )
    return old_text, old_ws, new_text


def _synthetic_checks():
    old_text, old_ws, new_text = _synthetic_texts()

    # 1. пробелы не создают ложную смену станции
    r_ws = compare_versions(old_text, old_ws, old_label="old", new_label="old (пробелы)")

    # 2. смена станции KBKF→KDEN
    r_switch = compare_versions(old_text, new_text, old_label="KBKF", new_label="KDEN")

    # 3. противоречащие друг другу фрагменты → ручное рассмотрение
    conflict = old_text + "\n\nThe market also references (KJFK) for correction purposes.\n"
    r_conflict = compare_versions(old_text, conflict, old_label="old", new_label="conflict")

    # 4. отсутствующее значение → неизвестно
    empty = "No station mentioned here. No resolution source either."
    r_unknown = compare_versions(old_text, empty, old_label="old", new_label="empty")

    return [
        ("пробелы → нет ложного изменения станции", r_ws),
        ("смена станции KBKF→KDEN", r_switch),
        ("противоречия → ручное рассмотрение", r_conflict),
        ("отсутствие значения → неизвестно (не маскируется)", r_unknown),
    ]


def _run_synthetic(args) -> int:
    checks = _synthetic_checks()
    print("# Синтетические проверки (не данные — конструктивные примеры)")
    print()
    print("> Эти примеры не относятся к реальным наблюдениям; они проверяют поведение движка.\n")
    for name, report in checks:
        semantic = report.semantic
        unknown = report.unknown
        review = report.review
        print(f"## {name}")
        print(f"  hash {report.old_sha256[:12]}… → {report.new_sha256[:12]}…")
        print(f"  семантических изменений: {len(semantic)} · неизвестных: {len(unknown)} · на рассмотрение: {len(review)}")
        for c in semantic:
            print(f"  - {c.label}: «{_fmt_value(c.old.value)}» → «{_fmt_value(c.new.value)}»")
        for item in report.review_items:
            print(f"  - REVIEW [{item.kind}] {item.label} ({item.side}): {item.reason}")
        print()
    return 0


def _fmt_value(v):
    return v if v else "неизвестно"


if __name__ == "__main__":
    sys.exit(main())
