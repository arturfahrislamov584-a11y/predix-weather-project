"""Контрольные сравнения Market Pulse между событиями и датами.

Дополняет внутрисобытийный контроль (`core.control_comparison`: другие исходы
того же события) контролем по другим событиям/датам: окна [t, t+15] и [t, t+30]
на других рынках (событие/исход) с тем же локальным часом станции (по умолчанию)
и без пересечения эпизода. Считает распределение контрольных Δmid и net, ранг
эпизода в этом распределении и явный агрегированный вердикт.

CLI (только чтение БД):
    python -m predix.research.pulse.controls --db data/predix.db
    python -m predix.research.pulse.controls --db data/predix.db --event polymarket:1600771 --outcome 7980106
    python -m predix.research.pulse.controls --db data/predix.db --all-markets

Синтетика в тестах; числа в отчёте — из фактических прогонов.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .core import (
    DEFAULT_HORIZON_MAX_AGE_MINUTES,
    DEFAULT_HORIZONS_MINUTES,
    DEFAULT_MAX_GAP_MINUTES,
    DEFAULT_MERGE_GAP_MINUTES,
    DEFAULT_THRESHOLD_PP,
    DEFAULT_WINDOW_MINUTES,
    Episode,
    ValidSnapshot,
    dedupe_snapshots,
    detect_episodes,
    parse_utc,
    validate_snapshots,
    window_delta_net,
)

DEFAULT_MIN_CONTROL = 20
DEFAULT_SENSITIVITY_NOTIONALS = (10.0, 20.0, 50.0, 100.0, 200.0)


@dataclass(frozen=True)
class MarketSeries:
    """Валидный ряд одного рынка (событие/исход) для контрольного базиса."""
    event_id: str
    outcome_id: str
    station_id: str | None
    series: list[ValidSnapshot]
    event_end_at: datetime | None = None


@dataclass(frozen=True)
class BaselineStats:
    n: int
    median_pp: float | None
    p10_pp: float | None
    p90_pp: float | None
    mean_pp: float | None


@dataclass(frozen=True)
class EpisodeHorizonControl:
    episode_id: str
    event_id: str
    outcome_id: str
    horizon_minutes: int
    episode_delta_pp: float | None
    episode_net_pp: float | None
    baseline_delta: BaselineStats
    baseline_net: BaselineStats
    net_percentile: float | None  # доля контрольных net ≤ net эпизода (0..1)
    above_median: bool | None
    status: str  # 'reported' | 'insufficient_control'


@dataclass(frozen=True)
class CrossEventSummary:
    n_markets: int
    n_episodes: int
    n_horizon_pairs: int
    n_pairs_with_control: int
    baseline_n_median_15: float | None
    baseline_n_median_30: float | None
    share_above_median: float | None
    median_net_percentile: float | None
    median_episode_net_pp: float | None
    verdict: str  # 'insufficient_data' | 'no_stable_advantage' | 'stable_advantage'


def _quantile(values, q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return s[lo] + (s[hi] - s[lo]) * frac


def median(values) -> float | None:
    return _quantile(values, 0.5)


def percentile_rank(values, x: float | None) -> float | None:
    """Доля контрольных значений ≤ x (0..1); None при пустом базисе."""
    if not values or x is None:
        return None
    return sum(1 for v in values if v <= x) / len(values)


def _stats(values) -> BaselineStats:
    if not values:
        return BaselineStats(0, None, None, None, None)
    return BaselineStats(
        n=len(values),
        median_pp=_quantile(values, 0.5),
        p10_pp=_quantile(values, 0.1),
        p90_pp=_quantile(values, 0.9),
        mean_pp=sum(values) / len(values),
    )


def collect_windows(
    series,
    horizons_minutes=DEFAULT_HORIZONS_MINUTES,
    max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES,
    max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES,
) -> dict[int, list[tuple[float, float]]]:
    """Все доступные окна ряда: {horizon: [(delta_pp, net_pp), ...]}."""
    rows = sorted(series, key=lambda s: s.fetched_at)
    out: dict[int, list[tuple[float, float]]] = {h: [] for h in horizons_minutes}
    for start in rows:
        for h in horizons_minutes:
            vals = window_delta_net(rows, start, h, max_age_minutes, max_gap_minutes)
            if vals is not None:
                out[h].append(vals)
    return out


def precompute_market_windows(
    markets,
    station_tz_map: dict | None = None,
    *,
    horizons_minutes=DEFAULT_HORIZONS_MINUTES,
    max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES,
    max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES,
) -> list[tuple[MarketSeries, dict[int, list[tuple[int | None, float, float]]]]]:
    """Окна каждого рынка с локальным часом начала: [(market, {h: [(hour, delta, net), ...]})]."""
    tz_map = station_tz_map or {}
    out = []
    for m in markets:
        tz = tz_map.get(m.station_id)
        rows = sorted(m.series, key=lambda s: s.fetched_at)
        per_h: dict[int, list[tuple[int | None, float, float]]] = {h: [] for h in horizons_minutes}
        for start in rows:
            hour = start.fetched_at.astimezone(tz).hour if tz is not None else None
            for h in horizons_minutes:
                vals = window_delta_net(rows, start, h, max_age_minutes, max_gap_minutes)
                if vals is not None:
                    per_h[h].append((hour, vals[0], vals[1]))
        out.append((m, per_h))
    return out


def cross_event_controls(
    episodes,
    markets,
    *,
    station_id: str | None = None,
    station_tz=None,
    same_hour: bool = True,
    same_station: bool = False,
    horizons_minutes=DEFAULT_HORIZONS_MINUTES,
    max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES,
    max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES,
    min_control: int = DEFAULT_MIN_CONTROL,
    precomputed=None,
) -> list[EpisodeHorizonControl]:
    """Сравнить эпизоды с контрольными окнами других событий/дат.

    Контроль: другие события (событие эпизода исключается; при same_station=True —
    только та же станция), старт окна в тот же локальный час станции эпизода
    (если station_tz известен;否則 фильтр по часу не применяется), горизонты 15/30,
    без разрывов и устаревших снимков. Эпизод не исключается из базиса по времени
    (другие события — другие даты/рынки), но его собственное событие исключено.
    """
    if precomputed is None:
        tz_map = {station_id: station_tz} if station_id and station_tz is not None else {}
        precomputed = precompute_market_windows(
            markets, tz_map,
            horizons_minutes=horizons_minutes,
            max_age_minutes=max_age_minutes,
            max_gap_minutes=max_gap_minutes,
        )
    rows_out: list[EpisodeHorizonControl] = []
    ep_hour = None
    if same_hour and station_tz is not None:
        ep_hour = episodes[0].detection_time.astimezone(station_tz).hour if episodes else None
    for ep in episodes:
        hour = None
        if same_hour and station_tz is not None:
            hour = ep.detection_time.astimezone(station_tz).hour
        for h in horizons_minutes:
            deltas: list[float] = []
            nets: list[float] = []
            for m, per_h in precomputed:
                if m.event_id == ep.event_id:
                    continue
                if same_station and station_id is not None and m.station_id != station_id:
                    continue
                for (w_hour, delta, net) in per_h.get(h, ()):
                    if hour is not None:
                        if w_hour is None or w_hour != hour:
                            continue
                    deltas.append(delta)
                    nets.append(net)
            eh = next((x for x in ep.horizons if x.minutes == h), None)
            ep_delta = eh.delta_pp if eh is not None else None
            ep_net = eh.net_pp if eh is not None else None
            b_delta = _stats(deltas)
            b_net = _stats(nets)
            pct = percentile_rank(nets, ep_net) if ep_net is not None else None
            above = (
                ep_net > b_net.median_pp
                if (ep_net is not None and b_net.median_pp is not None)
                else None
            )
            status = (
                "reported"
                if (b_net.n >= min_control and ep_net is not None and ep_delta is not None)
                else "insufficient_control"
            )
            rows_out.append(EpisodeHorizonControl(
                episode_id=ep.episode_id,
                event_id=ep.event_id,
                outcome_id=ep.outcome_id,
                horizon_minutes=h,
                episode_delta_pp=ep_delta,
                episode_net_pp=ep_net,
                baseline_delta=b_delta,
                baseline_net=b_net,
                net_percentile=pct,
                above_median=above,
                status=status,
            ))
    return rows_out


def aggregate_advantage_verdict(
    rows,
    *,
    min_control: int = DEFAULT_MIN_CONTROL,
    min_percentile: float = 0.9,
) -> CrossEventSummary:
    """Агрегированный вердикт: есть ли устойчивое преимущество эпизодов над контролем.

    Правило (явное): 'stable_advantage' только если (1) все пары эпизод×горизонт
    с отчётом выше медианы контроля (share_above_median == 1.0), (2) медианный
    процентиль net эпизода ≥ min_percentile (0,9), (3) медианный net эпизода > 0.
    Иначе 'no_stable_advantage'; без пар — 'insufficient_data'.
    """
    market_keys = {(r.event_id, r.outcome_id) for r in rows}
    ep_keys = {(r.event_id, r.outcome_id, r.episode_id) for r in rows}
    usable = [
        r for r in rows
        if r.status == "reported"
        and r.episode_net_pp is not None
        and r.baseline_net.n >= min_control
    ]
    n15 = [r.baseline_net.n for r in rows if r.horizon_minutes == 15]
    n30 = [r.baseline_net.n for r in rows if r.horizon_minutes == 30]
    if not usable:
        share = med_pct = med_net = None
        verdict = "insufficient_data"
    else:
        share = sum(1 for r in usable if r.above_median) / len(usable)
        pcts = [r.net_percentile for r in usable if r.net_percentile is not None]
        med_pct = median(pcts)
        med_net = median([r.episode_net_pp for r in usable])
        if (
            share == 1.0
            and med_pct is not None
            and med_pct >= min_percentile
            and med_net is not None
            and med_net > 0
        ):
            verdict = "stable_advantage"
        else:
            verdict = "no_stable_advantage"
    return CrossEventSummary(
        n_markets=len(market_keys),
        n_episodes=len(ep_keys),
        n_horizon_pairs=len(rows),
        n_pairs_with_control=len(usable),
        baseline_n_median_15=median(n15) if n15 else None,
        baseline_n_median_30=median(n30) if n30 else None,
        share_above_median=share,
        median_net_percentile=med_pct,
        median_episode_net_pp=med_net,
        verdict=verdict,
    )


def breakdown_verdicts(
    rows,
    markets,
    *,
    min_control: int = DEFAULT_MIN_CONTROL,
    min_percentile: float = 0.9,
) -> list[dict]:
    """Вердикты по срезам «станция» и «дата события (end_at, UTC)».

    Группируются уже посчитанные строки cross_event_controls (базис каждого
    эпизода — другие события/даты), поэтому срез показывает согласованность
    вывода по станциям и датам.
    """
    meta: dict[tuple[str, str], tuple[str | None, str | None]] = {}
    for m in markets:
        date = m.event_end_at.date().isoformat() if m.event_end_at is not None else None
        meta[(m.event_id, m.outcome_id)] = (m.station_id, date)
    groups: dict[str, dict[str, list]] = {"station": {}, "date": {}}
    for r in rows:
        station, date = meta.get((r.event_id, r.outcome_id), (None, None))
        for kind, key in (("station", station), ("date", date)):
            if key is None:
                continue
            groups[kind].setdefault(key, []).append(r)
    out: list[dict] = []
    for kind in ("station", "date"):
        for key in sorted(groups[kind]):
            s = aggregate_advantage_verdict(
                groups[kind][key], min_control=min_control, min_percentile=min_percentile
            )
            out.append({
                "group_by": kind,
                "group": key,
                "n_markets": s.n_markets,
                "n_episodes": s.n_episodes,
                "n_horizon_pairs": s.n_horizon_pairs,
                "n_pairs_with_control": s.n_pairs_with_control,
                "share_above_median": None if s.share_above_median is None else round(s.share_above_median, 3),
                "median_net_percentile": None if s.median_net_percentile is None else round(s.median_net_percentile, 3),
                "median_episode_net_pp": None if s.median_episode_net_pp is None else round(s.median_episode_net_pp, 2),
                "verdict": s.verdict,
            })
    return out


# --- загрузка рынков и чувствительность (для CLI) -----------------------------

def load_all_markets(con):
    """Все рынки с ≥2 валидными снимками YES + карта часовых зон станций."""
    from zoneinfo import ZoneInfo
    from .db import list_events, list_outcomes, load_outcome_rows

    tz_map: dict[str, object] = {}
    for r in con.execute("SELECT station_id, timezone FROM stations"):
        sid = r[0] if not isinstance(r, sqlite3.Row) else r["station_id"]
        tzname = r[1] if not isinstance(r, sqlite3.Row) else r["timezone"]
        try:
            tz_map[sid] = ZoneInfo(str(tzname))
        except Exception:
            pass

    station_by_event: dict[str, str | None] = {}
    end_by_event: dict[str, datetime | None] = {}
    for r in con.execute("SELECT event_id, station_id, end_at FROM events"):
        eid = r[0] if not isinstance(r, sqlite3.Row) else r["event_id"]
        sid = r[1] if not isinstance(r, sqlite3.Row) else r["station_id"]
        end_raw = r[2] if not isinstance(r, sqlite3.Row) else r["end_at"]
        station_by_event[eid] = sid
        end_by_event[eid] = parse_utc(end_raw)

    markets: list[MarketSeries] = []
    for eid, _n in list_events(con):
        station_id = station_by_event.get(eid)
        for oid, _cnt in list_outcomes(con, eid):
            rows = load_outcome_rows(con, eid, oid)
            valid, _invalid = validate_snapshots(rows)
            deduped, _dups = dedupe_snapshots(valid)
            if len(deduped) < 2:
                continue
            markets.append(MarketSeries(eid, oid, station_id, deduped, end_by_event.get(eid)))
    return markets, tz_map


def _episode_series_from_market(market, con):
    """Ряд целиком (сырые SnapshotRow) для детектора — из валидного ряда не собрать."""
    from .db import load_outcome_rows
    return load_outcome_rows(con, market.event_id, market.outcome_id)


def sensitivity_table(
    episodes,
    deduped,
    *,
    notionals,
    trades,
    fees,
    order_type: str = "market",
    entry_at: str = "detection",
    queue_ahead_shares: float = 0.0,
    max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES,
    max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES,
) -> list[dict]:
    """Сводка модели исполнения по размерам входа, типу ордера и моменту входа."""
    from .execution import execute_episode, execute_episode_limit

    fee_enabled = bool(fees.get("fees_enabled")) if fees else False
    fee_rate = fees.get("fee_rate") if fees else 0.0
    taker_only = bool(fees.get("fee_taker_only", True)) if fees else True
    out: list[dict] = []
    for notional in notionals:
        nets15: list[float] = []
        nets30: list[float] = []
        usds: list[float] = []
        n_ok = n_partial = n_no_fill = n_skip = 0
        for ep in episodes:
            if order_type == "limit":
                results = execute_episode_limit(
                    ep, deduped, trades,
                    entry_notional_usd=notional,
                    fee_rate=fee_rate, fees_enabled=fee_enabled,
                    fee_taker_only=taker_only,
                    queue_ahead_shares=queue_ahead_shares,
                    max_age_minutes=max_age_minutes, max_gap_minutes=max_gap_minutes,
                    entry_at=entry_at,
                )
            else:
                results = execute_episode(
                    ep, deduped,
                    entry_notional_usd=notional,
                    fee_rate=fee_rate, fees_enabled=fee_enabled,
                    max_age_minutes=max_age_minutes, max_gap_minutes=max_gap_minutes,
                    entry_at=entry_at,
                )
            for r in results:
                if r.status == "ok":
                    n_ok += 1
                    if r.partial:
                        n_partial += 1
                    if r.net_pnl_usd is not None:
                        usds.append(r.net_pnl_usd)
                    if r.horizon_minutes == 15 and r.net_pp is not None:
                        nets15.append(r.net_pp)
                    if r.horizon_minutes == 30 and r.net_pp is not None:
                        nets30.append(r.net_pp)
                elif r.status == "no_fill":
                    n_no_fill += 1
                else:
                    n_skip += 1
        out.append({
            "order_type": order_type,
            "entry_at": entry_at,
            "entry_notional_usd": notional,
            "n_episodes": len(episodes),
            "n_ok": n_ok,
            "n_partial": n_partial,
            "n_no_fill": n_no_fill,
            "n_skipped": n_skip,
            "mean_net_pp_15": round(sum(nets15) / len(nets15), 2) if nets15 else None,
            "median_net_pp_15": round(median(nets15), 2) if nets15 else None,
            "mean_net_pp_30": round(sum(nets30) / len(nets30), 2) if nets30 else None,
            "mean_net_usd": round(sum(usds) / len(usds), 3) if usds else None,
        })
    return out


def _row_to_dict(r: EpisodeHorizonControl) -> dict:
    return {
        "episode_id": r.episode_id,
        "event_id": r.event_id,
        "outcome_id": r.outcome_id,
        "horizon_minutes": r.horizon_minutes,
        "episode_delta_pp": None if r.episode_delta_pp is None else round(r.episode_delta_pp, 2),
        "episode_net_pp": None if r.episode_net_pp is None else round(r.episode_net_pp, 2),
        "baseline_delta": _stats_to_dict(r.baseline_delta),
        "baseline_net": _stats_to_dict(r.baseline_net),
        "net_percentile": None if r.net_percentile is None else round(r.net_percentile, 3),
        "above_median": r.above_median,
        "status": r.status,
    }


def _stats_to_dict(s: BaselineStats) -> dict:
    return {
        "n": s.n,
        "median_pp": None if s.median_pp is None else round(s.median_pp, 2),
        "p10_pp": None if s.p10_pp is None else round(s.p10_pp, 2),
        "p90_pp": None if s.p90_pp is None else round(s.p90_pp, 2),
        "mean_pp": None if s.mean_pp is None else round(s.mean_pp, 2),
    }


def _summary_to_dict(s: CrossEventSummary) -> dict:
    return {
        "n_markets": s.n_markets,
        "n_episodes": s.n_episodes,
        "n_horizon_pairs": s.n_horizon_pairs,
        "n_pairs_with_control": s.n_pairs_with_control,
        "baseline_n_median_15": s.baseline_n_median_15,
        "baseline_n_median_30": s.baseline_n_median_30,
        "share_above_median": None if s.share_above_median is None else round(s.share_above_median, 3),
        "median_net_percentile": None if s.median_net_percentile is None else round(s.median_net_percentile, 3),
        "median_episode_net_pp": None if s.median_episode_net_pp is None else round(s.median_episode_net_pp, 2),
        "verdict": s.verdict,
    }


# --- CLI ----------------------------------------------------------------------

def _print_rows(rows, top: int):
    for r in rows[:top]:
        b = r.baseline_net
        med = "—" if b.median_pp is None else f"{b.median_pp:+.2f}"
        p10 = "—" if b.p10_pp is None else f"{b.p10_pp:+.2f}"
        p90 = "—" if b.p90_pp is None else f"{b.p90_pp:+.2f}"
        ep_net = "—" if r.episode_net_pp is None else f"{r.episode_net_pp:+.2f}"
        pct = "—" if r.net_percentile is None else f"{r.net_percentile * 100:.0f}%"
        print(
            f"  {r.event_id}/{r.outcome_id} {r.episode_id} +{r.horizon_minutes} мин: "
            f"net эпизода={ep_net} п.п. | контроль net n={b.n} median={med} "
            f"p10={p10} p90={p90} | процентиль={pct} | >медианы={r.above_median} | {r.status}"
        )


def _run_single(con, args, markets, tz_map, precomputed):
    from .db import load_market, load_outcome_fees, load_trades
    from .core import (
        DEFAULT_HORIZON_MAX_AGE_MINUTES as MAX_AGE,
        DEFAULT_MAX_GAP_MINUTES as MAX_GAP,
    )

    loaded = load_market(con, args.event, args.outcome)
    valid, _inv = validate_snapshots(loaded.rows)
    deduped, _dups = dedupe_snapshots(valid)
    result = detect_episodes(
        deduped,
        event_id=args.event, outcome_id=args.outcome,
        threshold_pp=args.threshold_pp,
        window_minutes=args.window_minutes,
        merge_gap_minutes=args.merge_gap_minutes,
        max_gap_minutes=args.max_gap_minutes,
        horizon_max_age_minutes=args.horizon_max_age_minutes,
        horizons_minutes=args.horizons,
    )
    station_tz = tz_map.get(loaded.station_id)
    rows = cross_event_controls(
        result.episodes, markets,
        station_id=loaded.station_id,
        station_tz=station_tz,
        same_hour=not args.no_hour_filter,
        same_station=args.same_station,
        max_age_minutes=args.horizon_max_age_minutes,
        max_gap_minutes=args.max_gap_minutes,
        min_control=args.min_control,
        precomputed=precomputed,
    )
    summary = aggregate_advantage_verdict(rows, min_control=args.min_control)

    print(f"Market Pulse — контроль между событиями: {args.event} / {args.outcome} "
          f"(станция {loaded.station_id}, часовой пояс {station_tz})")
    print(f"эпизодов: {len(result.episodes)}; фильтр часа: {'да' if not args.no_hour_filter else 'нет'}; "
          f"только та же станция: {'да' if args.same_station else 'нет'}")
    print()
    _print_rows(rows, len(rows))
    print()
    print(
        f"ИТОГ: пар эпизод×горизонт с контролем {summary.n_pairs_with_control}/{summary.n_horizon_pairs}; "
        f"доля выше медианы контроля: {summary.share_above_median}; "
        f"медианный процентиль net: {summary.median_net_percentile}; "
        f"медианный net эпизодов: {summary.median_episode_net_pp} п.п.; "
        f"вердикт: {summary.verdict}"
    )

    sens = []
    if not args.no_sensitivity:
        fees = load_outcome_fees(con, args.event, args.outcome)
        trades = load_trades(con, args.event, args.outcome)
        notionals = tuple(float(x) for x in args.sensitivity_notionals.split(",") if x.strip())
        print()
        print("--- чувствительность исполнения: размер × тип ордера × момент входа -----------")
        order_types = ("market", "limit") if args.compare_order_types else (args.order_type,)
        entry_ats = ("detection", "start") if args.compare_entry_at else (args.entry_at,)
        for order_type in order_types:
            for entry_at in entry_ats:
                table = sensitivity_table(
                    result.episodes, deduped,
                    notionals=notionals, trades=trades, fees=fees,
                    order_type=order_type, entry_at=entry_at,
                    queue_ahead_shares=args.queue_ahead,
                    max_age_minutes=args.horizon_max_age_minutes,
                    max_gap_minutes=args.max_gap_minutes,
                )
                sens.extend(table)
                for row in table:
                    print(
                        f"  {row['order_type']:6s} entry_at={row['entry_at']:9s} notional=${row['entry_notional_usd']:<5g} "
                        f"ok={row['n_ok']} partial={row['n_partial']} no_fill={row['n_no_fill']} skip={row['n_skipped']} "
                        f"mean net+15={row['mean_net_pp_15']} п.п. (median {row['median_net_pp_15']}) "
                        f"mean net+30={row['mean_net_pp_30']} п.п. mean net$={row['mean_net_usd']}"
                    )

    if args.out:
        payload = {
            "mode": "single",
            "event_id": args.event,
            "outcome_id": args.outcome,
            "station_id": loaded.station_id,
            "params": {
                "threshold_pp": args.threshold_pp,
                "window_minutes": args.window_minutes,
                "merge_gap_minutes": args.merge_gap_minutes,
                "max_gap_minutes": args.max_gap_minutes,
                "horizon_max_age_minutes": args.horizon_max_age_minutes,
                "horizons_minutes": list(args.horizons),
                "same_hour": not args.no_hour_filter,
                "same_station": args.same_station,
                "min_control": args.min_control,
                "compare_order_types": args.compare_order_types,
                "compare_entry_at": args.compare_entry_at,
                "order_type": args.order_type,
                "entry_at": args.entry_at,
            },
            "counts": {"episodes": len(result.episodes), "cross_event_rows": len(rows)},
            "cross_event": {
                "rows": [_row_to_dict(r) for r in rows],
                "summary": _summary_to_dict(summary),
            },
            "sensitivity": sens,
        }
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nФайл: {out}")


def _run_all(con, args, markets, tz_map, precomputed):
    print(f"Market Pulse — контроль между событиями по всем рынкам (порог {args.threshold_pp:.1f} п.п. / {args.window_minutes} мин)")
    from .db import load_outcome_rows

    all_rows: list[EpisodeHorizonControl] = []
    n_markets_with_eps = 0
    n_episodes = 0
    for m in markets:
        rows = load_outcome_rows(con, m.event_id, m.outcome_id)
        valid, _inv = validate_snapshots(rows)
        deduped, _dups = dedupe_snapshots(valid)
        res = detect_episodes(
            deduped, event_id=m.event_id, outcome_id=m.outcome_id,
            threshold_pp=args.threshold_pp,
            window_minutes=args.window_minutes,
            merge_gap_minutes=args.merge_gap_minutes,
            max_gap_minutes=args.max_gap_minutes,
            horizon_max_age_minutes=args.horizon_max_age_minutes,
            horizons_minutes=args.horizons,
        )
        if not res.episodes:
            continue
        n_markets_with_eps += 1
        n_episodes += len(res.episodes)
        tz = tz_map.get(m.station_id)
        all_rows.extend(cross_event_controls(
            res.episodes, markets,
            station_id=m.station_id,
            station_tz=tz,
            same_hour=not args.no_hour_filter,
            same_station=args.same_station,
            max_age_minutes=args.horizon_max_age_minutes,
            max_gap_minutes=args.max_gap_minutes,
            min_control=args.min_control,
            precomputed=precomputed,
        ))
    summary = aggregate_advantage_verdict(all_rows, min_control=args.min_control)
    breakdown = breakdown_verdicts(all_rows, markets, min_control=args.min_control)
    print(f"рынков с эпизодами: {n_markets_with_eps}; эпизодов: {n_episodes}; строк эпизод×горизонт: {len(all_rows)}")
    print()
    _print_rows(all_rows, args.top)
    print()
    print(
        f"ИТОГ: рынков {summary.n_markets}, эпизодов {summary.n_episodes}, "
        f"пар с контролем {summary.n_pairs_with_control}/{summary.n_horizon_pairs}, "
        f"медиана контрольных окон n: +15={summary.baseline_n_median_15}, +30={summary.baseline_n_median_30}; "
        f"доля выше медианы контроля: {summary.share_above_median}; "
        f"медианный процентиль net: {summary.median_net_percentile}; "
        f"медианный net эпизодов: {summary.median_episode_net_pp} п.п.; "
        f"вердикт: {summary.verdict}"
    )
    if breakdown:
        print()
        print("--- срезы: станция и дата события (end_at UTC) ----------------------------")
        for b in breakdown:
            print(
                f"  {b['group_by']}={b['group']}: рынков {b['n_markets']}, эпизодов {b['n_episodes']}, "
                f"пар с контролем {b['n_pairs_with_control']}/{b['n_horizon_pairs']}, "
                f"выше медианы {b['share_above_median']}, мед. процентиль {b['median_net_percentile']}, "
                f"мед. net {b['median_episode_net_pp']} п.п., вердикт {b['verdict']}"
            )
    if args.out:
        payload = {
            "mode": "all_markets",
            "params": {
                "threshold_pp": args.threshold_pp,
                "window_minutes": args.window_minutes,
                "merge_gap_minutes": args.merge_gap_minutes,
                "max_gap_minutes": args.max_gap_minutes,
                "horizon_max_age_minutes": args.horizon_max_age_minutes,
                "horizons_minutes": list(args.horizons),
                "same_hour": not args.no_hour_filter,
                "same_station": args.same_station,
                "min_control": args.min_control,
            },
            "counts": {
                "markets_with_snapshots": len(markets),
                "markets_with_episodes": n_markets_with_eps,
                "episodes": n_episodes,
                "cross_event_rows": len(all_rows),
            },
            "cross_event": {
                "rows": [_row_to_dict(r) for r in all_rows],
                "summary": _summary_to_dict(summary),
            },
            "breakdown": breakdown,
        }
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nФайл: {out}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Market Pulse — контрольные сравнения между событиями/датами (только чтение).",
    )
    parser.add_argument("--db", required=True, help="SQLite БД для чтения (mode=ro)")
    parser.add_argument("--event", default=None, help="event_id (по умолчанию — событие с наибольшим числом YES-снимков)")
    parser.add_argument("--outcome", default=None, help="outcome_id (по умолчанию — активный исход события)")
    parser.add_argument("--all-markets", action="store_true",
                        help="пройти по всем рынкам с эпизодами и агрегировать вердикт")
    parser.add_argument("--threshold-pp", type=float, default=DEFAULT_THRESHOLD_PP)
    parser.add_argument("--window-minutes", type=int, default=DEFAULT_WINDOW_MINUTES)
    parser.add_argument("--merge-gap-minutes", type=float, default=DEFAULT_MERGE_GAP_MINUTES)
    parser.add_argument("--max-gap-minutes", type=float, default=DEFAULT_MAX_GAP_MINUTES)
    parser.add_argument("--horizon-max-age-minutes", type=float, default=DEFAULT_HORIZON_MAX_AGE_MINUTES)
    parser.add_argument("--horizons", default="15,30", help="горизонты через запятую (по умолчанию 15,30)")
    parser.add_argument("--min-control", type=int, default=DEFAULT_MIN_CONTROL,
                        help="минимум контрольных окон на горизонт (по умолчанию 20)")
    parser.add_argument("--no-hour-filter", action="store_true",
                        help="не фильтровать контрольные окна по локальному часу")
    parser.add_argument("--same-station", action="store_true",
                        help="контроль только по другим событиям той же станции")
    parser.add_argument("--no-sensitivity", action="store_true",
                        help="не считать таблицу чувствительности (в режиме одного рынка)")
    parser.add_argument("--compare-order-types", action="store_true",
                        help="в таблице чувствительности сравнить market и limit")
    parser.add_argument("--compare-entry-at", action="store_true",
                        help="в таблице чувствительности сравнить вход на детекции и на старте всплеска")
    parser.add_argument("--order-type", choices=("market", "limit"), default="market")
    parser.add_argument("--entry-at", choices=("detection", "start"), default="detection",
                        help="момент входа в модели исполнения: detection (по умолчанию) или start")
    parser.add_argument("--queue-ahead", type=float, default=0.0)
    parser.add_argument("--sensitivity-notionals", default="10,20,50,100,200")
    parser.add_argument("--top", type=int, default=40)
    parser.add_argument("--out", default=None, help="JSON-файл для результата (необязательно)")
    args = parser.parse_args(argv)
    args.horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip())

    from .db import list_events, list_outcomes, open_db, pick_active_outcome

    try:
        con = open_db(args.db)
    except FileNotFoundError as exc:
        print(f"Отказ: {exc}")
        return 2
    try:
        if not args.all_markets:
            events = list_events(con)
            if not events:
                print("Отказ: нет снимков YES в БД.")
                return 2
            if args.event:
                known = {eid for eid, _ in events}
                if args.event not in known:
                    print(f"Отказ: событие {args.event!r} не найдено (доступно {len(known)}).")
                    return 2
                args.event = args.event
            else:
                args.event = events[0][0]
            outcomes = list_outcomes(con, args.event)
            if not outcomes:
                print(f"Отказ: нет исходов в событии {args.event}.")
                return 2
            if args.outcome:
                known = {oid for oid, _ in outcomes}
                if args.outcome not in known:
                    print(f"Отказ: исход {args.outcome!r} не найден (доступно: {sorted(known)}).")
                    return 2
            else:
                args.outcome = pick_active_outcome(con, args.event, args.window_minutes)
                if args.outcome is None:
                    print("Отказ: нет валидных исходов для выбора.")
                    return 2
        markets, tz_map = load_all_markets(con)
        precomputed = precompute_market_windows(
            markets, tz_map,
            horizons_minutes=args.horizons,
            max_age_minutes=args.horizon_max_age_minutes,
            max_gap_minutes=args.max_gap_minutes,
        )
        if args.all_markets:
            _run_all(con, args, markets, tz_map, precomputed)
        else:
            _run_single(con, args, markets, tz_map, precomputed)
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
