"""Market Pulse — CLI демонстрационного и реального прогона.

Без аргументов — демонстрационный прогон на синтетических данных (явно помечен).
--db data/predix.db — реальный прогон по рынку, только чтение.

Зависит от репозитория в cwd; для запуска из корня достаточно
`.\\.venv\\Scripts\\python.exe -m predix.research.pulse`.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .core import (
    DEFAULT_HORIZON_MAX_AGE_MINUTES,
    DEFAULT_HORIZONS_MINUTES,
    DEFAULT_MAX_GAP_MINUTES,
    DEFAULT_MERGE_GAP_MINUTES,
    DEFAULT_THRESHOLD_PP,
    DEFAULT_WINDOW_MINUTES,
    control_comparison,
    dedupe_snapshots,
    detect_episodes,
    horizon_coverage,
    liquidity_bucket,
    segment_episodes,
    settlement_bucket,
    validate_snapshots,
)
from .execution import DEFAULT_ENTRY_NOTIONAL_USD, execute_episode, execute_episode_limit

EXEC_HORIZONS_FOR_CSV = (15, 30)
EXEC_FIELDS = []
for _h in EXEC_HORIZONS_FOR_CSV:
    EXEC_FIELDS += [
        f"exec_{_h}_status",
        f"exec_{_h}_entry_avg_price",
        f"exec_{_h}_exit_avg_price",
        f"exec_{_h}_entry_slippage_pp",
        f"exec_{_h}_exit_slippage_pp",
        f"exec_{_h}_commission_usd",
        f"exec_{_h}_net_pp",
        f"exec_{_h}_net_usd",
        f"exec_{_h}_partial",
    ]

CSV_FIELDS = [
    "episode_id", "direction", "start_time", "detection_time", "end_time",
    "before_mid", "detection_mid", "peak_mid", "delta_pp", "extent_pp",
    "spread_before_pp", "spread_after_pp", "bid_at_detection", "ask_at_detection",
    "depth_at_detection", "cost_entry_pp",
    "horizon_15_mid", "horizon_15_delta_pp", "horizon_15_net_pp", "horizon_15_reason",
    "horizon_30_mid", "horizon_30_delta_pp", "horizon_30_net_pp", "horizon_30_reason",
    "control_n_controls", "control_median_15_pp", "control_median_30_pp",
    "control_median_15_net_pp", "control_median_30_net_pp",
    "control_verdict", "liquidity_bucket", "settlement_bucket",
    "snapshot_id_start", "snapshot_id_detection", "snapshot_id_end",
] + EXEC_FIELDS


def _parse_horizons(text):
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        out.append(int(part))
    if not out:
        raise argparse.ArgumentTypeError("horizons empty")
    return tuple(out)


def _parse_hhmm(text):
    """Опциональное ограничение периода: --from / --to в формате YYYY-MM-DDTHH:MMZ."""
    from .core import parse_utc
    dt = parse_utc(text)
    if dt is None:
        raise argparse.ArgumentTypeError(f"bad datetime: {text!r}")
    return dt


def _exec_fields(episode_id, exec_by_ep):
    """Колонки модели исполнения для строки ленты (по горизонтам CSV)."""
    out = {}
    by_h = (exec_by_ep or {}).get(episode_id, {})
    for h in EXEC_HORIZONS_FOR_CSV:
        er = by_h.get(h)
        p = f"exec_{h}_"
        ok = er is not None and er.status == "ok"
        out[p + "status"] = er.status if er else "n/a"
        out[p + "entry_avg_price"] = "" if not ok or er.entry_avg_price is None else f"{er.entry_avg_price:.4f}"
        out[p + "exit_avg_price"] = "" if not ok or er.exit_avg_price is None else f"{er.exit_avg_price:.4f}"
        out[p + "entry_slippage_pp"] = "" if not ok or er.entry_slippage_pp is None else f"{er.entry_slippage_pp:+.2f}"
        out[p + "exit_slippage_pp"] = "" if not ok or er.exit_slippage_pp is None else f"{er.exit_slippage_pp:+.2f}"
        out[p + "commission_usd"] = "" if not ok else f"{er.commission_usd_total:.3f}"
        out[p + "net_pp"] = "" if not ok or er.net_pp is None else f"{er.net_pp:+.2f}"
        out[p + "net_usd"] = "" if not ok or er.net_pnl_usd is None else f"{er.net_pnl_usd:+.3f}"
        out[p + "partial"] = ("" if not ok else ("1" if er.partial else "0"))
    return out


def _render_feed_row(ep, event_end, exec_by_ep=None):
    h = {x.minutes: x for x in ep.horizons}
    r15 = h.get(15)
    r30 = h.get(30)
    if event_end is not None:
        hours = (event_end - ep.detection_time).total_seconds() / 3600.0
        sett = settlement_bucket(hours)
    else:
        sett = "unknown"
    row = {
        "episode_id": ep.episode_id,
        "direction": ep.direction,
        "start_time": ep.start_time.isoformat(),
        "detection_time": ep.detection_time.isoformat(),
        "end_time": ep.end_time.isoformat(),
        "before_mid": f"{ep.before_mid:.4f}",
        "detection_mid": f"{ep.detection_mid:.4f}",
        "peak_mid": f"{ep.peak_mid:.4f}",
        "delta_pp": f"{ep.delta_pp:+.2f}",
        "extent_pp": f"{ep.extent_pp:+.2f}",
        "spread_before_pp": f"{ep.spread_before_pp:.2f}",
        "spread_after_pp": f"{ep.spread_after_pp:.2f}",
        "bid_at_detection": f"{ep.bid_at_detection:.4f}",
        "ask_at_detection": f"{ep.ask_at_detection:.4f}",
        "depth_at_detection": f"{ep.depth_at_detection:.3f}",
        "cost_entry_pp": f"{ep.cost_entry_pp:+.2f}",
        "horizon_15_mid": "" if (not r15 or r15.mid is None) else f"{r15.mid:.4f}",
        "horizon_15_delta_pp": "" if (not r15 or r15.delta_pp is None) else f"{r15.delta_pp:+.2f}",
        "horizon_15_net_pp": "" if (not r15 or r15.net_pp is None) else f"{r15.net_pp:+.2f}",
        "horizon_15_reason": r15.reason if r15 else "",
        "horizon_30_mid": "" if (not r30 or r30.mid is None) else f"{r30.mid:.4f}",
        "horizon_30_delta_pp": "" if (not r30 or r30.delta_pp is None) else f"{r30.delta_pp:+.2f}",
        "horizon_30_net_pp": "" if (not r30 or r30.net_pp is None) else f"{r30.net_pp:+.2f}",
        "horizon_30_reason": r30.reason if r30 else "",
        "control_n_controls": ep.control.n_controls if ep.control else 0,
        "control_median_15_pp": "" if (not ep.control or ep.control.median_15_pp is None) else f"{ep.control.median_15_pp:+.2f}",
        "control_median_30_pp": "" if (not ep.control or ep.control.median_30_pp is None) else f"{ep.control.median_30_pp:+.2f}",
        "control_median_15_net_pp": "" if (not ep.control or ep.control.median_15_net_pp is None) else f"{ep.control.median_15_net_pp:+.2f}",
        "control_median_30_net_pp": "" if (not ep.control or ep.control.median_30_net_pp is None) else f"{ep.control.median_30_net_pp:+.2f}",
        "control_verdict": ep.control.verdict if ep.control else "",
        "liquidity_bucket": liquidity_bucket(ep.depth_at_detection),
        "settlement_bucket": sett,
        "snapshot_id_start": ep.snapshot_id_start or "",
        "snapshot_id_detection": ep.snapshot_id_detection or "",
        "snapshot_id_end": ep.snapshot_id_end or "",
    }
    row.update(_exec_fields(ep.episode_id, exec_by_ep))
    return row


def _write_csv(path, episodes, source, event_end, exec_by_ep=None):
    fields = CSV_FIELDS
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("# source: " + source + "\n")
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for ep in episodes:
            w.writerow(_render_feed_row(ep, event_end, exec_by_ep))


def run(args):
    source = "demo"
    station_tz = None
    db_path = Path(args.db) if args.db else None
    if db_path is None:
        source = "demo"
        from .demo import build_demo_rows, demo_event
        event_id, outcome_id, station_id, event_end = demo_event()
        station_tz = None
        rows = build_demo_rows()
        # Демо: у нас нет других исходов → контроль всегда без пар; книги/сделок нет → no_book/no_fill.
        outcomes = {}
        fees = None
        trades = []
    else:
        source = "db"
        from .db import (
            list_events, list_outcomes, load_market, load_outcome_fees,
            load_trades, open_db, pick_active_outcome,
        )
        try:
            con = open_db(db_path)
        except FileNotFoundError as exc:
            print(f"Отказ: {exc}")
            print("Используйте --db data/predix.db для реального прогона или запустите без аргументов для демонстрации.")
            return 2
        try:
            from zoneinfo import ZoneInfo

            # Автовыбор события — оно с наибольшим числом YES-снимков, если не задано
            events = list_events(con)
            if args.event:
                known = {eid for eid, _ in events}
                if args.event not in known:
                    print(f"Отказ: событие {args.event!r} не найдено в снимках (доступно {len(known)} событий).")
                    print("Укажите --event с реально существующим идентификатором.")
                    return 2
                event_id = args.event
            else:
                if not events:
                    print("Отказ: нет снимков YES в БД.")
                    return 2
                event_id = events[0][0]

            outcomes = list_outcomes(con, event_id)
            if not outcomes:
                print(f"Отказ: нет исходов со снимками YES в событии {event_id}.")
                return 2

            if args.outcome:
                known = {oid for oid, _ in outcomes}
                if args.outcome not in known:
                    print(f"Отказ: исход {args.outcome!r} не найден в событии {event_id} (доступно: {sorted(known)}).")
                    return 2
                outcome_id = args.outcome
            else:
                active = pick_active_outcome(con, event_id, args.window_minutes)
                if active is None:
                    print("Отказ: в событии нет валидных исходов для выбора.")
                    return 2
                outcome_id = active

            loaded = load_market(con, event_id, outcome_id)
            rows = loaded.rows
            outcomes_map = loaded.outcomes
            outcomes = outcomes_map
            station_id = loaded.station_id
            event_end = loaded.event_end_at
            fees = load_outcome_fees(con, event_id, outcome_id)
            trades = load_trades(con, event_id, outcome_id) if args.order_type == "limit" else []
            if station_id:
                cur = con.execute("SELECT timezone FROM stations WHERE station_id=?", (station_id,)).fetchone()
                if cur:
                    try:
                        station_tz = ZoneInfo(str(cur[0]))
                    except Exception:
                        station_tz = None
        finally:
            con.close()

    # --- детектор ---------------------------------------------------------
    valid_rows, invalid_issues = validate_snapshots(rows)
    deduped, dup_issues = dedupe_snapshots(valid_rows)
    if args.from_dt:
        deduped = [s for s in deduped if s.fetched_at >= args.from_dt]
    if args.to_dt:
        deduped = [s for s in deduped if s.fetched_at <= args.to_dt]

    result = detect_episodes(
        deduped,
        event_id=event_id,
        outcome_id=outcome_id,
        threshold_pp=args.threshold_pp,
        window_minutes=args.window_minutes,
        merge_gap_minutes=args.merge_gap_minutes,
        max_gap_minutes=args.max_gap_minutes,
        horizons_minutes=args.horizons,
        horizon_max_age_minutes=args.horizon_max_age_minutes,
    )

    # контрольные периоды — только после детекции
    for ep in result.episodes:
        ep.control = control_comparison(
            ep, outcomes,
            station_tz=station_tz,
            horizons_minutes=args.horizons,
            max_gap_minutes=args.max_gap_minutes,
            max_age_minutes=args.horizon_max_age_minutes,
        )

    coverage = horizon_coverage(
        deduped, horizons_minutes=args.horizons,
        max_age_minutes=args.horizon_max_age_minutes,
        max_gap_minutes=args.max_gap_minutes,
    )
    segments = segment_episodes(result.episodes, event_end)

    # модель исполнения — только после детекции и только по книгам/сделкам снимков
    exec_by_ep: dict[str, dict[int, object]] = {}
    if not getattr(args, "no_execution", False):
        fee_enabled = bool(fees.get("fees_enabled")) if fees else False
        fee_rate = fees.get("fee_rate") if fees else 0.0
        fee_taker_only = bool(fees.get("fee_taker_only", True)) if fees else True
        for ep in result.episodes:
            if getattr(args, "order_type", "market") == "limit":
                results = execute_episode_limit(
                    ep, deduped, trades,
                    entry_notional_usd=args.entry_notional_usd,
                    fee_rate=fee_rate,
                    fees_enabled=fee_enabled,
                    fee_taker_only=fee_taker_only,
                    queue_ahead_shares=getattr(args, "queue_ahead", 0.0),
                    max_age_minutes=args.horizon_max_age_minutes,
                    max_gap_minutes=args.max_gap_minutes,
                    entry_at=getattr(args, "entry_at", "detection"),
                )
            else:
                results = execute_episode(
                    ep, deduped,
                    entry_notional_usd=args.entry_notional_usd,
                    fee_rate=fee_rate,
                    fees_enabled=fee_enabled,
                    max_age_minutes=args.horizon_max_age_minutes,
                    max_gap_minutes=args.max_gap_minutes,
                    entry_at=getattr(args, "entry_at", "detection"),
                )
            exec_by_ep[ep.episode_id] = {r.horizon_minutes: r for r in results}

    # --- отчёт -----------------------------------------------------------
    n_issues = len(invalid_issues) + len(dup_issues) + len(result.issues)
    n_invalid = len(invalid_issues)
    n_duplicates = len(dup_issues)
    n_gaps = result.n_gaps

    header = "ДЕМОНСТРАЦИЯ (синтетические данные — не наблюдения)" if source == "demo" else f"РЕАЛЬНЫЕ ДАННЫЕ (чтение {db_path})"
    print("=" * 72)
    print(f"Market Pulse — {header}")
    print("=" * 72)
    print(f"событие:     {event_id}")
    print(f"исход:       {outcome_id}")
    print(f"станция:     {station_id or '—'}")
    if event_end:
        print(f"конец события: {event_end.isoformat()}")
    print(f"порог:       {args.threshold_pp:.1f} п.п. за {args.window_minutes} мин "
          f"(merge ≤ {args.merge_gap_minutes:.0f} мин; разрыв > {args.max_gap_minutes:.0f} мин; "
          f"горизонты {args.horizons} мин, макс. возраст снимка {args.horizon_max_age_minutes:.0f} мин)")
    print(f"снимков:     {len(rows)} → валидных {len(deduped)}; invalid: {n_invalid}, дубликаты: {n_duplicates}, разрывы: {n_gaps}")
    print()
    if not result.episodes:
        print("Эпизоды не найдены: ряд середин не достиг порога за окно (или ряда слишком мало).")
        print("Это не означает «нет движения» — делайте вывод только после дополнительных проверок.")
    for ep in result.episodes:
        h15 = next((h for h in ep.horizons if h.minutes == 15), None)
        h30 = next((h for h in ep.horizons if h.minutes == 30), None)
        print(f"[{ep.episode_id}] {'↑ вверх' if ep.direction == 'up' else '↓ вниз'} "
              f"start={ep.start_time.isoformat()} detection={ep.detection_time.isoformat()} end={ep.end_time.isoformat()}")
        print(f"  before_mid={ep.before_mid:.3f}  detection_mid={ep.detection_mid:.3f}  peak={ep.peak_mid:.3f}"
              f"  Δ_detection={ep.delta_pp:+.1f} п.п.  extent={ep.extent_pp:+.1f} п.п.")
        print(f"  bid={ep.bid_at_detection:.3f}  ask={ep.ask_at_detection:.3f}  depth={ep.depth_at_detection:.1f}"
              f"  spread_before={ep.spread_before_pp:.2f} п.п.  spread_after={ep.spread_after_pp:.2f} п.п."
              f"  entry_cost={ep.cost_entry_pp:.2f} п.п.")
        if h15:
            print(f"  +15 мин: mid={h15.mid if h15.mid is not None else '—'}  Δ={h15.delta_pp:+.1f} п.п.  net={h15.net_pp:+.1f} п.п.  reason={h15.reason}"
                  if h15.mid is not None and h15.delta_pp is not None
                  else f"  +15 мин: недоступно ({h15.reason})")
        if h30:
            print(f"  +30 мин: mid={h30.mid if h30.mid is not None else '—'}  Δ={h30.delta_pp:+.1f} п.п.  net={h30.net_pp:+.1f} п.п.  reason={h30.reason}"
                  if h30.mid is not None and h30.delta_pp is not None
                  else f"  +30 мин: недоступно ({h30.reason})")
        if ep.control:
            if ep.control.verdict == "no_control_pairs":
                print("  контроль: нет контрольных пар → вывод о преимуществе НЕ делается")
            else:
                med15 = ep.control.median_15_pp
                med30 = ep.control.median_30_pp
                net15 = ep.control.median_15_net_pp
                net30 = ep.control.median_30_net_pp
                print(f"  контроль: n={ep.control.n_controls}, median Δ+15={med15 if med15 is not None else '—'} п.п., "
                      f" median Δ+30={med30 if med30 is not None else '—'} п.п., net+15={net15 if net15 is not None else '—'} п.п., net+30={net30 if net30 is not None else '—'} п.п.  verdict={ep.control.verdict}")
        for er in exec_by_ep.get(ep.episode_id, {}).values():
            if er.status != "ok":
                print(f"  исполнение +{er.horizon_minutes} мин: не рассчитано ({er.status})")
                continue
            part = "  ЧАСТИЧНО" if er.partial else ""
            print(
                f"  исполнение +{er.horizon_minutes} мин: {er.entry_side} avg={er.entry_avg_price:.4f} "
                f"(лучшая {er.entry_best_price:.3f}, slippage {er.entry_slippage_pp:+.2f} п.п.), "
                f"{er.exit_side} avg={er.exit_avg_price:.4f} (лучшая {er.exit_best_price:.3f}, "
                f"slippage {er.exit_slippage_pp:+.2f} п.п.), комиссия {er.commission_usd_total:.3f} $, "
                f"gross={er.gross_pnl_usd:+.3f} $, net={er.net_pnl_usd:+.3f} $ ({er.net_pp:+.2f} п.п.){part}"
            )
        print()

    # --- покрытие и сегментация (после детекции) -------------------------
    print("--- покрытие двусторонних котировок ------------------------------")
    for cov in coverage:
        print(f"  +{cov.horizon_minutes} мин: {cov.n_available}/{cov.n_slots} ({cov.fraction * 100:.0f}%) доступных окон")
    print()
    print("--- сегментация эпизодов ----------------------------------------")
    if not segments:
        print("  (нет эпизодов — сегментация порождает пустоту)")
    for seg in segments:
        h15 = f"{seg.mean_horizon_15_delta_pp:+.1f}" if seg.mean_horizon_15_delta_pp is not None else "—"
        net15 = f"{seg.mean_net_15_pp:+.1f}" if seg.mean_net_15_pp is not None else "—"
        print(f"  dir={seg.direction} liq={seg.liquidity} settlement={seg.settlement_bucket}"
              f"  n={seg.n}  mean Δ={seg.mean_delta_pp:+.1f} п.п.  mean extent={seg.mean_extent_pp:+.1f} п.п."
              f"  mean +15={h15} п.п.  mean net+15={net15} п.п.")
    print()

    if result.episodes:
        print("--- проблемы ряда (первые 5) ----------------------------")
        shown = 0
        for issue in invalid_issues + dup_issues + result.issues:
            if shown >= 5:
                print(f"  … и ещё {n_issues - 5} проблем")
                break
            print(f"  [{issue.kind}] {issue.detail}")
            shown += 1

    # --- файлы -----------------------------------------------------------
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / ("demo-feed.csv" if source == "demo" else "feed.csv")
    _write_csv(csv_path, result.episodes, source, event_end, exec_by_ep)

    summary = {
        "source": source,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "db_path": str(db_path) if source == "db" else None,
        "event_id": event_id,
        "outcome_id": outcome_id,
        "station_id": station_id,
        "event_end_at": event_end.isoformat() if event_end else None,
        "params": {
            "threshold_pp": args.threshold_pp,
            "window_minutes": args.window_minutes,
            "merge_gap_minutes": args.merge_gap_minutes,
            "max_gap_minutes": args.max_gap_minutes,
            "horizons_minutes": list(args.horizons),
            "horizon_max_age_minutes": args.horizon_max_age_minutes,
            "from_dt": args.from_dt.isoformat() if args.from_dt else None,
            "to_dt": args.to_dt.isoformat() if args.to_dt else None,
        },
        "counts": {
            "rows_in": len(rows),
            "valid": len(deduped),
            "invalid": n_invalid,
            "duplicates": n_duplicates,
            "gaps": n_gaps,
            "episodes": len(result.episodes),
        },
        "coverage": [
            {"horizon_minutes": c.horizon_minutes, "n_slots": c.n_slots,
             "n_available": c.n_available, "fraction": round(c.fraction, 3)}
            for c in coverage
        ],
        "segments": [
            {"direction": s.direction, "liquidity": s.liquidity,
             "settlement_bucket": s.settlement_bucket, "n": s.n,
             "mean_delta_pp": round(s.mean_delta_pp, 2) if s.mean_delta_pp is not None else None,
             "mean_extent_pp": round(s.mean_extent_pp, 2) if s.mean_extent_pp is not None else None,
             "mean_horizon_15_delta_pp": round(s.mean_horizon_15_delta_pp, 2) if s.mean_horizon_15_delta_pp is not None else None,
             "mean_horizon_30_delta_pp": round(s.mean_horizon_30_delta_pp, 2) if s.mean_horizon_30_delta_pp is not None else None,
             "mean_net_15_pp": round(s.mean_net_15_pp, 2) if s.mean_net_15_pp is not None else None}
            for s in segments
        ],
        "issues": [
            {"kind": i.kind, "time": i.time.isoformat() if i.time else None, "detail": i.detail}
            for i in (invalid_issues + dup_issues + result.issues)
        ],
        "execution": {
            "enabled": not getattr(args, "no_execution", False),
            "model": "market/taker по книге снимка; вход на детекции, выход на горизонте; taker-комиссия fee_rate из outcomes; проскальзывание = avg vs лучшая котировка"
                     if getattr(args, "order_type", "market") == "market" else
                     "limit/мейкер: пассивный лимит на лучшей котировке детекции, заливка по сделкам market_trades с моделью очереди; выход рыночный на горизонте",
            "order_type": getattr(args, "order_type", "market"),
            "entry_at": getattr(args, "entry_at", "detection"),
            "queue_ahead_shares": getattr(args, "queue_ahead", 0.0),
            "entry_notional_usd": args.entry_notional_usd,
            "fee_source": "outcomes" if fees else "none",
            "fees_enabled": bool(fees.get("fees_enabled")) if fees else False,
            "fee_rate": fees.get("fee_rate") if fees else None,
            "fee_taker_only": bool(fees.get("fee_taker_only", True)) if fees else None,
            "results": [
                {
                    "episode_id": er.episode_id,
                    "horizon_minutes": er.horizon_minutes,
                    "status": er.status,
                    "direction": er.direction,
                    "entry_side": er.entry_side,
                    "exit_side": er.exit_side,
                    "order_type": er.order_type,
                    "entry_at": er.entry_at,
                    "entry_limit_price": er.entry_limit_price,
                    "eligible_volume_shares": None if er.eligible_volume_shares is None else round(er.eligible_volume_shares, 4),
                    "entry_shares": round(er.entry_shares, 4),
                    "exit_shares": round(er.exit_shares, 4),
                    "entry_best_price": er.entry_best_price,
                    "entry_avg_price": None if er.entry_avg_price is None else round(er.entry_avg_price, 5),
                    "exit_best_price": er.exit_best_price,
                    "exit_avg_price": None if er.exit_avg_price is None else round(er.exit_avg_price, 5),
                    "entry_slippage_pp": None if er.entry_slippage_pp is None else round(er.entry_slippage_pp, 2),
                    "exit_slippage_pp": None if er.exit_slippage_pp is None else round(er.exit_slippage_pp, 2),
                    "entry_commission_usd": round(er.entry_commission_usd, 4),
                    "exit_commission_usd": round(er.exit_commission_usd, 4),
                    "gross_pp": None if er.gross_pp is None else round(er.gross_pp, 2),
                    "net_pp": None if er.net_pp is None else round(er.net_pp, 2),
                    "gross_pnl_usd": None if er.gross_pnl_usd is None else round(er.gross_pnl_usd, 3),
                    "net_pnl_usd": None if er.net_pnl_usd is None else round(er.net_pnl_usd, 3),
                    "partial": er.partial,
                }
                for ep in result.episodes
                for er in exec_by_ep.get(ep.episode_id, {}).values()
            ],
        },
        "feed_file": csv_path.name,
        "episodes": [
            {
                "episode_id": ep.episode_id,
                "direction": ep.direction,
                "start_time": ep.start_time.isoformat(),
                "detection_time": ep.detection_time.isoformat(),
                "end_time": ep.end_time.isoformat(),
                "delta_pp": round(ep.delta_pp, 2),
                "extent_pp": round(ep.extent_pp, 2),
                "control_verdict": ep.control.verdict if ep.control else None,
            }
            for ep in result.episodes
        ],
    }
    summary_path = out_dir / ("demo-summary.json" if source == "demo" else "summary.json")
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print()
    print(f"Файл ленты: {csv_path}")
    print(f"Файл итогов: {summary_path}")
    print()
    if source == "demo":
        print("ДЕМОНСТРАЦИЯ. Синтетические данные; реальные домены и наблюдения сюда не входят.")
    else:
        print("Реальный прогон по снимкам YES (чтение, без записи). Выводы — в отчёте, без выводов о преимуществе.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Market Pulse — детектор ценовых эпизодов (исследовательский модуль, источник 02).",
    )
    parser.add_argument("--db", default=None, help="SQLite БД для чтения (mode=ro). Без неё — демонстрационный прогон.")
    parser.add_argument("--event", default=None, help="event_id (например polymarket:1600771). По умолчанию — событие с наибольшим числом YES-снимков.")
    parser.add_argument("--outcome", default=None, help="outcome_id. По умолчанию — исход события с наибольшим числом YES-снимков.")
    parser.add_argument("--threshold-pp", type=float, default=DEFAULT_THRESHOLD_PP,
                        help="порог изменения mid в процентных пунктах (по умолчанию 10.0)")
    parser.add_argument("--window-minutes", type=int, default=DEFAULT_WINDOW_MINUTES,
                        help="окно сравнения в минутах (по умолчанию 15)")
    parser.add_argument("--merge-gap-minutes", type=float, default=DEFAULT_MERGE_GAP_MINUTES,
                        help="максимум времени между срабатываниями одного всплеска (по умолчанию 15)")
    parser.add_argument("--max-gap-minutes", type=float, default=DEFAULT_MAX_GAP_MINUTES,
                        help="максимум промежутка между снимками, иначе ряд прерывается (по умолчанию 15)")
    parser.add_argument("--horizons", type=_parse_horizons, default=DEFAULT_HORIZONS_MINUTES,
                        help="через какие минуты после детекции смотреть изменение (по умолчанию 15,30)")
    parser.add_argument("--horizon-max-age-minutes", type=float, default=DEFAULT_HORIZON_MAX_AGE_MINUTES,
                        help="максимум возраста снимка для горизонта в минутах (по умолчанию 15)")
    parser.add_argument("--entry-notional-usd", type=float, default=DEFAULT_ENTRY_NOTIONAL_USD,
                        help="ориентировочный размер входа модели исполнения в $ (по умолчанию 20.0)")
    parser.add_argument("--order-type", choices=("market", "limit"), default="market",
                        help="модель исполнения входа: market (taker по книге) или limit (пассивный лимит + очередь по сделкам)")
    parser.add_argument("--entry-at", choices=("detection", "start"), default="detection",
                        help="момент входа: detection (по умолчанию) или start (старт всплеска, ретроспективно)")
    parser.add_argument("--queue-ahead", type=float, default=0.0,
                        help="объём впереди в очереди для limit-модели, акций (по умолчанию 0)")
    parser.add_argument("--no-execution", action="store_true", help="не рассчитывать модель исполнения (только детектор)")
    parser.add_argument("--from", dest="from_dt", type=_parse_hhmm, default=None, help="начало периода (YYYY-MM-DDTHH:MMZ)")
    parser.add_argument("--to", dest="to_dt", type=_parse_hhmm, default=None, help="конец периода (YYYY-MM-DDTHH:MMZ)")
    parser.add_argument("--out", default="reports/research/pulse", help="каталог для файлов ленты и итогов (по умолчанию reports/research/pulse)")
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
