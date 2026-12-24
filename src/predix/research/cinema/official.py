"""Воспроизведение официальных агрегатов релиза по опубликованным дневным цифрам.

Официальный итог — это агрегат из публикуемой статистики, а не данные по местам.
Полезная механическая проверка: сумма опубликованных дневных сборов за уикенд
должна точно совпасть с опубликованным уикенд-итогом агрегада. Это проверяет
воспроизводимость агрегата (якорь цепочки источников), НЕ восстанавливает места
и НЕ воспроизводит итог из первых принципов — он берётся из открытых сводок.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

DAILY_COLUMNS = ("date", "gross_usd", "theaters", "source")
WEEKEND_COLUMNS = ("week", "start_date", "end_date", "gross_usd", "theaters", "source")
WEEKEND_DAYS = 3


class OfficialLoadError(Exception):
    """Ошибки загрузки дневных официальных агрегатов — построчно."""


@dataclass(frozen=True)
class DailyGross:
    """Опубликованные суточные сборы релиза."""

    date: date
    gross: Decimal
    theaters: int | None = None
    source: str = "the-numbers"


@dataclass(frozen=True)
class WeekendGross:
    """Опубликованный итог уикенда (окно start_date..end_date включительно)."""

    week: int
    start: date
    end: date
    gross: Decimal
    theaters: int | None = None
    source: str = "the-numbers"


@dataclass(frozen=True)
class ReproductionResult:
    """Результат воспроизведения уикенда по суточным агрегатам."""

    start: date
    end: date
    days_covered: int
    days_missing: tuple[date, ...]
    total: Decimal
    expected: Decimal | None
    variance: Decimal | None
    matches: bool | None  # None — ожидаемое значение не задано
    theaters: int | None = None


def first_weekend_window(wide_date: date) -> tuple[date, date]:
    """3-дневное окно первого уикенда США: широкий выход и два следующих дня."""
    return wide_date, wide_date + timedelta(days=2)


def weekend_window(wide_date: date, week_number: int) -> tuple[date, date]:
    """3-дневное окно уикенда номер ``week_number`` (1-based) от даты широкого выхода.

    Уикенд 1 — широкий выход и два следующих дня; каждый следующий уикенд
    сдвигается на 7 дней. Пятница -> пятница..воскресенье.
    """
    if week_number < 1:
        raise ValueError(f"week_number must be >= 1, got {week_number}")
    start = wide_date + timedelta(days=7 * (week_number - 1))
    return start, start + timedelta(days=WEEKEND_DAYS - 1)


def reproduce_window_gross(
    rows,
    window_start: date,
    window_end: date,
    expected_gross: Decimal | float | int | None,
) -> ReproductionResult:
    """Суммирует суточные официальные сборы за окно и сверяет с ожиданием.

    Окно включительное с обеих сторон. Совпадение считается точной суммой по
    опубликованным дневным цифрам; любое расхождение — не совпадение.
    """
    by_date = {r.date: r for r in rows}
    days = []
    cur = window_start
    while cur <= window_end:
        days.append(cur)
        cur = cur + timedelta(days=1)
    covered = [c for c in days if c in by_date]
    missing = [c for c in days if c not in by_date]
    total = sum((by_date[c].gross for c in covered), Decimal("0"))
    expected = Decimal(str(expected_gross)) if expected_gross is not None else None
    variance = (total - expected) if expected is not None else None
    matches = (variance == 0) if variance is not None else None
    theaters = next(
        (by_date[c].theaters for c in covered if by_date[c].theaters is not None),
        None,
    )
    return ReproductionResult(
        start=window_start,
        end=window_end,
        days_covered=len(covered),
        days_missing=tuple(missing),
        total=total,
        expected=expected,
        variance=variance,
        matches=matches,
        theaters=theaters,
    )


def load_daily_gross(path: str | Path) -> list[DailyGross]:
    """Загружает CSV дневных агрегатов; при ошибках — OfficialLoadError со всеми причинами."""
    path = Path(path)
    if not path.exists():
        raise OfficialLoadError(f"file not found: {path}")
    errors: list[str] = []
    rows: list[DailyGross] = []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        missing_cols = [c for c in DAILY_COLUMNS if c not in fieldnames]
        if missing_cols:
            raise OfficialLoadError(f"{path}: missing required columns: {', '.join(missing_cols)}")
        for index, row in enumerate(reader, start=2):
            if row is None or all((v or "").strip() == "" for v in row.values() if isinstance(v, str)):
                continue
            line_errors: list[str] = []

            date_raw = (row.get("date") or "").strip()
            gross_raw = (row.get("gross_usd") or "").strip()
            theaters_raw = (row.get("theaters") or "").strip()
            source_raw = (row.get("source") or "").strip() or "the-numbers"

            d = None
            if not date_raw:
                line_errors.append(f"line {index}: date: required but empty")
            else:
                try:
                    d = date.fromisoformat(date_raw)
                except ValueError:
                    line_errors.append(f"line {index}: date: not a date (YYYY-MM-DD): {date_raw!r}")

            gross = None
            if not gross_raw:
                line_errors.append(f"line {index}: gross_usd: required but empty")
            else:
                try:
                    gross = Decimal(gross_raw)
                    if gross < 0:
                        line_errors.append(f"line {index}: gross_usd: negative: {gross_raw!r}")
                except InvalidOperation:
                    line_errors.append(f"line {index}: gross_usd: not a number: {gross_raw!r}")

            theaters = None
            if theaters_raw:
                try:
                    theaters = int(theaters_raw)
                    if theaters < 0:
                        line_errors.append(f"line {index}: theaters: negative: {theaters_raw!r}")
                except ValueError:
                    line_errors.append(f"line {index}: theaters: not an integer: {theaters_raw!r}")

            errors.extend(line_errors)
            if line_errors:
                continue
            rows.append(DailyGross(date=d, gross=gross, theaters=theaters, source=source_raw))

    if errors:
        raise OfficialLoadError("\n".join(errors))

    seen: dict[date, int] = {}
    for r in rows:
        if r.date in seen:
            raise OfficialLoadError(f"duplicate date: {r.date} (first at {seen[r.date]})")
        seen[r.date] = 1
    return sorted(rows, key=lambda r: r.date)


def load_weekends(path: str | Path) -> list[WeekendGross]:
    """Загружает CSV официальных уикендов; при ошибках — OfficialLoadError со всеми причинами."""
    path = Path(path)
    if not path.exists():
        raise OfficialLoadError(f"file not found: {path}")
    errors: list[str] = []
    rows: list[WeekendGross] = []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        missing_cols = [c for c in WEEKEND_COLUMNS if c not in fieldnames]
        if missing_cols:
            raise OfficialLoadError(f"{path}: missing required columns: {', '.join(missing_cols)}")
        for index, row in enumerate(reader, start=2):
            if row is None or all((v or "").strip() == "" for v in row.values() if isinstance(v, str)):
                continue
            line_errors: list[str] = []

            week_raw = (row.get("week") or "").strip()
            start_raw = (row.get("start_date") or "").strip()
            end_raw = (row.get("end_date") or "").strip()
            gross_raw = (row.get("gross_usd") or "").strip()
            theaters_raw = (row.get("theaters") or "").strip()
            source_raw = (row.get("source") or "").strip() or "the-numbers"

            week = None
            if not week_raw:
                line_errors.append(f"line {index}: week: required but empty")
            else:
                try:
                    week = int(week_raw)
                    if week < 1:
                        line_errors.append(f"line {index}: week: must be >= 1: {week_raw!r}")
                except ValueError:
                    line_errors.append(f"line {index}: week: not an integer: {week_raw!r}")

            start = end = None
            if not start_raw:
                line_errors.append(f"line {index}: start_date: required but empty")
            else:
                try:
                    start = date.fromisoformat(start_raw)
                except ValueError:
                    line_errors.append(f"line {index}: start_date: not a date (YYYY-MM-DD): {start_raw!r}")
            if not end_raw:
                line_errors.append(f"line {index}: end_date: required but empty")
            else:
                try:
                    end = date.fromisoformat(end_raw)
                except ValueError:
                    line_errors.append(f"line {index}: end_date: not a date (YYYY-MM-DD): {end_raw!r}")
            if start is not None and end is not None and end < start:
                line_errors.append(
                    f"line {index}: end_date: earlier than start_date: {end_raw!r} < {start_raw!r}"
                )

            gross = None
            if not gross_raw:
                line_errors.append(f"line {index}: gross_usd: required but empty")
            else:
                try:
                    gross = Decimal(gross_raw)
                    if gross < 0:
                        line_errors.append(f"line {index}: gross_usd: negative: {gross_raw!r}")
                except InvalidOperation:
                    line_errors.append(f"line {index}: gross_usd: not a number: {gross_raw!r}")

            theaters = None
            if theaters_raw:
                try:
                    theaters = int(theaters_raw)
                    if theaters < 0:
                        line_errors.append(f"line {index}: theaters: negative: {theaters_raw!r}")
                except ValueError:
                    line_errors.append(f"line {index}: theaters: not an integer: {theaters_raw!r}")

            errors.extend(line_errors)
            if line_errors:
                continue
            rows.append(WeekendGross(
                week=week, start=start, end=end, gross=gross,
                theaters=theaters, source=source_raw,
            ))

    if errors:
        raise OfficialLoadError("\n".join(errors))

    seen: dict[int, int] = {}
    for r in rows:
        if r.week in seen:
            raise OfficialLoadError(f"duplicate week: {r.week}")
        seen[r.week] = 1
    return sorted(rows, key=lambda r: r.week)


def reproduce_weekends(
    daily_rows,
    weekends,
) -> list[tuple[WeekendGross, ReproductionResult]]:
    """Воспроизводит каждый официальный уикенд по суточным агрегатам.

    Возвращает список пар (официальный уикенд, результат сверки) в порядке week.
    """
    results: list[tuple[WeekendGross, ReproductionResult]] = []
    for weekend in sorted(weekends, key=lambda w: w.week):
        result = reproduce_window_gross(
            daily_rows, weekend.start, weekend.end, weekend.gross
        )
        results.append((weekend, result))
    return results
