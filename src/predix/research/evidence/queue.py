"""Очередь событий и неоднозначные правила (реальная база, только чтение).

Читает таблицу ``events`` из ``data/predix.db`` (SQLite URI ``mode=ro``) и
классифицирует каждое событие. Список неоднозначных правил — вручную
определённый: ниже, в ``AMBIGUOUS_RULES``, каждая причина сопровождена
пояснением, почему это не однозначно. Числа измеряются на прогоне, а не
выдумываются — никаких статусов (RULES_VERIFIED) не присваивается.

Текст правил — внешний документ: не исполняется, только читается.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from .fields import extract_fields

# Ручной список неоднозначных правил (определение — вручную, по данным прогона).
# Каждый ключ сопровождается описанием причины и источником.
AMBIGUOUS_RULES: list[tuple[str, str, str]] = [
    (
        "station-contradictory",
        "Противоречие станции в тексте",
        "В тексте правил указаны несколько разных кодов станций (например «(KBKF)» и «(KJFK)»). "
        "Событие невозможно однозначно сопоставить профилю — требуется ручное решение. "
        "Код станции из URL (site=/ids=) — полный код ICAO, префикс K не добавляется.",
    ),
    (
        "station-mismatch",
        "Станция в правилах ≠ станция профиля",
        "Текст правил называет станцию расчёта, отличающуюся от ``station_id`` профиля "
        "(пример: KDEN-события с KBKF до смены станции). Решение — только руками.",
    ),
    (
        "unknown-field",
        "Поле без подтверждения",
        "Одно или несколько полей (станция, источник, единицы, округление, границы суток, условия) "
        "не подтверждены паттернами извлечения. Такие поля и события — в очередь ручного рассмотрения, "
        "а не в выведенные как известные.",
    ),
]


@dataclass
class QueueItem:
    """Событие, попавшее в неоднозначную очередь."""

    event_id: str
    station_id: str
    slug: str
    end_at: str
    reasons: list[str]
    extracted_station: str | None
    extracted_station_status: str
    station_distinct: list[str] = field(default_factory=list)
    station_fragments: list[dict] = field(default_factory=list)
    station_line: int | None = None

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "station_id": self.station_id,
            "slug": self.slug,
            "end_at": self.end_at,
            "reasons": self.reasons,
            "extracted_station": self.extracted_station,
            "extracted_station_status": self.extracted_station_status,
            "station_distinct": self.station_distinct,
            "station_fragments": self.station_fragments,
            "station_line": self.station_line,
        }


@dataclass
class RuleCount:
    """Счётчик одного правила по всей базе."""

    key: str
    label: str
    description: str
    count: int
    share: float

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "count": self.count,
            "share": self.share,
        }


@dataclass
class StationRow:
    """Строка сводки по станции профиля."""

    station_id: str
    total: int
    ambiguous: int
    contradictions: int
    mismatches: int
    unknown: int

    def to_dict(self) -> dict:
        return {
            "station_id": self.station_id,
            "total": self.total,
            "ambiguous": self.ambiguous,
            "contradictions": self.contradictions,
            "mismatches": self.mismatches,
            "unknown": self.unknown,
        }


@dataclass
class QueueReport:
    """Сводный результат прогона очереди по всем событиям."""

    total: int
    rules: list[RuleCount]
    stations: list[StationRow]
    items: list[QueueItem]
    contradiction_case: dict | None = None

    @property
    def ambiguous_count(self) -> int:
        return len(self.items)

    @property
    def ambiguous_share(self) -> float:
        return (len(self.items) / self.total) if self.total else 0.0

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "ambiguous_count": self.ambiguous_count,
            "ambiguous_share": self.ambiguous_share,
            "rules": [r.to_dict() for r in self.rules],
            "stations": [s.to_dict() for s in self.stations],
            "items": [i.to_dict() for i in self.items],
            "contradiction_case": self.contradiction_case,
        }


def load_events(conn: sqlite3.Connection, station_id: str | None = None) -> list[dict]:
    """Считывает события (только чтение). station_id=None — все станции."""
    if station_id is None:
        rows = conn.execute(
            "SELECT event_id, station_id, slug, end_at, description FROM events "
            "ORDER BY station_id, end_at"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT event_id, station_id, slug, end_at, description FROM events "
            "WHERE station_id=? ORDER BY end_at",
            (station_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _event_record(row: dict) -> QueueItem | None:
    """Классифицирует одно событие. Возвращает QueueItem | None (без тревог)."""
    fields = extract_fields(row["description"])
    st = fields["station"]
    station_reasons: list[str] = []
    distinct: list[str] = []
    fragments: list[dict] = []
    line = st.line

    if st.status == "contradictory":
        station_reasons.append("station-contradictory")
        distinct = list(st.detail.get("distinct", []))
        fragments = list(st.detail.get("fragments", []))
    elif st.status == "unknown":
        station_reasons.append("unknown-field")
    elif st.value != row["station_id"]:
        station_reasons.append("station-mismatch")

    # unknown-field: любые поля без подтверждения (проверяется отдельно, независимо)
    unknown_fields = [name for name, f in fields.items() if f.status == "unknown"]
    reasons = list(station_reasons)
    if unknown_fields:
        if "unknown-field" not in reasons:
            reasons.append("unknown-field")

    if not reasons:
        return None

    return QueueItem(
        event_id=row["event_id"],
        station_id=row["station_id"],
        slug=row["slug"],
        end_at=row["end_at"],
        reasons=reasons,
        extracted_station=st.value if st.status != "contradictory" else None,
        extracted_station_status=st.status,
        station_distinct=distinct,
        station_fragments=fragments,
        station_line=line,
    )


def build_queue(conn: sqlite3.Connection, station_id: str | None = None) -> QueueReport:
    """Проходит все события и возвращает очередь неоднозначных правил."""
    rows = load_events(conn, station_id)
    items: list[QueueItem] = []
    for r in rows:
        rec = _event_record(r)
        if rec is not None:
            items.append(rec)

    rules: list[RuleCount] = []
    for key, label, description in AMBIGUOUS_RULES:
        n = sum(1 for i in items if key in i.reasons)
        share = (n / len(rows)) if rows else 0.0
        rules.append(RuleCount(key=key, label=label, description=description, count=n, share=share))

    per_station: dict[str, StationRow] = {}
    for r in rows:
        sid = r["station_id"]
        if sid not in per_station:
            per_station[sid] = StationRow(sid, 0, 0, 0, 0, 0)
        per_station[sid].total += 1
    for item in items:
        row = per_station[item.station_id]
        row.ambiguous += 1
        if "station-contradictory" in item.reasons:
            row.contradictions += 1
        if "station-mismatch" in item.reasons:
            row.mismatches += 1
        if "unknown-field" in item.reasons:
            row.unknown += 1
    stations = [per_station[sid] for sid in sorted(per_station)]

    contradiction_case = None
    contradictory_items = [i for i in items if "station-contradictory" in i.reasons]
    if contradictory_items:
        first = contradictory_items[0]
        contradiction_case = {
            "event_id": first.event_id,
            "station_id": first.station_id,
            "slug": first.slug,
            "end_at": first.end_at,
            "distinct": first.station_distinct,
            "fragments": first.station_fragments,
            "station_line": first.station_line,
            "count": len(contradictory_items),
        }

    return QueueReport(
        total=len(rows),
        rules=rules,
        stations=stations,
        items=items,
        contradiction_case=contradiction_case,
    )


def render_queue_text(report: QueueReport) -> str:
    """Текстовый раздел очереди (детерминированный)."""
    lines: list[str] = []
    lines.append("# Очередь событий и неоднозначные правила (реальная база, только чтение)")
    lines.append("")
    lines.append(f"- Событий просмотрено: **{report.total}**")
    lines.append(f"- Неоднозначных: **{report.ambiguous_count}** ({report.ambiguous_share * 100:.2f}%)")
    lines.append("")
    lines.append("## Ручной список неоднозначных правил")
    lines.append("")
    lines.append("| Правило | Событий | Доля |")
    lines.append("|---|---:|---:|")
    for rule in report.rules:
        lines.append(f"| {rule.label} (`{rule.key}`) | {rule.count} | {rule.share * 100:.2f}% |")
    lines.append("")
    lines.append("## Сводка по станциям")
    lines.append("")
    lines.append("| Станция | Событий | Неоднозначных | Противоречий | Расхождений | Неизвестных |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for s in report.stations:
        lines.append(f"| {s.station_id} | {s.total} | {s.ambiguous} | {s.contradictions} | {s.mismatches} | {s.unknown} |")
    lines.append("")
    if report.contradiction_case:
        c = report.contradiction_case
        lines.append("## Реальный кейс противоречия")
        lines.append("")
        lines.append(f"- Событие: `{c['event_id']}` ({c['station_id']}) — `{c['slug']}` ({c['end_at']})")
        lines.append(f"- Коды станций в тексте: {', '.join(c['distinct'])}")
        lines.append(f"- Противоречий в базе: {c['count']}")
        lines.append("")
        for f in c["fragments"]:
            lines.append(f"  - {f.get('icao', '?')}: строка {f.get('line')} — «{f.get('fragment')}»")
        lines.append("")
    else:
        lines.append("## Противоречия станции")
        lines.append("")
        lines.append("- реальных конфликтов станции в базе нет (0)")
        lines.append("")
    mismatched_pairs: dict[tuple[str, str], int] = {}
    for item in report.items:
        if "station-mismatch" in item.reasons and item.extracted_station:
            key = (item.station_id, item.extracted_station)
            mismatched_pairs[key] = mismatched_pairs.get(key, 0) + 1
    if mismatched_pairs:
        lines.append("## Расхождения «станция в правилах ≠ станция профиля»")
        lines.append("")
        for (profile, rules_station), n in sorted(mismatched_pairs.items()):
            lines.append(f"- профиль {profile} → в правилах {rules_station}: {n}")
        lines.append("")
    lines.append("Ручной список правил определён вручную (см. docstring `queue.py`); "
                 "доля неоднозначных правил — это доля событий с хотя бы одной причиной "
                 "из списка. Статусы не присваиваются автоматически.")
    return "\n".join(lines)
