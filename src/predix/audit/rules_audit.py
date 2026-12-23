"""Аудит правил городов: полнота разбиения диапазонов и сверка итогов с фактическими суточными максимумами.

Для каждого события закрытой серии города:
- подписи диапазонов из реестра → Outcome; проверка полноты разбиения (check_partition, precision=0);
- фактический суточный максимум IEM ASOS (°F) → вычисленный диапазон;
- сверка вычисленного диапазона с официальным победителем Polymarket (settlements).
"""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo

from ..audit.timeutil import parse_utc
from ..domain.models import Outcome
from ..rules.partition import check_partition
from ..storage.registry import Registry

_ICAO_IN_PARENS = re.compile(r"\(([A-Z]{4})\)")
_ICAO_BARE = re.compile(r"\b(K[A-Z]{3})\b")
_SITE_PARAM = re.compile(r"site=([a-z]{3,4})\b", re.I)


def station_hint_from_rules(description: str | None) -> str | None:
    """ICAO станции расчёта из текста правил: «(KDEN)», «/KBKF», «site=katl»."""
    text = description or ""
    m = _ICAO_IN_PARENS.search(text) or _ICAO_BARE.search(text)
    if m:
        return m.group(1)
    m = _SITE_PARAM.search(text)
    if m:
        code = m.group(1).upper()
        return code if code.startswith("K") else f"K{code}"
    return None


def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def _dec_or_none(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _row_unit(row) -> str:
    try:
        value = row["unit"]
    except (IndexError, KeyError):
        return "F"
    return str(value).upper() if value else "F"


def _outcomes_from_rows(rows) -> tuple[list[Outcome], list[str]]:
    """Строки outcomes → модели Outcome и список неразобранных подписей."""
    outcomes: list[Outcome] = []
    unparsed: list[str] = []
    for idx, r in enumerate(rows):
        lo = _dec_or_none(r["lower"])
        hi = _dec_or_none(r["upper"])
        if lo is None and hi is None:
            unparsed.append(r["label"] or r["outcome_id"])
            continue
        outcomes.append(
            Outcome(
                outcome_id=r["outcome_id"],
                label=r["label"] or r["outcome_id"],
                lower=lo,
                upper=hi,
                lower_inclusive=bool(r["lower_inclusive"]) if lo is not None else False,
                upper_inclusive=bool(r["upper_inclusive"]) if hi is not None else False,
                unit=_row_unit(r),
                sort_order=int(r["sort_order"]) if r["sort_order"] is not None else idx + 1,
            )
        )
    return outcomes, unparsed


def _winner_for_value(outcomes: list[Outcome], value: float) -> str | None:
    v = Fraction(_round_half_up(value))
    hits = [o for o in outcomes if o.contains(v)]
    return hits[0].outcome_id if len(hits) == 1 else None


def audit_station_rules(registry: Registry, station_id: str, timezone_name: str) -> dict:
    """Проверка правил и сверка итогов по всем закрытым RESOLVED-событиям станции."""
    rows = registry.conn.execute(
        """
        SELECT e.event_id, e.end_at, e.slug, e.description, s.official_winner_outcome_id AS winner
        FROM events e JOIN settlements s ON s.event_id = e.event_id AND s.version = 1
        WHERE e.station_id=? AND e.closed=1 AND s.status='RESOLVED'
        ORDER BY e.end_at
        """,
        (station_id,),
    ).fetchall()
    actuals = {
        r["date"]: float(r["tmax_f"])
        for r in registry.conn.execute(
            "SELECT date, tmax_f FROM daily_actuals WHERE station_id=?", (station_id,)
        )
    }
    tz = ZoneInfo(timezone_name)
    events: list[dict] = []
    for r in rows:
        end_dt = parse_utc(r["end_at"])
        if end_dt is None:
            continue
        day = end_dt.date()  # дата события в правилах Polymarket = дата end_at в UTC (для °C-городов местный день может быть следующим)
        orows = registry.conn.execute(
            "SELECT outcome_id, label, lower, upper, lower_inclusive, upper_inclusive, unit, sort_order "
            "FROM outcomes WHERE event_id=? ORDER BY sort_order",
            (r["event_id"],),
        ).fetchall()
        outcomes, unparsed = _outcomes_from_rows(orows)
        issues = check_partition(outcomes, precision=0) if outcomes else ["no parsed outcomes"]
        hint = station_hint_from_rules(r["description"])
        station_mismatch = hint is not None and hint != station_id
        actual_f = actuals.get(day.isoformat())
        unit = outcomes[0].unit if outcomes else "F"
        actual = None
        if actual_f is not None:
            actual = (actual_f - 32.0) * 5.0 / 9.0 if unit == "C" else actual_f
        computed = (
            _winner_for_value(outcomes, actual)
            if (actual is not None and not issues and not unparsed and not station_mismatch)
            else None
        )
        official = r["winner"]
        agree = (
            (computed == official)
            if (computed is not None and official and not station_mismatch)
            else None
        )
        events.append(
            {
                "event_id": r["event_id"],
                "slug": r["slug"],
                "day": day.isoformat(),
                "outcomes": len(orows),
                "unparsed_labels": unparsed,
                "partition_issues": issues,
                "station_hint": hint,
                "station_mismatch": station_mismatch,
                "actual_f": actual_f,
                "actual": actual,
                "unit": unit,
                "computed_winner": computed,
                "official_winner": official,
                "agree": agree,
            }
        )

    n = len(events)
    comparable = [e for e in events if not e["station_mismatch"]]
    partition_ok = sum(1 for e in events if not e["partition_issues"] and not e["unparsed_labels"])
    unparsed_events = sum(1 for e in events if e["unparsed_labels"])
    compared = sum(1 for e in comparable if e["agree"] is not None)
    agree = sum(1 for e in comparable if e["agree"] is True)
    disagree = [e for e in comparable if e["agree"] is False]
    missing_actual = sum(1 for e in comparable if e["actual_f"] is None)
    other_station = [e for e in events if e["station_mismatch"]]
    days = [e["day"] for e in events]

    hint_segments: dict[str | None, dict] = {}
    for e in sorted(events, key=lambda x: x["day"]):
        seg = hint_segments.setdefault(
            e["station_hint"], {"hint": e["station_hint"], "first_day": e["day"],
                                "last_day": e["day"], "events": 0, "mismatch": e["station_mismatch"]}
        )
        seg["last_day"] = e["day"]
        seg["events"] += 1
    return {
        "station_id": station_id,
        "events": n,
        "period": [min(days), max(days)] if days else [None, None],
        "partition_ok": partition_ok,
        "events_with_unparsed_labels": unparsed_events,
        "compared": compared,
        "agree": agree,
        "disagree": len(disagree),
        "missing_actual": missing_actual,
        "other_station": len(other_station),
        "agreement_share": (agree / compared) if compared else None,
        "station_history": sorted(hint_segments.values(), key=lambda s: s["first_day"]),
        "disagreements": [
            {
                "slug": e["slug"],
                "day": e["day"],
                "actual_f": e["actual_f"],
                "actual": e["actual"],
                "unit": e["unit"],
                "computed": e["computed_winner"],
                "official": e["official_winner"],
            }
            for e in disagree[:10]
        ],
        "events_detail": events,
    }


def run_rules_audit(
    registry: Registry,
    *,
    station_ids: list[str] | None = None,
    out_dir: Path = Path("reports/audit"),
    data_dir: Path = Path("data/audit"),
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    if station_ids is None:
        station_ids = [
            r["station_id"]
            for r in registry.conn.execute("SELECT station_id FROM stations ORDER BY station_id")
        ]
    stations: list[dict] = []
    for sid in station_ids:
        row = registry.conn.execute(
            "SELECT station_id, name, timezone FROM stations WHERE station_id=?", (sid,)
        ).fetchone()
        if row is None:
            stations.append({"station_id": sid, "error": "station not found"})
            continue
        res = audit_station_rules(registry, sid, row["timezone"])
        res["name"] = row["name"]
        stations.append(res)
    ok = [s for s in stations if "error" not in s]
    total_events = sum(s["events"] for s in ok)
    total_compared = sum(s["compared"] for s in ok)
    total_agree = sum(s["agree"] for s in ok)
    total_partition_ok = sum(s["partition_ok"] for s in ok)
    total_other_station = sum(s["other_station"] for s in ok)
    result = {
        "method": (
            "Подписи диапазонов из реестра (outcomes) проверяются check_partition(precision=0); "
            "станция расчёта извлекается из текста правил; факт — суточный максимум IEM ASOS (°F; "
            "для °C-городов переведён в °C) за дату события (end_at в UTC); вычисленный диапазон сверяется с official_winner_outcome_id "
            "(settlements). События, где правила называют другую станцию, из сверки исключены."
        ),
        "totals": {
            "stations": len(ok),
            "events": total_events,
            "partition_ok": total_partition_ok,
            "compared": total_compared,
            "agree": total_agree,
            "other_station": total_other_station,
            "agreement_share": (total_agree / total_compared) if total_compared else None,
        },
        "stations": stations,
    }
    (data_dir / "rules_cities.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (out_dir / "rules_cities.md").write_text(render_rules_report(result), encoding="utf-8")
    return result


def _fmt_share(x) -> str:
    return "—" if x is None else f"{float(x) * 100:.1f}%".replace(".", ",")


def render_rules_report(result: dict) -> str:
    totals = result["totals"]
    lines: list[str] = []
    add = lines.append
    add("# Аудит правил городов — разбиение диапазонов и сверка итогов")
    add("")
    add(f"Метод: {result['method']}")
    add("")
    add(f"- Городов: **{totals['stations']}**, закрытых RESOLVED-событий: **{totals['events']}**")
    add(f"- Разбиение диапазонов корректно (без пробелов, перекрытий и неразобранных подписей): "
        f"**{totals['partition_ok']}** из {totals['events']}")
    add(f"- Сверено с фактом IEM ASOS: **{totals['compared']}**, совпало с официальным победителем: "
        f"**{totals['agree']}** ({_fmt_share(totals['agreement_share'])})")
    add(f"- Событий с другой станцией в тексте правил (не сравниваются с фактом этой станции): "
        f"**{totals['other_station']}**")
    add("")
    add("| Город | Станция | Период | Событий | Разбиение ok | Неразобранных подписей | Другая станция в правилах | Сверено | Совпало | Расхождений | Нет факта |")
    add("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for s in result["stations"]:
        if "error" in s:
            add(f"| {s['station_id']} | — | — | — | — | — | — | — | — | — | — |")
            continue
        period = f"{s['period'][0]} … {s['period'][1]}" if s["period"][0] else "—"
        add(
            f"| {s['station_id']} | {s.get('name', '—')} | {period} | {s['events']} | {s['partition_ok']} | "
            f"{s['events_with_unparsed_labels']} | {s['other_station']} | {s['compared']} | {s['agree']} | "
            f"{s['disagree']} | {s['missing_actual']} |"
        )
    add("")
    add("## История станции расчёта в тексте правил")
    add("")
    add("| Город | Станция в правилах | Период | Событий | Совпадает с профилем |")
    add("|---|---|---|---:|---|")
    for s in result["stations"]:
        if "error" in s:
            continue
        for seg in s.get("station_history", []):
            hint = seg["hint"] or "— (в тексте не указана)"
            add(f"| {s['station_id']} | {hint} | {seg['first_day']} … {seg['last_day']} | "
                f"{seg['events']} | {'нет' if seg['mismatch'] else 'да'} |")
    add("")
    add("## Расхождения (вычисленный диапазон ≠ официальный победитель)")
    add("")
    any_dis = False
    for s in result["stations"]:
        if "error" in s or not s["disagreements"]:
            continue
        any_dis = True
        for d in s["disagreements"]:
            val = d.get("actual", d["actual_f"])
            unit = d.get("unit", "F")
            shown = f"{val:.2f}" if isinstance(val, (int, float)) else str(val)
            add(f"- {s['station_id']} {d['slug']}: факт {shown} °{unit} → {d['computed']}, "
                f"официально {d['official']}")
    if not any_dis:
        add("- нет")
    add("")
    add("## Ограничения")
    add("")
    add("- Статус `RULES_VERIFIED` профилям может присвоить только человек после ручной проверки; "
        "настоящий отчёт — машинная проверка разбиения и сверки итогов, а не ручное подтверждение.")
    add("- Факт берётся из IEM ASOS (целые °F по METAR; для °C-городов переводится в °C); расхождение возможно из-за округления/источника "
        "расчёта Polymarket (правила могут ссылаться на конкретный источник станции).")
    add("")
    return "\n".join(lines) + "\n"
