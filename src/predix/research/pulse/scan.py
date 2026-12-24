"""Обзор рынков Market Pulse: поиск эпизодов по всем событиям/исходам БД.

Только чтение (SQLite URI mode=ro). Использует тот же детектор и валидацию,
что и основной прогон, чтобы ответить на вопрос «на каких рынках и при каких
порогах вообще появляются эпизоды».

Запуск:
    python -m predix.research.pulse.scan --db data/predix.db [--threshold-pp 10]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import (
    DEFAULT_THRESHOLD_PP,
    DEFAULT_WINDOW_MINUTES,
    dedupe_snapshots,
    detect_episodes,
    validate_snapshots,
)


def max_window_move_pp(valid, window_minutes: int = DEFAULT_WINDOW_MINUTES) -> float:
    """Максимальное |Δmid| (п.п.) между снимками в пределах окна minutes."""
    rows = sorted(valid, key=lambda s: s.fetched_at)
    best = 0.0
    for i in range(len(rows)):
        for j in range(i):
            span = (rows[i].fetched_at - rows[j].fetched_at).total_seconds() / 60.0
            if 0 < span <= window_minutes:
                move = abs(rows[i].mid - rows[j].mid) * 100.0
                if move > best:
                    best = move
    return best


def scan_markets(
    con,
    *,
    threshold_pp: float = DEFAULT_THRESHOLD_PP,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    event_id: str | None = None,
) -> list[dict]:
    """Пройти по всем событиям/исходам с YES-снимками и посчитать эпизоды.

    Возвращает строки {event_id, outcome_id, n_valid, n_invalid, n_duplicates,
    n_gaps, n_episodes, max_move_pp}, отсортированные по числу эпизодов и
    максимуму движения. Ничего не пишет в БД.
    """
    from .db import list_events, list_outcomes, load_outcome_rows

    events = list_events(con)
    if event_id:
        events = [(eid, n) for eid, n in events if eid == event_id]
    out: list[dict] = []
    for eid, _n in events:
        for oid, _cnt in list_outcomes(con, eid):
            rows = load_outcome_rows(con, eid, oid)
            valid, invalid = validate_snapshots(rows)
            deduped, dups = dedupe_snapshots(valid)
            if len(deduped) < 2:
                continue
            res = detect_episodes(
                deduped, event_id=eid, outcome_id=oid,
                threshold_pp=threshold_pp, window_minutes=window_minutes,
            )
            out.append({
                "event_id": eid,
                "outcome_id": oid,
                "n_valid": len(deduped),
                "n_invalid": len(invalid),
                "n_duplicates": len(dups),
                "n_gaps": res.n_gaps,
                "n_episodes": len(res.episodes),
                "max_move_pp": round(max_window_move_pp(deduped, window_minutes), 2),
            })
    out.sort(key=lambda r: (-r["n_episodes"], -r["max_move_pp"], r["event_id"], r["outcome_id"]))
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Market Pulse — обзор рынков: эпизоды по всем событиям/исходам (только чтение).",
    )
    parser.add_argument("--db", required=True, help="SQLite БД для чтения (mode=ro)")
    parser.add_argument("--threshold-pp", type=float, default=DEFAULT_THRESHOLD_PP,
                        help="порог изменения mid в п.п. (по умолчанию 10.0)")
    parser.add_argument("--window-minutes", type=int, default=DEFAULT_WINDOW_MINUTES,
                        help="окно сравнения в минутах (по умолчанию 15)")
    parser.add_argument("--event", default=None, help="ограничить одним event_id")
    parser.add_argument("--top", type=int, default=20, help="сколько строк показать (по умолчанию 20)")
    parser.add_argument("--out", default=None, help="JSON-файл для полного результата (необязательно)")
    args = parser.parse_args(argv)

    from .db import open_db

    con = open_db(args.db)
    try:
        rows = scan_markets(
            con,
            threshold_pp=args.threshold_pp,
            window_minutes=args.window_minutes,
            event_id=args.event,
        )
    except FileNotFoundError as exc:
        print(f"Отказ: {exc}")
        return 2
    finally:
        con.close()

    with_eps = [r for r in rows if r["n_episodes"] > 0]
    print(f"Market Pulse — обзор рынков (порог {args.threshold_pp:.1f} п.п. за {args.window_minutes} мин)")
    print(f"рынков (событие/исход) с ≥2 валидными снимками: {len(rows)}; с эпизодами: {len(with_eps)}")
    print()
    for r in rows[:max(0, args.top)]:
        print(
            f"  {r['event_id']} / {r['outcome_id']}: valid={r['n_valid']} eps={r['n_episodes']} "
            f"maxΔ={r['max_move_pp']:+.2f} п.п. gaps={r['n_gaps']} invalid={r['n_invalid']} dup={r['n_duplicates']}"
        )
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "threshold_pp": args.threshold_pp,
            "window_minutes": args.window_minutes,
            "n_markets": len(rows),
            "n_markets_with_episodes": len(with_eps),
            "markets": rows,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print()
        print(f"Файл обзора: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
