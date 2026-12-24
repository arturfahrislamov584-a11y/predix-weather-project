"""Точка входа диагностики сбора данных теневого режима.

Запуск из корня репозитория:
    python -m predix.research.health
    python -m predix.research.health --db data/predix.db --start 2026-12-23T00:00:00Z --end 2026-12-24T00:00:00Z
    python -m predix.research.health --demo
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from .core import (
    build_report,
    load_shadow_settings,
    load_go_no_go_thresholds,
    open_readonly,
    report_text,
)


def _parse_arg_dt(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _default_period(conn: sqlite3.Connection) -> tuple[datetime, datetime]:
    row = conn.execute("SELECT MIN(started_at) AS mn, MAX(COALESCE(finished_at, started_at)) AS mx FROM job_runs").fetchone()
    mn = row["mn"] if row else None
    mx = row["mx"] if row else None
    start = _parse_arg_dt(mn) if mn else datetime.now(timezone.utc)
    end = _parse_arg_dt(mx) if mx else datetime.now(timezone.utc)
    if mn is None:
        # Фолбэк: последние 24 часа
        end = datetime.now(timezone.utc)
        from datetime import timedelta
        start = end - timedelta(hours=24)
    return start, end


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Локальная диагностика сбора данных теневого режима (00 «Общая платформа»).",
    )
    parser.add_argument("--db", default="data/predix.db", help="путь к базе SQLite (по умолчанию data/predix.db)")
    parser.add_argument("--config", default="configs/shadow.yaml", help="конфигурация теневого режима")
    parser.add_argument("--go-no-go", default="configs/go_no_go.yaml", help="пороги go/no-go")
    parser.add_argument("--start", help="начало периода (UTC, ISO)")
    parser.add_argument("--end", help="конец периода (UTC, ISO)")
    parser.add_argument("--demo", action="store_true", help="демо-данные вместо реальной базы (не пишутся в реальную БД)")
    parser.add_argument("--json", action="store_true", help="печать JSON-отчёта")
    parser.add_argument("--out", help="путь файла, куда писать текстовый отчёт (по умолчанию stdout)")
    args = parser.parse_args(argv)

    if args.demo:
        from .demo import build_demo_db, demo_config, demo_go_no_go, DEMO_START, DEMO_END
        db_path, conn = build_demo_db()
        start = _parse_arg_dt(args.start) if args.start else DEMO_START
        end = _parse_arg_dt(args.end) if args.end else DEMO_END
        report = build_report(
            conn, start=start, end=end,
            shadow=demo_config(), go_no_go=demo_go_no_go(),
            source_label="demo",
        )
        text = report_text(report)
        conn.close()
        db_path.unlink(missing_ok=True)
        source_label = "demo"
    else:
        root = Path(args.config).resolve().parent.parent
        cfg_path = Path(args.config)
        if not cfg_path.is_absolute():
            cfg_path = root / cfg_path
        shadow = load_shadow_settings(cfg_path)
        gng_path = Path(args.go_no_go)
        if not gng_path.is_absolute():
            gng_path = root / gng_path
        thresholds = load_go_no_go_thresholds(gng_path)
        db_path = Path(args.db)
        if not db_path.is_absolute():
            db_path = root / db_path
        conn = open_readonly(db_path)
        if args.start and args.end:
            start, end = _parse_arg_dt(args.start), _parse_arg_dt(args.end)
        else:
            default_start, default_end = _default_period(conn)
            start = _parse_arg_dt(args.start) if args.start else default_start
            end = _parse_arg_dt(args.end) if args.end else default_end
        report = build_report(
            conn, start=start, end=end,
            shadow=shadow, go_no_go=thresholds,
            source_label=str(db_path),
        )
        text = report_text(report)
        conn.close()
        source_label = str(db_path)

    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Отчёт записан: {args.out}")
    else:
        print(text)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
