"""CLI: проверка независимости прогнозов моделей по станциям (Weather).

Запуск без аргументов: читает data/predix.db в режиме только для чтения.
Если база недоступна — печатает диагностику и завершается с кодом 2.
Пометка --demo допустима только для явно синтетических данных.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from predix.research.weather.independence import (
    analyze_all,
    load_stations,
)

DEFAULT_MODELS = ["ecmwf_ifs", "gfs_global"]
DEFAULT_DB = Path("data/predix.db")
DEFAULT_OUT = Path("reports/research/weather/README.md")


def _fmt(x, places=3):
    if x is None:
        return "—"
    return f"{x:.{places}f}".replace(".", ",")


def _read_db(db_path: Path) -> sqlite3.Connection:
    db_path = db_path.resolve()
    if not db_path.exists():
        raise FileNotFoundError(f"база не найдена: {db_path}")
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def default_period(conn) -> tuple[date, date]:
    row = conn.execute("SELECT min(valid_time), max(valid_time) FROM forecast_values").fetchone()
    if not row or not row[0] or not row[1]:
        raise ValueError("нет forecast_values")
    start = date.fromisoformat(row[0][:10])
    end = min(date.fromisoformat(row[1][:10]), date.today())
    return start, end


def build_report(result: dict, db_label: str, command: str, demo: bool) -> str:
    models = result["models"]
    lines = [
        "# Независимость прогнозов моделей по станциям",
        "",
        f"Сформирован: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC.",
        f"Источник: {db_label}.",
        f"Команда воспроизведения: `{command}`",
        "",
        f"Модели: {', '.join(models)}.",
    ]
    available = result.get("available_models")
    if available is not None:
        lines.append(f"Модели в источнике (forecast_values): {', '.join(available) if available else '—'}.")
        missing_models = [m for m in models if m not in available]
        if missing_models:
            lines.append(
                f"**Внимание: для моделей {', '.join(missing_models)} в БД нет рядов** — "
                "их пары пусты (0 дней) и в сравнение не входят."
            )
        if len(available) < 3:
            lines.append(
                "Источник (forecast_values) содержит менее трёх моделей — рядов третьей "
                "модели нет; сравнение ограничено перечисленными моделями. При наличии "
                "рядов третьей модели `--models a b c` запустится без изменения кода."
            )
    lines += [
        f"Период: {result['start']} — {result['end']} (расчётные локальные сутки).",
        f"Выпуск: archive_run, run_hour={result['run_hour']} (одинаковый для всех моделей).",
        "Точка: lat/lon станции. Величина: temperature_2m. Единица: по outcome-контракту станции (°F/°C), сырьё — °F.",
    ]
    if len(models) > 2:
        lines.append(
            "Моделей больше двух: каждая станция показывает все пары моделей; "
            "пара считается на днях, где полны обе её модели (независимо от остальных)."
        )
    lines += [""]
    if demo:
        lines += ["**ВНИМАНИЕ: данные ДЕМОНСТРАЦИОННЫЕ (синтетические), не наблюдения.**", ""]
    lines += [
        "## Как читать",
        "",
        "«Полностью совпавшие ряды» — точное совпадение часов и значений. Совпадение одного максимума НЕ доказывает дублирование: оно показывается отдельно.",
        "«Записанные до отсечения» — серия доступна к моменту отсечения (полудень D−1 местное): своевременная запись. «Архивные» — история без отметки доступности: реконструкция, не доказательство своевременности.",
        "",
    ]
    lines += ["## Действующие веса", "",
              "В текущей модели ансамбля веса веса 50/50 (простое среднее `(T + T2) / 2`, src/predix/models/mvp.py). "
              "Этот расчёт их НЕ перенастраивает на итоговом периоде — веса сохранены как есть.",
              ""]
    lines += ["## Сводка по станциям", "",
              "| Станция · пара | Дней | Совпадение рядов | % | Макс. равны | Разница макс. (средн.) | Корр. ошибок (общ.) | Корр. (зап.) | Корр. (арх.) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in result["stations"]:
        if s.get("error"):
            lines.append(f"| {s['station_id']} | — | {s['error']} | | | | | | |")
            continue
        for ps in s["pair_summaries"]:
            ident = ps["identical_days"]
            den = ps.get("matched_days", s["matched_days"])
            share = ps["identical_share"]
            lines.append(
                f"| {s['station_id']} · {ps['m0']}↔{ps['m1']} | {s['days_total']} | {ident}/{den} | "
                f"{_fmt(share * 100, 1) + '%' if share is not None else '—'} | {ps['max_only_equal_days']} | "
                f"{_fmt(ps['max_diff_mean'], 2)} {s['unit']} | "
                f"{_fmt(ps['error_corr_overall'], 2)} | "
                f"{_fmt(ps['error_corr_recorded'], 2)} | "
                f"{_fmt(ps['error_corr_archived'], 2)} |"
            )
        lines.append(
            f"| {s['station_id']} · *coverage* | — | " +
            ", ".join(f"{m}: {s['coverage'][m]['complete']}/{s['days_total']}" for m in models) +
            f" | — | — | — | — | — | — |"
        )
    lines += [
        "",
        "*Макс. равны* — дни, где дневные максимумы совпали на точности 1e-9 (совпадение максимума НЕ доказывает дублирование рядов).",
        "*Корр. (зап.)* — корреляция ошибок на днях, записанных к полудню D−1 местное (все дни в текущей БД — архивные реконструкции, доступность не проверяется).",
        "",
    ]
    lines += ["", "## Сводка по парам моделей (по всем станциям)", "",
              "| Пара | Совпало рядов | Дней попало | Доля | Среднее |",
              "|---|---:|---:|---:|---:|"]
    for key, t in result["pair_totals"].items():
        lines.append(
            f"| {t['m0']} ↔ {t['m1']} | {t['identical_days']} | {t['matched_days_total']} | "
            f"{_fmt((t['identical_share'] or 0) * 100, 1)}% | {_fmt(t['mean_error_corr'], 2)} |"
        )
    lines += [
        "",
        "Средняя корреляция ошибок по станциям (не pooled): шумно для итоговой оценки.",
        "",
        "## Пропуски и причины",
        "",
    ]
    for s in result["stations"]:
        if s.get("error"):
            lines.append(f"- **{s['station_id']}**: {s['error']}")
            continue
        for m in models:
            cov = s["coverage"].get(m, {})
            if cov.get("missing"):
                lines.append(f"- **{s['station_id']} / {m}**: неполных/отсутствующих дней — {cov['missing']} из {s['days_total']}")
        if s["actual_missing_days"]:
            lines.append(f"- **{s['station_id']}**: нет факта для {s['actual_missing_days']} дней — корреляция/ошибки недоступны")
        for ps in s["pair_summaries"]:
            if ps["error_corr_recorded"] is None and ps["error_corr_overall"] is not None:
                lines.append(f"- **{s['station_id']} / {ps['m0']}↔{ps['m1']}**: корреляция записанных — недоступна (архивных/записанных мало)")
    lines += [
        "",
        "## Ограничения",
        "",
        "- Сравнение ведётся по archive-выпуску (12 UTC, историческая реконструкция). Время реальной публикации неизвестно: метка recorded_by_cutoff показывает, была ли серия физически доступна к полудню D−1 местное.",
        "- Совпадение одного максимума не доказывает дублирование источника: в отчёте оно показывается отдельно. Полное совпадение рядов (часов и значений) — единственное доказательство точной копии.",
        "- Корреляция ошибок — на общих датах и станции. Архивные и своевременно записанные прогнозы развёрнуты отдельно; в архивных записях доступность не проверяется.",
        "- Один выпуск (одинаковый run_hour): сравнение ведётся не по всем выпускам выпуска, а на едином архивном прокси.",
        "",
    ]
    return "\n".join(lines)


def append_ensemble_section(report_md: str, ensemble: dict | None) -> str:
    """Добавляет раздел «Вклад новых моделей в ансамбль» перед «## Ограничения»."""
    if not ensemble:
        return report_md
    from predix.research.weather.ensemble_eval import build_report_section

    section = build_report_section(ensemble)
    marker = "## Вклад новых моделей в ансамбль"
    if marker in report_md:
        report_md = report_md.split(marker)[0].rstrip() + "\n"
    idx = report_md.find("## Ограничения")
    if idx == -1:
        return report_md.rstrip() + "\n\n" + section + "\n"
    return report_md[:idx].rstrip() + "\n\n" + section + "\n\n" + report_md[idx:]


def write_json(result: dict, path: Path, ensemble: dict | None = None) -> None:
    payload = {
        "models": result["models"],
        "available_models": result.get("available_models"),
        "start": result["start"],
        "end": result["end"],
        "run_hour": result["run_hour"],
        "pair_totals": result["pair_totals"],
        "stations": [
            {k: v for k, v in s.items() if k != "days"} | {
                "pair_summaries": s["pair_summaries"],
            } for s in result["stations"]
        ],
    }
    if ensemble is not None:
        payload["ensemble_eval"] = ensemble
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Независимость прогнозов по станциям (Weather)")
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS,
                        help="список моделей (default: ecmwf_ifs gfs_global)")
    parser.add_argument("--start", default=None, help="начальная дата YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="конечная дата YYYY-MM-DD")
    parser.add_argument("--stations", nargs="+", default=None,
                        help="ограничить станции по кодам (default: все)")
    parser.add_argument("--run-hour", type=int, default=12,
                        help="run_hour для archive_run (default: 12)")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="путь к БД")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="путь к отчёту (markdown)")
    parser.add_argument("--out-json", default=None, help="путь к JSON-сводке (default: рядом с отчётом)")
    parser.add_argument("--skip-ensemble", action="store_true",
                        help="не считать раздел вклада новых моделей в ансамбль")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    try:
        conn = _read_db(db_path)
    except (FileNotFoundError, sqlite3.Error) as e:
        print(f"Диагностика: нельзя открыть базу по пути {db_path}: {e}", file=sys.stderr)
        print("Запустите из корня репозитория или укажите --db <path>.", file=sys.stderr)
        return 2

    stations = args.stations
    station_rows = load_stations(conn, stations[0] if len(stations or []) == 1 else None) if stations else load_stations(conn)
    # Станции из аргументов могут быть не одной: перебираем всех.
    if stations:
        wanted = set(stations)
        station_rows = [s for s, _ in load_stations(conn) if s in wanted]
    if not station_rows:
        print("Диагностика: ни одна из указанных станций не найдена в stations.", file=sys.stderr)
        return 2

    try:
        default_start, default_end = default_period(conn)
    except ValueError as e:
        print(f"Диагностика: {e}", file=sys.stderr)
        return 2

    start = date.fromisoformat(args.start) if args.start else default_start
    end = date.fromisoformat(args.end) if args.end else default_end
    if start >= end:
        print("Диагностика: start должен быть меньше end", file=sys.stderr)
        return 2

    result = analyze_all(conn, stations=stations, models=args.models,
                         start=start, end=end, run_hour=args.run_hour)
    ensemble_result = None
    if not args.skip_ensemble:
        from predix.research.weather.ensemble_eval import analyze_all as analyze_ensembles

        ensemble_result = analyze_ensembles(
            conn, stations=stations, start=start, end=end, run_hour=args.run_hour,
        )
    cmd = (f"python -m predix.research.weather"
           + (f" --models {' '.join(args.models)}" if args.models != DEFAULT_MODELS else "")
           + (f" --stations {' '.join(stations)}" if stations else "")
           + (f" --start {args.start}" if args.start else "")
           + (f" --end {args.end}" if args.end else ""))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report_md = build_report(result, str(db_path), cmd, demo=False)
    report_md = append_ensemble_section(report_md, ensemble_result)
    out_path.write_text(report_md, encoding="utf-8")

    json_path = Path(args.out_json) if args.out_json else out_path.with_suffix(".json")
    write_json(result, json_path, ensemble=ensemble_result)

    print(f"Отчёт записан: {out_path}")
    print(f"Сводка JSON: {json_path}")
    if ensemble_result is not None:
        print(f"Ансамбли: общих событий {ensemble_result['common_events']}")
    total = len(result["stations"])
    ok = sum(1 for s in result["stations"] if not s.get("error"))
    print(f"Станций: {ok}/{total} (без ошибок). Моделей: {', '.join(args.models)}. Период: {start}..{end}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
