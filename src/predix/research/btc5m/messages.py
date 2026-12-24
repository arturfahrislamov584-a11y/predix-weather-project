"""Сообщения источника цены Chainlink BTC/USD.

Формат входа (CSV или JSONL), один ряд на одно обновление источника:

CSV: message_id,source,source_ts,received_at,price
JSONL: {"message_id": ..., "source": ..., "source_ts": ..., "received_at": ..., "price": ...}

Цена хранится как Decimal из строки без потери точности. Времена — UTC aware.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ...audit.timeutil import parse_utc

PRICE_DECIMAL_PLACES = 2  # число знаков в цене источника из правил контракта


@dataclass(frozen=True)
class Message:
    """Один источник цены (апдейт Chainlink) с временем источника и получения."""

    message_id: str
    source: str
    source_ts: datetime
    received_at: datetime
    price: Decimal

    def __post_init__(self) -> None:
        if not self.message_id:
            raise ValueError("message_id обязателен")
        if not self.source:
            raise ValueError("source обязателен")
        if self.source_ts.tzinfo is None or self.source_ts.utcoffset() is None:
            raise ValueError("source_ts обязателен и aware")
        if self.received_at.tzinfo is None or self.received_at.utcoffset() is None:
            raise ValueError("received_at обязателен и aware")
        if not isinstance(self.price, Decimal):
            raise ValueError("price должен быть Decimal")
        if self.price < 0:
            raise ValueError("price не может быть отрицательной")

    def iso(self) -> dict:
        return {
            "message_id": self.message_id,
            "source": self.source,
            "source_ts": self.source_ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "received_at": self.received_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "price": str(self.price),
        }


def parse_price(value) -> Decimal:
    """Разбор цены из строки/числа без потери точности."""
    if isinstance(value, Decimal):
        price = value
    elif isinstance(value, str):
        price = Decimal(value.strip())
    elif isinstance(value, (int, float)):
        price = Decimal(str(value))
    else:
        raise ValueError(f"неподдерживаемый тип цены: {type(value)!r}")
    if price < 0:
        raise ValueError("price не может быть отрицательной")
    return price


def parse_message(row: dict | str) -> Message:
    """Разбор одной записи (dict из CSV/JSONL или JSON-строка)."""
    if isinstance(row, str):
        row = json.loads(row)
    message_id = str(row.get("message_id") or "").strip()
    source = str(row.get("source") or "").strip()
    source_ts = parse_utc(str(row.get("source_ts") or ""))
    received_at = parse_utc(str(row.get("received_at") or ""))
    price = parse_price(row.get("price"))
    if source_ts is None:
        raise ValueError("source_ts обязателен и должен парситься (UTC, ISO 8601)")
    if received_at is None:
        raise ValueError("received_at обязателен и должен парситься (UTC, ISO 8601)")
    return Message(
        message_id=message_id,
        source=source,
        source_ts=source_ts,
        received_at=received_at,
        price=price,
    )


def load_messages(path: str | Path) -> list[Message]:
    """Загрузить сообщения из CSV или JSONL (по расширению файла либо по содержимому)."""
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    suffix = p.suffix.lower()
    if suffix == ".jsonl":
        rows = [line for line in text.splitlines() if line.strip()]
        return [parse_message(json.loads(r)) for r in rows]
    if suffix == ".csv":
        return _load_csv(text)
    # Фолбэк: JSONL, если первая непустая строка начинается с '{'.
    first = next((l for l in text.splitlines() if l.strip()), "")
    if first.lstrip().startswith("{"):
        rows = text.splitlines()
        return [parse_message(json.loads(r)) for r in rows if r.strip()]
    return _load_csv(text)


def _load_csv(text: str) -> list[Message]:
    reader = csv.DictReader(text.splitlines())
    rows = []
    for line_no, row in enumerate(reader, start=2):
        try:
            rows.append(parse_message(row))
        except (ValueError, InvalidOperation, json.JSONDecodeError) as e:
            raise ValueError(f"строка {line_no}: {e}") from e
    return rows


def dedup(messages: list[Message]) -> tuple[list[Message], dict]:
    """Свести дубли по message_id.

    Дубликат идентичного payload — не влияет на исход. Дубликат с другой
    полезной нагрузкой (конфликт) — берётся первое по порядку получение,
    конфликт фиксируется в счётчиках.
    """
    seen: dict[str, Message] = {}
    conflicts = 0
    duplicates = 0
    kept: list[Message] = []
    for m in messages:
        prev = seen.get(m.message_id)
        if prev is None:
            seen[m.message_id] = m
            kept.append(m)
            continue
        if prev.source == m.source and prev.source_ts == m.source_ts and prev.received_at == m.received_at and prev.price == m.price:
            duplicates += 1
            continue
        conflicts += 1
        # keep the first (earliest received) message as canonical
        continue
    return kept, {"duplicates": duplicates, "conflicts": conflicts}


def sort_by_receipt(messages: list[Message]) -> list[Message]:
    """Сортировка по порядку получения; стабильный tie-break по source_ts и message_id."""
    return sorted(messages, key=lambda m: (m.received_at, m.source_ts, m.message_id))

