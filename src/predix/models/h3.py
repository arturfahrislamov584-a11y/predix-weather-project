"""H3 (предварительная версия): реакция цен на новые наблюдения METAR.

Для каждого свежего наблюдения (появилось в системе не позднее max_lag_minutes после
фактического времени) находим событие станции на ту же локальную дату и сравниваем
вектор цен YES-исходов до и после получения данных. Метрика реакции — total variation
distance (TVD) между ценами до и после; контроль — TVD за то же окно до наблюдения.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo

from ..storage.registry import Registry


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _mid(bid, ask) -> float | None:
    b = float(bid) if bid not in (None, "") else None
    a = float(ask) if ask not in (None, "") else None
    if b is not None and a is not None:
        return (b + a) / 2.0
    return a if a is not None else b


def tvd(before: dict[str, float], after: dict[str, float]) -> float | None:
    """Total variation distance между двумя распределениями цен по общим исходам."""
    common = [k for k in before if k in after]
    if not common:
        return None
    return 0.5 * sum(abs(after[k] - before[k]) for k in common)


def _agg(values: list[float | None]) -> dict | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return {"n": len(vals), "mean": round(mean(vals), 4), "median": round(median(vals), 4)}


def _fmt(x) -> str:
    if x is None:
        return "—"
    try:
        return f"{float(x):.4f}".replace(".", ",")
    except (TypeError, ValueError):
        return str(x)


def run_h3_evaluation(
    registry: Registry,
    *,
    start: date,
    end: date,
    window_minutes: int = 30,
    max_lag_minutes: int = 60,
    out_dir: Path = Path("reports/eval"),
    data_dir: Path = Path("data/eval"),
) -> dict:
    con = registry.conn
    start_dt = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    end_dt = datetime(end.year, end.month, end.day, tzinfo=timezone.utc) + timedelta(days=1)
    if window_minutes <= 0 or max_lag_minutes < 0:
        raise ValueError("Invalid observation delay or reaction window")
    horizons = sorted({15, 30, 60, 180, 300, 900, window_minutes * 60})

    tz_by_station = {r["station_id"]: r["timezone"] for r in con.execute("SELECT station_id, timezone FROM stations")}

    def _tz(name: str | None):
        try:
            return ZoneInfo(name) if name else timezone.utc
        except Exception:  # noqa: BLE001
            return timezone.utc

    events_by_key: dict[tuple[str, str], str] = {}
    for r in con.execute(
        "SELECT event_id, station_id, end_at FROM events WHERE station_id IS NOT NULL AND end_at IS NOT NULL"
    ):
        e = _dt(r["end_at"])
        if e is None:
            continue
        day = e.date().isoformat()  # дата события Polymarket = endDate (UTC)
        events_by_key[(r["station_id"], day)] = r["event_id"]

    fresh: list[dict] = []
    for r in con.execute(
        "SELECT station_id, observed_at, first_seen_at, value, unit FROM observations "
        "WHERE first_seen_at IS NOT NULL AND variable = 'temperature_2m' ORDER BY observed_at"
    ):
        t = _dt(r["observed_at"])
        f = _dt(r["first_seen_at"])
        if t is None or f is None or not (start_dt <= t < end_dt):
            continue
        lag = (f - t).total_seconds() / 60.0
        if lag < 0 or lag > max_lag_minutes:
            continue
        fresh.append({
            "station_id": r["station_id"], "observed_at": t, "first_seen_at": f,
            "lag_min": round(lag, 1), "value": r["value"],
        })

    books = {}
    for r in con.execute(
        "SELECT event_id,outcome_id,fetched_at,best_bid,best_ask FROM market_snapshots "
        "WHERE side='YES' AND fetched_at BETWEEN ? AND ? ORDER BY fetched_at",
        ((start_dt - timedelta(seconds=max(horizons)+900)).strftime("%Y-%m-%dT%H:%M:%SZ"),
         (end_dt + timedelta(minutes=max_lag_minutes, seconds=max(horizons))).strftime("%Y-%m-%dT%H:%M:%SZ")),
    ):
        t = _dt(r["fetched_at"])
        m = _mid(r["best_bid"], r["best_ask"])
        if t is not None and m is not None:
            books.setdefault(r["event_id"], {}).setdefault(t, {})[r["outcome_id"]] = m

    expected = {r["event_id"]: r["n"] for r in con.execute(
        "SELECT event_id, count(*) AS n FROM outcomes GROUP BY event_id"
    )}

    def view(event_id, moment, seconds):
        for ts, vec in reversed(books.get(event_id, {}).items()):
            if ts > moment:
                continue
            if (moment - ts).total_seconds() > min(seconds, 900):
                break
            total = sum(vec.values())
            if len(vec) == expected.get(event_id) and total > 0:
                return {k: v / total for k, v in vec.items()}, ts
        return {}, None

    rows: list[dict] = []
    for o in fresh:
        local_day = o["observed_at"].astimezone(_tz(tz_by_station.get(o["station_id"]))).date().isoformat()
        event_id = events_by_key.get((o["station_id"], local_day))
        anchor = o["first_seen_at"]
        windows = {}
        for seconds in horizons:
            delta = timedelta(seconds=seconds)
            before, tb = view(event_id, anchor, seconds)
            after, ta = view(event_id, anchor + delta, seconds)
            ctrl, tc = view(event_id, anchor - delta, seconds)
            d = tvd(before, after) if tb and ta and ta > anchor and before.keys() == after.keys() else None
            c = tvd(ctrl, before) if tc and tb and tb > anchor-delta and ctrl.keys() == before.keys() else None
            windows[str(seconds)] = {
                "after": d, "control": c, "n": len(before),
                "timestamps": [t.isoformat() if t else None for t in (tc, tb, ta)],
            }
        selected = windows[str(window_minutes * 60)]
        d, c = selected["after"], selected["control"]
        rows.append({
            "station_id": o["station_id"],
            "observed_at": o["observed_at"].isoformat(),
            "first_seen_at": o["first_seen_at"].isoformat(),
            "lag_min": o["lag_min"],
            "value": o["value"],
            "event_id": event_id,
            "n_outcomes": selected["n"], "windows": windows,
            "tvd_after": None if d is None else round(d, 4),
            "tvd_control": None if c is None else round(c, 4),
        })

    with_reaction = [r for r in rows if r["tvd_after"] is not None]
    pairs = [(r["tvd_after"], r["tvd_control"]) for r in with_reaction if r["tvd_control"] is not None]
    per_station = []
    for sid in sorted({r["station_id"] for r in rows}):
        sub = [r for r in rows if r["station_id"] == sid]
        sub_r = [r for r in sub if r["tvd_after"] is not None]
        paired = [r for r in sub_r if r["tvd_control"] is not None]
        per_station.append({
            "station_id": sid,
            "n_fresh": len(sub),
            "n_matched": sum(1 for r in sub if r["event_id"]),
            "n_reaction": len(sub_r), "n_pairs": len(paired),
            "tvd_after": _agg([r["tvd_after"] for r in paired]),
            "tvd_control": _agg([r["tvd_control"] for r in paired]),
        })

    by_window = {}
    for seconds in horizons:
        samples = [r["windows"][str(seconds)] for r in rows]
        matched = [x for x in samples if x["after"] is not None and x["control"] is not None]
        by_window[str(seconds)] = {
            "n": len(matched), "after": _agg([x["after"] for x in matched]),
            "control": _agg([x["control"] for x in matched]),
            "wins": sum(x["after"] > x["control"] for x in matched),
        }
    summary = {
        "paired_windows_seconds": by_window,
        "n_fresh_observations": len(fresh),
        "n_matched_events": sum(1 for r in rows if r["event_id"]),
        "n_with_reaction": len(with_reaction),
        "tvd_after": _agg([a for a, _ in pairs]),
        "tvd_control": _agg([c for _, c in pairs]),
        "share_after_gt_control": round(sum(1 for a, c in pairs if a > c) / len(pairs), 3) if pairs else None,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "h3.json").write_text(
        json.dumps({"params": {"start": start.isoformat(), "end": end.isoformat(),
                               "window_minutes": window_minutes, "max_lag_minutes": max_lag_minutes},
                    "summary": summary, "stations": per_station, "rows": rows},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "# H3 — реакция цен на новые наблюдения METAR (предварительный отчёт)",
        "",
        f"- Период (время наблюдений, UTC): {start.isoformat()} — {end.isoformat()}",
        f"- Окно реакции: {window_minutes} мин; допустимая задержка появления наблюдения в системе: {max_lag_minutes} мин",
        f"- Свежих наблюдений: {summary['n_fresh_observations']}; сопоставлено с событием: {summary['n_matched_events']}; с доступным снимком после получения данных: {summary['n_with_reaction']}",
        "",
        "## Реакция цен (TVD между ценами YES-исходов до и после получения данных)",
        "",
        "| Метрика | n | Среднее | Медиана |",
        "|---|---:|---:|---:|",
    ]
    for label, key in (("После получения", "tvd_after"), ("Контроль до получения", "tvd_control")):
        st = summary[key]
        if st:
            lines.append(f"| {label} | {st['n']} | {_fmt(st['mean'])} | {_fmt(st['median'])} |")
        else:
            lines.append(f"| {label} | 0 | — | — |")
    if not pairs:
        lines.append("\nНет полных пар для основного окна. Сделать вывод о запаздывании рынка нельзя.")
    if summary["share_after_gt_control"] is not None:
        lines.append("")
        lines.append(f"Доля случаев, где TVD после получения данных выше контроля: {str(summary['share_after_gt_control']).replace('.', ',')}")
    lines += ["", "## Парные окна от first_seen_at", "",
              "| Секунды | Пар | Среднее после | Среднее до | После выше |", "|---:|---:|---:|---:|---:|"]
    for sec, stats in by_window.items():
        a = (stats["after"] or {}).get("mean")
        c = (stats["control"] or {}).get("mean")
        lines.append(f"| {sec} | {stats['n']} | {_fmt(a)} | {_fmt(c)} | {stats['wins']} |")
    lines += ["", "## По станциям", "", "| Станция | Свежих | Сопоставлено | Пар | TVD после | TVD контроль |", "|---|---:|---:|---:|---:|---:|"]
    for s in per_station:
        after_m = s["tvd_after"]["mean"] if s["tvd_after"] else None
        ctrl_m = s["tvd_control"]["mean"] if s["tvd_control"] else None
        lines.append(f"| {s['station_id']} | {s['n_fresh']} | {s['n_matched']} | {s['n_pairs']} | {_fmt(after_m)} | {_fmt(ctrl_m)} |")
    lines += [
        "",
        "## Ограничения",
        "",
        "- Данные теневого режима: снимки стаканов и свежие наблюдения есть только с 2026-12-23, выборка маленькая — выводы предварительные.",
        "- Сравнение с вероятностями модели на момент каждого наблюдения в v0 не считается: нужны синхронные оценки модели; это следующий шаг после накопления данных.",
        "- Отсчёт от получения METAR. Полные снимки YES нормированы, при односторонней книге используется доступная цена. Возраст снимка не больше окна и 15 минут.",
        "- Старые снимки помечены временем начала задания. Короткие окна без пар не интерпретируются. Это оценка движения цен, без проверки исполнения.",
        "",
        f"Исходные данные: `data/eval/h3.json`",
    ]
    (out_dir / "h3.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"summary": summary, "stations": per_station}
