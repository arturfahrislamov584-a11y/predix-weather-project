"""Точка входа локальной панели одного события и журнала отказов.

Запуск из корня репозитория:
    python -m predix.research.dashboard
    python -m predix.research.dashboard --demo
    python -m predix.research.dashboard --no-demo --out reports/research/dashboard/index.html
    python -m predix.research.dashboard --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import DEFAULT_ARCHIVE_LIMIT, REPO_ROOT, build_payload
from .page import render_html, write_page


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Локальная панель одного события и журнала отказов (направление 09).",
    )
    parser.add_argument("--root", default=None, help="корень репозитория (по умолчанию: родитель src/predix)")
    parser.add_argument("--out", default=None, help="путь HTML (по умолчанию: reports/research/dashboard/index.html)")
    parser.add_argument("--demo", action="store_true", help="только демонстрационные данные (не смешиваются с реальными)")
    parser.add_argument("--no-demo", action="store_true", help="не включать демонстрационные записи")
    parser.add_argument("--no-archive", action="store_true", help="не включать архивные оценки (timing.json)")
    parser.add_argument(
        "--archive-limit",
        type=int,
        default=DEFAULT_ARCHIVE_LIMIT,
        help=f"ограничить число архивных строк (по умолчанию {DEFAULT_ARCHIVE_LIMIT}; 0 — без архива)",
    )
    parser.add_argument("--all-archive", action="store_true", help="включить все архивные строки (без ограничения)")
    parser.add_argument(
        "--notify-mode",
        choices=("preview", "send"),
        default="preview",
        help="режим уведомлений: preview (по умолчанию, печать) или send (требует --notify-consent; транспорт не настроен)",
    )
    parser.add_argument("--notify-consent", action="store_true", help="явное согласие человека на отправку уведомлений")
    parser.add_argument("--json", action="store_true", help="печать JSON-отчёта в stdout")
    args = parser.parse_args(argv)

    if args.notify_mode == "send" and not args.notify_consent:
        print("Отправка уведомлений не выполнена: требуется явное согласие человека (--notify-mode send --notify-consent).", file=sys.stderr)
        print("Режим по умолчанию — только предпросмотр.", file=sys.stderr)
        return 3
    if args.notify_mode == "send" and args.notify_consent:
        print("Отправка уведомлений не выполнена: транспорт не настроен в этом этапе (адаптер notify.py только печатает).", file=sys.stderr)
        return 4

    root = Path(args.root).resolve() if args.root else REPO_ROOT
    archive_limit = None if args.all_archive else args.archive_limit

    demo_only = args.demo
    include_demo = (not args.demo) and (not args.no_demo)

    if demo_only:
        # Демонстрационный результат без реальных данных
        from .demo import demo_failure
        events_payload_source = "demo"
        payload = build_payload(
            root,
            demo=False,
            include_archive=False,
        )
        demo_ev = demo_failure()
        payload["events"] = [demo_ev.to_dict()]
        payload["meta"] = {
            "title": payload["meta"]["title"],
            "snapshot_at": demo_ev.decision_at,
            "snapshot_source": "демо (встроенная выборка)",
            "demo_present": True,
            "real_count": 0,
            "archive_count": 0,
            "demo_count": 1,
            "total_events": 1,
            "source_files": ["демо (встроенная выборка)"],
        }
        events_payload_source = "demo"
    else:
        payload = build_payload(
            root,
            demo=include_demo,
            include_archive=not args.no_archive,
            archive_limit=archive_limit,
        )
        events_payload_source = "real"

    payload["meta"]["notify_mode"] = args.notify_mode
    payload["meta"]["notify_send_available"] = False

    # Диагностика пустого результата
    if not payload["events"]:
        srcs_missing = []
        for f in ("data/decisions", "reports/eval/timing.json"):
            if not (root / f).exists():
                srcs_missing.append(f)
        print("Нет данных для панели.", file=sys.stderr)
        if srcs_missing:
            print("Отсутствующие источники:", ", ".join(srcs_missing), file=sys.stderr)
        print("Запустите сборщик или укажите --demo, чтобы получить демонстрационную страницу.", file=sys.stderr)
        return 2

    # Диагностика: нет реальных источников — страница собрана только из демо
    meta0 = payload["meta"]
    if meta0.get("real_count", 0) == 0 and meta0.get("archive_count", 0) == 0:
        print("Нет реальных источников (data/decisions, reports/eval/timing.json):", file=sys.stderr)
        print("страница собрана только из демонстрационных записей.", file=sys.stderr)

    out = Path(args.out).resolve() if args.out else (root / "reports" / "research" / "dashboard" / "index.html")
    write_page(payload, out)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    meta = payload["meta"]
    print("Панель собрана:", out)
    print(f"  источник: {events_payload_source}")
    print(f"  срез: {meta.get('snapshot_at') or '—'}")
    print(f"  событий: {meta['total_events']} (бумажных: {meta['real_count']}, архивных: {meta['archive_count']}, демо: {meta['demo_count']})")
    if meta.get("archive_truncated"):
        print(f"  архив: показаны последние {meta['archive_count']} из {meta['archive_total']} (--archive-limit {meta.get('archive_limit')}; --all-archive — все)")
    print("  уведомления: предпросмотр (отправка не выполняется)")
    if meta.get("demo_present"):
        print("  ⚠ На странице есть демо-отказ — синтетическая запись, не факт.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
