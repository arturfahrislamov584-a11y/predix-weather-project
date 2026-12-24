"""Точка входа демонстрации схемы релиза и сеансов 05 «Box Office».

Запуск без аргументов — демонстрационный результат на синтетических примерах
из примеров пакета (examples/release.csv и examples/sessions.csv).

    python -m predix.research.cinema
    python -m predix.research.cinema --release my.csv --sessions mine.csv
    python -m predix.research.cinema --min-price 12.50 --max-price 18.00

Вывод содержит только демонстрационные/синтетические данные: реальный итог
релиза не восстанавливается по этим данным.
"""
from __future__ import annotations

import argparse
import sys
from decimal import Decimal
from pathlib import Path

from .demo import demo_release, demo_sessions, SYNTHETIC_NOTE
from .loader import CinemaLoadError, load_release, load_sessions
from .model import (
    gross_range,
    compare_to_official,
    local_service_time,
)
from .official import (
    first_weekend_window,
    load_daily_gross,
    load_weekends,
    reproduce_weekends,
    reproduce_window_gross,
    weekend_window,
    OfficialLoadError,
)
from .replay import SessionLog, release_summary
from datetime import timezone, date

PACKAGE_DIR = Path(__file__).resolve().parent


def _default_examples() -> tuple[Path, Path]:
    return PACKAGE_DIR / "examples" / "release.csv", PACKAGE_DIR / "examples" / "sessions.csv"


def build_demo() -> tuple:
    """Загружает примеры или собирает синтетику из кода как fallback."""
    release_path, sessions_path = _default_examples()
    if release_path.exists() and sessions_path.exists():
        return load_release(release_path), load_sessions(sessions_path), "examples/"
    return demo_release(), demo_sessions(), "built-in (fallback)"


def print_demo(
    release,
    sessions,
    source_label: str,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
) -> int:
    log = SessionLog()
    applied_first = log.apply_all(sessions)
    applied_again = log.apply_all(sessions)  # повтор сеанса: должен дать 0 новых

    summary = release_summary(release, log.sessions(), duplicates_ignored=log.duplicate_attempts)

    print("# Демонстрация схемы релиза и сеансов — 05 «Box Office»")
    print()
    print("Источник данных:", source_label, "(все данные синтетические, ничего не измерено)")
    print()
    print("## Релиз")
    print()
    print(f"- release_id: {release.release_id}")
    print(f"- title: {release.title}")
    print(f"- territory: {release.territory} · currency: {release.currency}")
    print(f"- wide_date: {release.wide_date.isoformat()} · timezone: {release.timezone}")
    print(f"- evidence: {release.evidence} · official_source_url: {release.official_source_url or '(not supplied)'}")
    print(f"- official first weekend: {release.official_first_weekend_gross if release.official_first_weekend_gross is not None else '(not supplied)'}")
    print(f"- official total: {release.official_total_gross if release.official_total_gross is not None else '(not supplied)'}")
    print(f"- expected sessions: {release.expected_sessions}")
    print()
    print("## Загрузка и проверка")
    print()
    print(f"- сеансов загружено: {len(sessions)} (из них новых при повторном применении: {applied_again})")
    print("- замечания загрузчика: нет лишних колонок; порядок строк не важен для итогов")
    print()
    print("## Повтор сеанса")
    print()
    print(f"- первого применения: {applied_first} сеансов")
    print(f"- повторного применения новых: {applied_again} (дубли: {log.duplicate_attempts})")
    print(f"- итоговые места: {log.totals()}")
    print()
    print("## Перенос времени (UTC → зона кинотеатра)")
    print()
    for s in log.sessions():
        utc = s.starts_local.astimezone(timezone.utc)
        local = local_service_time(s.starts_local, release.timezone)
        print(f"- {s.session_id}: UTC {utc.strftime('%Y-%m-%dT%H:%M')} → {local.strftime('%Y-%m-%d %H:%M')} ({release.timezone}), service day {s.service_date(release.timezone).isoformat()}")
    print()
    print("## Пропуск наблюдения")
    print()
    print(f"- ожидается сеансов: {summary.expected_sessions}")
    print(f"- наблюдается: {summary.observed_sessions}")
    print(f"- пропуск: {summary.missing_sessions if summary.missing_sessions is not None else 'не определено (ожидание не задано)'}")
    print("- пропуск не равен нулевым продажам: пропущенные сеансы не входят в итоги и не засчитываются как продано 0")
    print()
    if summary.notes:
        for note in summary.notes:
            print(f"- заметка: {note}")
        print()
    print("## Разделение мест")
    print()
    print(f"- проданные: {summary.sold}")
    print(f"- свободные: {summary.free}")
    print(f"- заблокированные: {summary.blocked}")
    print(f"- неизвестные: {summary.unknown}")
    print(f"- сеансов с нулевыми продажами: {summary.sessions_with_zero_sales}")
    print(f"- сеансов, заполненных/розпроданных полностью: {summary.sessions_fully_booked_or_sold_out}")
    print()
    print("## Граница диапазона сборов")
    print()
    if min_price is None or max_price is None:
        print("- цены не заданы — диапазон сборов не вычислен (запусти с --min-price/--max-price)")
        print("- демонстрация границ: значение ровно на нижней/верхней границе входит в интервал [low, high]")
    else:
        gross = gross_range(log.sessions(), min_price, max_price, release.currency, "first weekend")
        print(f"- диапазон сборов: [{gross.low} .. {gross.high}] {gross.currency} (продано {gross.sold} мест, {gross.sessions} сеансов)")
        print(f"- граница включена снизу: {gross.low} → {gross.contains(gross.low)}")
        print(f"- граница включена сверху: {gross.high} → {gross.contains(gross.high)}")
        comparison = compare_to_official(gross, release.official_first_weekend_gross, release.currency, "first weekend")
        print(f"- сравнение с официальным агрегатом: {comparison['status']}")
        print(f"  {comparison['detail']}")
    print()
    print("## Что было доступно до итога (реальный релиз)")
    print()
    print("- До итога доступны только превью-оценки (после премьеры) и агрегаты сборов (после уикенда).")
    print("- Исторических снимков мест кинотеатров до премьеры нет: они не публикуются и не открыты.")
    print("- Официальный итог за первый уикенд НЕ воспроизводится по местам — он используется как эталон.")
    print()
    print("## Воспроизведение официального итога (агрегаты)")
    print()
    official_csv = PACKAGE_DIR / "examples" / "official_daily.csv"
    weekends_csv = PACKAGE_DIR / "examples" / "official_weekends.csv"
    try:
        daily = load_daily_gross(official_csv)
        weekends = load_weekends(weekends_csv)
        official_wide = date(2024, 6, 14)  # Inside Out 2, широкий выход в США (пятница)
        print(f"- Inside Out 2 (2024): суточных строк {len(daily)} ({daily[0].date}..{daily[-1].date}), официальных уикендов {len(weekends)}")
        reproduced = reproduce_weekends(daily, weekends)
        matched = sum(1 for _, res in reproduced if res.matches)
        print(f"- совпало с официальным: {matched} из {len(reproduced)} уикендов")
        for weekend, res in reproduced:
            print(f"  - уикенд {weekend.week:2d} ({res.start}..{res.end}): {res.total} — официально {res.expected} — точное совпадение: {res.matches}")
        run = reproduce_window_gross(daily, daily[0].date, daily[-1].date, Decimal("652980194"))
        print(f"- сумма всех дневных цифр: {run.total} — официальный domestic итог: {run.expected} — точное совпадение: {run.matches}")
        dpw_daily = load_daily_gross(PACKAGE_DIR / "examples" / "deadpool_wolverine_daily.csv")
        dpw_weekends = load_weekends(PACKAGE_DIR / "examples" / "deadpool_wolverine_weekends.csv")
        dpw_reproduced = reproduce_weekends(dpw_daily, dpw_weekends)
        dpw_matched = sum(1 for _, res in dpw_reproduced if res.matches)
        print(f"- Deadpool & Wolverine (2024): суточных строк {len(dpw_daily)} ({dpw_daily[0].date}..{dpw_daily[-1].date}), официальных уикендов {len(dpw_weekends)}, совпало: {dpw_matched} из {len(dpw_weekends)}")
        dpw_run = reproduce_window_gross(dpw_daily, dpw_daily[0].date, dpw_daily[-1].date, Decimal("636745858"))
        print(f"- сумма всех дневных цифр Deadpool & Wolverine: {dpw_run.total} — официальный domestic итог: {dpw_run.expected} — точное совпадение: {dpw_run.matches}")
        dune_daily = load_daily_gross(PACKAGE_DIR / "examples" / "dune_part_two_daily.csv")
        dune_weekends = load_weekends(PACKAGE_DIR / "examples" / "dune_part_two_weekends.csv")
        dune_reproduced = reproduce_weekends(dune_daily, dune_weekends)
        dune_matched = sum(1 for _, res in dune_reproduced if res.matches)
        print(f"- Dune: Part Two (2024): суточных строк {len(dune_daily)} ({dune_daily[0].date}..{dune_daily[-1].date}), официальных уикендов {len(dune_weekends)}, совпало: {dune_matched} из {len(dune_weekends)}")
        dune_run = reproduce_window_gross(dune_daily, dune_daily[0].date, dune_daily[-1].date, Decimal("282144358"))
        print(f"- сумма всех дневных цифр Dune: Part Two: {dune_run.total} — совпадение с суммой таблицы: {dune_run.matches}. Заголовочный domestic на странице: 282709065 (разница 564707 — вероятно, спецпоказ 2024-02-25 / превью вне дневной таблицы).")
        w1_start, w1_end = first_weekend_window(official_wide)
        w2_start, w2_end = weekend_window(official_wide, 2)
        print(f"- окна от даты широкого выхода: 1-й уикенд {w1_start}..{w1_end}; 2-й уикенд {w2_start}..{w2_end}")
        print("- это проверка цепочки источников (суточные цифры → опубликованный итог), НЕ восстановление продаж по местам.")
        print("- источник: https://www.the-numbers.com/movie/Inside-Out-2-(2024), https://www.the-numbers.com/movie/Deadpool-and-Wolverine-(2024), https://www.the-numbers.com/movie/Dune-Part-Two-(2024) (проверено 2026-12-24)")
        print("- демо-релиз выше — синтетика; агрегаты — реальные опубликованные Inside Out 2, Deadpool & Wolverine и Dune: Part Two.")
    except OfficialLoadError as exc:
        print(f"- не удалось загрузить агрегаты: {exc}")
    print()
    print(f"Дисклеймер: {SYNTHETIC_NOTE}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Демонстрация схемы релиза и сеансов — 05 Box Office (синтетические данные)."
    )
    parser.add_argument("--release", type=Path, default=None, help="CSV релиза (по умолчанию examples/release.csv)")
    parser.add_argument("--sessions", type=Path, default=None, help="CSV сеансов (по умолчанию examples/sessions.csv)")
    parser.add_argument("--min-price", type=Decimal, default=None, help="минимальная цена билета за место (демо)")
    parser.add_argument("--max-price", type=Decimal, default=None, help="максимальная цена билета за место (демо)")
    args = parser.parse_args(argv)

    release_path: Path
    sessions_path: Path
    source_label: str
    explicit = args.release is not None or args.sessions is not None
    if explicit:
        release_path = args.release if args.release is not None else None
        sessions_path = args.sessions if args.sessions is not None else None
        missing = [p for p in (release_path, sessions_path) if p is None or not p.exists()]
        if missing:
            print("Ошибка: указанный файл не найден или не задан:", file=sys.stderr)
            for p in missing:
                if p is not None:
                    print(f"  {p}", file=sys.stderr)
            print("Задайте оба --release и --sessions явно.", file=sys.stderr)
            return 2
        source_label = str(release_path)
    else:
        release_path, sessions_path = _default_examples()
        source_label = "examples/"

    try:
        if release_path.exists() and sessions_path.exists():
            release = load_release(release_path)
            sessions = load_sessions(sessions_path)
        else:
            release, sessions = demo_release(), demo_sessions()
            source_label = "built-in fallback (examples not found)"
    except CinemaLoadError as exc:
        print("Ошибка загрузки:", file=sys.stderr)
        print(str(exc), file=sys.stderr)
        return 2

    if args.min_price is None or args.max_price is None:
        return print_demo(release, sessions, source_label, args.min_price, args.max_price)
    if args.min_price < 0 or args.max_price < args.min_price:
        print("Ошибка: требуются 0 <= min-price <= max-price", file=sys.stderr)
        return 2
    return print_demo(release, sessions, source_label, args.min_price, args.max_price)


if __name__ == "__main__":
    raise SystemExit(main())
