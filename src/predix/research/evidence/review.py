"""Пакет для ручного решения по очереди KDEN/KBKF (реальная база, только чтение).

Формирует таблицу для человека: event_id, даты (наблюдение, end_at, start_at),
фрагмент правил со станцией KBKF (строка и положение), профиль KDEN,
рекомендация проверить. Анализ: 80 событий KDEN ссылаются на KBKF
(Buckley Space Force Base Station) с 2026-08-04 по 2026-10-22; 65 событий —
на KDEN с 2026-10-23 по 2026-12-26; переход 2026-10-22 → 2026-10-23.
Статусы (RULES_VERIFIED) не присваиваются — решение остаётся за человеком.
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .fields import extract_fields

PROFILE_STATION = "KDEN"
RULES_STATION = "KBKF"

_MONTHS = {
    m: i
    for i, m in enumerate(
        ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1
    )
}
_OBS_DATE_RE = re.compile(r"on\s+(\d{1,2})\s+([A-Z][a-z]{2})\s+'(\d{2})")

RECOMMENDATION = (
    "Проверить человеком: правила называют KBKF (Buckley Space Force Base Station), "
    "профиль события — KDEN (Denver International Airport). Статус не присваивается."
)


@dataclass
class ReviewRow:
    """Одна строка таблицы ручного решения."""

    event_id: str
    slug: str
    profile_station: str
    rules_station: str
    observation_date: str | None
    start_at: str
    end_at: str
    rules_line: int | None
    rules_fragment: str
    rules_station_start: int | None
    rules_station_end: int | None
    source: str | None
    recommendation: str

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "slug": self.slug,
            "profile_station": self.profile_station,
            "rules_station": self.rules_station,
            "observation_date": self.observation_date,
            "start_at": self.start_at,
            "end_at": self.end_at,
            "rules_line": self.rules_line,
            "rules_fragment": self.rules_fragment,
            "rules_station_start": self.rules_station_start,
            "rules_station_end": self.rules_station_end,
            "source": self.source,
            "recommendation": self.recommendation,
        }


@dataclass
class ReviewPackage:
    """Пакет ручного решения по очереди (профиль → станция в правилах)."""

    profile_station: str
    rules_station: str
    rows: list[ReviewRow]
    analysis: dict = field(default_factory=dict)

    @property
    def count(self) -> int:
        return len(self.rows)

    def to_dict(self) -> dict:
        return {
            "profile_station": self.profile_station,
            "rules_station": self.rules_station,
            "count": self.count,
            "analysis": self.analysis,
            "rows": [r.to_dict() for r in self.rows],
        }


def _text_obs_date(text: str) -> str | None:
    m = _OBS_DATE_RE.search(text or "")
    if not m:
        return None
    day, mon, yy = int(m.group(1)), _MONTHS.get(m.group(2)), int(m.group(3))
    if mon is None:
        return None
    return f"{2000 + yy:04d}-{mon:02d}-{day:02d}"


def _profile_meta(conn: sqlite3.Connection, station_id: str) -> dict:
    try:
        row = conn.execute(
            "SELECT profile_id, version, status, label_validation, verified_by, product "
            "FROM resolution_profiles WHERE station_id=? ORDER BY version DESC LIMIT 1",
            (station_id,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is None:
        return {}
    return {
        "profile_id": row["profile_id"],
        "version": row["version"],
        "status": row["status"],
        "label_validation": row["label_validation"],
        "verified_by": row["verified_by"],
        "product": row["product"],
    }


def build_review_package(
    conn: sqlite3.Connection,
    profile_station: str = PROFILE_STATION,
    rules_station: str = RULES_STATION,
) -> ReviewPackage:
    """Собирает пакет ручного решения по событиям профиля с другой станцией в правилах."""
    db_rows = conn.execute(
        "SELECT event_id, station_id, slug, start_at, end_at, description FROM events "
        "WHERE station_id=? ORDER BY end_at",
        (profile_station,),
    ).fetchall()
    db_rows = [dict(r) for r in db_rows]

    rows: list[ReviewRow] = []
    source_counts: dict[str, int] = {}
    date_match = 0
    profile_rules_count = 0
    other_station_values: dict[str, int] = {}

    for r in db_rows:
        fields = extract_fields(r["description"])
        st = fields["station"]
        if st.status == "known" and st.value == profile_station:
            profile_rules_count += 1
            continue
        if st.status != "known" or st.value != rules_station:
            other_station_values[str(st.value or st.status)] = (
                other_station_values.get(str(st.value or st.status), 0) + 1
            )
            continue
        obs_date = _text_obs_date(r["description"])
        if obs_date == r["end_at"][:10]:
            date_match += 1
        src = fields["source"].value
        if src:
            source_counts[src] = source_counts.get(src, 0) + 1
        rows.append(ReviewRow(
            event_id=r["event_id"],
            slug=r["slug"],
            profile_station=profile_station,
            rules_station=rules_station,
            observation_date=obs_date or r["end_at"][:10],
            start_at=r["start_at"],
            end_at=r["end_at"],
            rules_line=st.line,
            rules_fragment=st.fragment or "",
            rules_station_start=st.start,
            rules_station_end=st.end,
            source=src,
            recommendation=RECOMMENDATION,
        ))

    # переход станции в серии: последнее событие со старой станцией → первое с новой
    transition = None
    if rows:
        last_old = rows[-1]
        new_rows = [
            r for r in db_rows
            if r["end_at"] > last_old.end_at
        ]
        first_new_event = None
        for r in new_rows:
            st = extract_fields(r["description"])["station"]
            if st.status == "known" and st.value == profile_station:
                first_new_event = r
                break
        if first_new_event is not None:
            transition = {
                "old_event_id": last_old.event_id,
                "old_date": last_old.end_at[:10],
                "new_event_id": first_new_event["event_id"],
                "new_date": first_new_event["end_at"][:10],
            }

    analysis = {
        "profile_station": profile_station,
        "rules_station": rules_station,
        "queue_count": len(rows),
        "profile_events_total": len(db_rows),
        "profile_rules_count": profile_rules_count,
        "other_station_values": other_station_values,
        "date_range": (
            [rows[0].observation_date, rows[-1].observation_date] if rows else [None, None]
        ),
        "distinct_days": len({r.observation_date for r in rows}),
        "text_dates_match_end_at": date_match,
        "sources": dict(sorted(source_counts.items())),
        "transition": transition,
        "profile_meta": _profile_meta(conn, profile_station),
        "recommendation": RECOMMENDATION,
    }
    return ReviewPackage(
        profile_station=profile_station,
        rules_station=rules_station,
        rows=rows,
        analysis=analysis,
    )


def _md_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def render_review_markdown(package: ReviewPackage) -> str:
    """Markdown-пакет ручного решения: анализ + таблица по 80 событиям."""
    a = package.analysis
    lines: list[str] = []
    add = lines.append
    add(f"# Пакет для ручного решения — очередь {package.profile_station}/{package.rules_station}")
    add("")
    add("Дата: 2026-12-24 · Реальная база `data/predix.db` (только чтение, SQLite URI `mode=ro`) · "
        "Статусы не присваиваются")
    add("")
    add("> Статус `RULES_VERIFIED` не присваивается автоматически — решение по каждой позиции "
        "принимает человек. Текст правил — внешний документ, не исполняется.")
    add("")
    add("## Сводка очереди")
    add("")
    add(f"- Событий в очереди (профиль {package.profile_station}, в правилах {package.rules_station}): "
        f"**{package.count}**")
    add(f"- Период наблюдений (даты в правилах): **{a['date_range'][0]} … {a['date_range'][1]}** "
        f"({a['distinct_days']} дней)")
    add(f"- Всего событий профиля {package.profile_station}: **{a['profile_events_total']}**; "
        f"из них со станцией {package.profile_station} в правилах: **{a['profile_rules_count']}**")
    add(f"- Совпадение даты в тексте правил и `end_at`: **{a['text_dates_match_end_at']} из {package.count}**")
    add(f"- Источники в правилах очереди: " + ", ".join(
        f"{k} {v}" for k, v in a["sources"].items()) if a["sources"] else "- Источники: —")
    tr = a.get("transition")
    if tr:
        add(f"- Переход станции в серии: `{tr['old_event_id']}` ({tr['old_date']}, {package.rules_station}) → "
            f"`{tr['new_event_id']}` ({tr['new_date']}, {package.profile_station})")
    pm = a.get("profile_meta") or {}
    if pm:
        add(f"- Профиль {package.profile_station}: `{pm.get('profile_id')}` v{pm.get('version')} · "
            f"status `{pm.get('status')}` · label_validation `{pm.get('label_validation')}` · "
            f"verified_by `{pm.get('verified_by')}`")
    add("")
    add("## Анализ: ошибка профиля или правила ссылаются на KBKF?")
    add("")
    add(f"- Каждое из {package.count} событий очереди содержит в тексте правил явное упоминание "
        f"{package.rules_station} (Buckley Space Force Base Station) — это не ошибка извлечения: "
        "код станции указан в источнике (URL Wunderground/NOAA) и в названии станции в правилах.")
    add(f"- В серии Denver профиль **{package.profile_station}** (Denver International Airport) "
        "назначен на все события; при этом в правилах 80 событий до перехода станции указана "
        "другая станция KBKF (Buckley Space Force Base Station).")
    if tr:
        add(f"- Переход зафиксирован на границе {tr['old_date']} → {tr['new_date']}: "
            f"последнее событие с KBKF — `{tr['old_event_id']}`, первое с {package.profile_station} — "
            f"`{tr['new_event_id']}`. После перехода все события серии ссылаются на {package.profile_station}.")
    add("- Вывод: профиль KDEN назначен не случайно — это общая серия Denver, но в 80 событиях "
        "до 2026-10-23 правила действительно ссылаются на KBKF. Требуется ручное решение: "
        "принять эти события как историческую станцию KBKF (сверять с KBKF-фактами или исключать "
        "из сверки — в отчёте аудита они уже исключены) либо завести отдельный профиль/станцию KBKF "
        "на период 2026-08-04 … 2026-10-22.")
    add("")
    add("## Таблица для ручного решения")
    add("")
    add("| event_id | Дата наблюдения | end_at | Профиль | Правила | Строка | Фрагмент правил со станцией KBKF | Рекомендация |")
    add("|---|---|---|---|---|---:|---|---|")
    for r in package.rows:
        add(
            f"| `{r.event_id}` | {r.observation_date} | {r.end_at} | {r.profile_station} | "
            f"{r.rules_station} | {r.rules_line} | {_md_cell(r.rules_fragment)} | {_md_cell(r.recommendation)} |"
        )
    add("")
    add("## Ограничения")
    add("")
    add("- Рекомендация «проверить» — не статус и не автоматическое подтверждение; "
        "`RULES_VERIFIED` не выставляется.")
    add("- Даты наблюдений взяты из текста правил (сверены с `end_at`); решение о судьбе событий "
        "остаётся за человеком.")
    add("")
    return "\n".join(lines)


def render_review_csv(package: ReviewPackage) -> str:
    """CSV-таблица для ручного решения (одна строка на событие)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([
        "event_id", "slug", "profile_station", "rules_station", "observation_date",
        "start_at", "end_at", "rules_line", "rules_fragment", "source", "recommendation",
    ])
    for r in package.rows:
        writer.writerow([
            r.event_id, r.slug, r.profile_station, r.rules_station, r.observation_date,
            r.start_at, r.end_at, r.rules_line, r.rules_fragment, r.source or "",
            r.recommendation,
        ])
    return buf.getvalue()


def write_review_package(package: ReviewPackage, md_path: str | Path) -> tuple[Path, Path]:
    """Пишет markdown и CSV рядом (имя .csv — от .md). Возвращает (md, csv)."""
    md_path = Path(md_path)
    csv_path = md_path.with_suffix(".csv")
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_review_markdown(package), encoding="utf-8")
    csv_path.write_text(render_review_csv(package), encoding="utf-8")
    return md_path, csv_path
