"""Локальный загрузчик CSV для релиза и сеансов.

Файл релиза (examples/release.csv), одна строка данных:
    release_id,title,territory,currency,wide_date,timezone,expected_sessions,
    official_first_weekend_gross,official_total_gross,official_source_url,
    official_checked_at,evidence,notes

Файл сеансов (examples/sessions.csv), по строке на сеанс:
    session_id,release_id,theater_id,starts_local,capacity,sold,blocked,unknown

starts_local — ISO 8601 со временной зоной, например 2026-06-14T19:30:00-04:00.
Все строки проверяются с номером строки в сообщении об ошибке.
"""
from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .model import ReleaseInfo, Session

RELEASE_COLUMNS = (
    "release_id", "title", "territory", "currency", "wide_date", "timezone",
    "expected_sessions", "official_first_weekend_gross", "official_total_gross",
    "official_source_url", "official_checked_at", "evidence", "notes",
)

SESSION_COLUMNS = (
    "session_id", "release_id", "theater_id", "starts_local",
    "capacity", "sold", "blocked", "unknown",
)

EVIDENCE_VALUES = ("official_aggregate", "studio_estimate", "unverified")


class CinemaLoadError(Exception):
    """Ошибки загрузки: собираются все, в сообщении — построчно."""


def _read_rows(path: Path, required_columns: tuple[str, ...]) -> list[dict]:
    if not path.exists():
        raise CinemaLoadError(f"file not found: {path}")
    with path.open(newline="", encoding="utf-8") as fh:
        try:
            reader = csv.DictReader(fh)
            fieldnames = list(reader.fieldnames or [])
        except Exception as exc:
            raise CinemaLoadError(f"cannot parse header of {path}: {exc}") from exc
        missing = [c for c in required_columns if c not in fieldnames]
        if missing:
            raise CinemaLoadError(f"{path}: missing required columns: {', '.join(missing)}")
        rows = []
        for index, row in enumerate(reader, start=2):
            if row is None or all((v or "").strip() == "" for v in row.values() if isinstance(v, str)):
                continue
            rows.append({**{c: (row.get(c) or "").strip() for c in fieldnames}, "_line": index})
    return rows


def _required(row: dict, field: str, line: int, errors: list[str]) -> str:
    value = (row.get(field) or "").strip()
    if not value:
        errors.append(f"line {line}: {field}: required but empty")
    return value


def _optional_decimal(value: str, field: str, line: int, errors: list[str]) -> Decimal | None:
    if not value:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        errors.append(f"line {line}: {field}: not a number: {value!r}")
        return None


def _optional_int(value: str, field: str, line: int, errors: list[str]) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        errors.append(f"line {line}: {field}: not an integer: {value!r}")
        return None


def _required_int(row: dict, field: str, line: int, errors: list[str]) -> int | None:
    value = (row.get(field) or "").strip()
    if not value:
        errors.append(f"line {line}: {field}: required but empty")
        return None
    try:
        return int(value)
    except ValueError:
        errors.append(f"line {line}: {field}: not an integer: {value!r}")
        return None


def _optional_date(value: str, field: str, line: int, errors: list[str]) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        errors.append(f"line {line}: {field}: not a date (YYYY-MM-DD): {value!r}")
        return None


def _optional_datetime(value: str, field: str, line: int, errors: list[str]) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        errors.append(f"line {line}: {field}: not an ISO 8601 datetime: {value!r}")
        return None


def load_release(path: str | Path) -> ReleaseInfo:
    """Загружает ровно одну строку релиза; ошибки собираются и поднимаются одной ошибкой."""
    path = Path(path)
    rows = _read_rows(path, RELEASE_COLUMNS)
    if len(rows) != 1:
        raise CinemaLoadError(f"{path}: expected exactly 1 release row, found {len(rows)}")
    row = rows[0]
    line = row["_line"]
    errors: list[str] = []

    release_id = _required(row, "release_id", line, errors)
    title = _required(row, "title", line, errors)
    territory = _required(row, "territory", line, errors)
    currency = _required(row, "currency", line, errors).upper()
    timezone = _required(row, "timezone", line, errors)

    wide_raw = _required(row, "wide_date", line, errors)
    wide_date = None
    if wide_raw:
        try:
            wide_date = date.fromisoformat(wide_raw)
        except ValueError:
            errors.append(f"line {line}: wide_date: not a date (YYYY-MM-DD): {wide_raw!r}")

    expected = _optional_int((row.get("expected_sessions") or "").strip(), "expected_sessions", line, errors)
    first = _optional_decimal((row.get("official_first_weekend_gross") or "").strip(),
                              "official_first_weekend_gross", line, errors)
    total = _optional_decimal((row.get("official_total_gross") or "").strip(),
                              "official_total_gross", line, errors)
    source_url = (row.get("official_source_url") or "").strip() or None
    checked_at = _optional_date((row.get("official_checked_at") or "").strip(),
                                "official_checked_at", line, errors)
    evidence = (row.get("evidence") or "").strip() or "unverified"
    if evidence not in EVIDENCE_VALUES:
        errors.append(
            f"line {line}: evidence: unknown value {evidence!r} "
            f"(expected one of {' | '.join(EVIDENCE_VALUES)})"
        )
        evidence = "unverified"
    notes = (row.get("notes") or "").strip()

    if errors:
        raise CinemaLoadError("\n".join(errors))
    try:
        return ReleaseInfo(
            release_id=release_id,
            title=title,
            territory=territory,
            currency=currency,
            wide_date=wide_date,
            timezone=timezone,
            expected_sessions=expected,
            official_first_weekend_gross=first,
            official_total_gross=total,
            official_source_url=source_url,
            official_checked_at=checked_at,
            evidence=evidence,
            notes=notes,
        )
    except Exception as exc:
        raise CinemaLoadError(f"line {line}: {exc}") from exc


def load_sessions(path: str | Path) -> list[Session]:
    """Загружает сеансы; при ошибках — CinemaLoadError со всеми причинами.

    Дубликаты session_id считаются ошибкой загрузки. Повтор — штатное
    поведение SessionLog, но дубль в исходном файле — брак исходных данных.
    """
    path = Path(path)
    rows = _read_rows(path, SESSION_COLUMNS)
    if not rows:
        raise CinemaLoadError(f"{path}: no session rows")

    sessions: list[Session] = []
    errors: list[str] = []
    seen: dict[str, int] = {}
    for row in rows:
        line = row["_line"]
        line_errors: list[str] = []

        session_id = _required(row, "session_id", line, line_errors)
        release_id = _required(row, "release_id", line, line_errors)
        theater_id = _required(row, "theater_id", line, line_errors)

        starts = _optional_datetime((row.get("starts_local") or "").strip(), "starts_local", line, line_errors)
        if starts is not None and starts.tzinfo is None:
            line_errors.append(f"line {line}: starts_local: must carry a timezone offset")
            starts = None

        capacity = _required_int(row, "capacity", line, line_errors)
        sold = _required_int(row, "sold", line, line_errors)
        blocked = _required_int(row, "blocked", line, line_errors)
        unknown = _required_int(row, "unknown", line, line_errors)

        # Дубликаты проверяем по каждой строке даже при ошибках парсинга:
        # дубль в файле — ошибка, а не штатная история повторов SessionLog.
        if session_id and session_id in seen:
            line_errors.append(
                f"line {line}: duplicate session_id {session_id!r} (first at line {seen[session_id]})"
            )
        elif session_id:
            seen[session_id] = line

        errors.extend(line_errors)
        if line_errors:
            continue
        try:
            sessions.append(
                Session(
                    session_id=session_id,
                    release_id=release_id,
                    theater_id=theater_id,
                    starts_local=starts,
                    capacity=capacity,
                    sold=sold,
                    blocked=blocked,
                    unknown=unknown,
                )
            )
        except Exception as exc:
            errors.append(f"line {line}: {exc}")

    if errors:
        raise CinemaLoadError("\n".join(errors))
    return sessions
