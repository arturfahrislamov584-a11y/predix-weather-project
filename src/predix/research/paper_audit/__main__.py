"""Точка входа аудита бумажного журнала (08 «Paper»).

Запуск из корня репозитория:
    python -m predix.research.paper_audit                    # аудит data/predix.db (read-only)
    python -m predix.research.paper_audit --demo             # демо-цепочка (синтетика)
    python -m predix.research.paper_audit --db path/to.db    # аудит указанной базы
    python -m predix.research.paper_audit --json             # JSON-отчёт в stdout
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import audit_journal, load_risk_config, open_readonly, render_markdown, render_summary

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DB = REPO_ROOT / "data" / "predix.db"
DEFAULT_RISK_CONFIG = REPO_ROOT / "configs" / "go_no_go.yaml"
DEFAULT_OUT = REPO_ROOT / "reports" / "research" / "paper_audit" / "report.md"


def _default_out(value: str | None) -> Path:
    if value:
        return Path(value)
    return DEFAULT_OUT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Независимый аудит бумажного журнала (08 «Paper»). БД открывается только для чтения.",
    )
    parser.add_argument("--db", default=None,
                        help="путь к базе данных SQLite (по умолчанию data/predix.db)")
    parser.add_argument("--risk-config", default=None,
                        help="путь к configs/go_no_go.yaml (по умолчанию configs/go_no_go.yaml)")
    parser.add_argument("--report", default=None,
                        help="путь markdown-отчёта (по умолчанию reports/research/paper_audit/report.md)")
    parser.add_argument("--demo", action="store_true",
                        help="собрать синтетическую демонстрационную цепочку вместо реальной БД")
    parser.add_argument("--json", action="store_true", help="печатать JSON-отчёт")
    parser.add_argument("--stdout", action="store_true",
                        help="печатать отчёт в stdout вместо записи файла")
    args = parser.parse_args(argv)

    is_demo = args.demo
    out_path = _default_out(args.report)
    risk_path = Path(args.risk_config) if args.risk_config else DEFAULT_RISK_CONFIG

    if is_demo:
        from .demo import build_demo_db, close_demo_db
        try:
            db_path, registry = build_demo_db()
        except Exception as exc:  # noqa: BLE001
            print(f"Демо не удалось собрать: {exc}", file=sys.stderr)
            return 1
        try:
            risk = load_risk_config(risk_path)
            report = audit_journal(registry.conn, risk=risk, risk_config_path=risk_path,
                                  is_demo=True, source_db="demo")
            text = render_markdown(report)
            source_label = "demo"
        finally:
            close_demo_db(registry, db_path)
    else:
        db_path = Path(args.db) if args.db else DEFAULT_DB
        if not db_path.exists():
            print(f"База не найдена: {db_path}", file=sys.stderr)
            print("Запустите с --demo для демонстрационного результата.", file=sys.stderr)
            return 2
        try:
            conn = open_readonly(db_path)
        except Exception as exc:  # noqa: BLE001
            print(f"Не удалось открыть базу: {exc}", file=sys.stderr)
            return 2
        try:
            risk = load_risk_config(risk_path)
            report = audit_journal(conn, risk=risk, risk_config_path=risk_path,
                                  is_demo=False, source_db=str(db_path))
            text = render_markdown(report)
            source_label = str(db_path)
        finally:
            conn.close()

    if args.stdout:
        print(text)
        print()
        print(render_summary(report))
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        print(f"Отчёт записан: {out_path}")
        print()
        print(render_summary(report))

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
