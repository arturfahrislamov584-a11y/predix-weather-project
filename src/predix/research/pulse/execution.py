"""Модель исполнения Market Pulse: рыночный ордер по книге, комиссия, проскальзывание.

Чистые функции, без ввода/вывода. Модель честная «as-logged» и не обещает торгуемости:

- порядок (процедура): рыночный ордер (taker) на снимке обнаружения эпизода —
  для эпизода «вверх» покупка YES по книге ask, для эпизода «вниз» продажа YES
  по книге bid; выход — противоположный рыночный ордер на снимке горизонта
  (+15/+30 мин), и только если горизонт в статусе ok (без разрыва и устаревания);
- размер: ограничение entry_notional_usd по лучшей котировке (≈ B / best);
  фактическое число акций ограничено глубиной книги — частичное исполнение
  помечается флагом partial;
- глубина: ордер проходит по уровням книги bids/asks; средневзвешенная цена
  исполнения учитывает исчерпание уровней;
- комиссия: taker-комиссия = fee_rate × оборот отдельно на входе и выходе
  (если fees_enabled; ставка берётся из outcomes, а не выдумывается);
- проскальзывание: отклонение средневзвешенной цены от лучшей котировки (п.п.);
  net_pp = gross_pp − комиссии на закрытую акцию (п.п. цены), net_pnl_usd — в $.

Остаток при частичном выходе не оценивается; комиссии считаются по фактическим
заявкам. Это сценарная оценка, а не утверждение о доступной ликвидности.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .core import Episode, ValidSnapshot, find_horizon_snapshot

DEFAULT_ENTRY_NOTIONAL_USD = 20.0
EPS = 1e-12


@dataclass(frozen=True)
class Fill:
    side: str  # 'buy' | 'sell'
    requested_shares: float
    filled_shares: float
    notional_usd: float  # buy — затрачено; sell — получено
    best_price: float | None
    avg_price: float | None
    slippage_pp: float | None
    partial: bool
    levels_used: int


@dataclass(frozen=True)
class Trade:
    """Сделка по YES-токену (market_trades): время, сторона тейкера, цена, размер."""
    ts: datetime
    side: str  # 'BUY' | 'SELL'
    price: float
    size: float


def walk_book(levels, side: str, requested_shares: float, budget_usd: float | None = None) -> Fill:
    """Исполнить рыночный ордер по уровням книги.

    levels — ((price, size), ...) в любом порядке (сортируются здесь: ask по
    возрастанию для buy, bid по убыванию для sell). budget_usd ограничивает
    затраты для buy; для sell ограничение действует только по числу акций.
    """
    if side not in ("buy", "sell"):
        raise ValueError(f"unknown side: {side!r}")
    levels = tuple(levels or ())
    if side == "buy":
        levels = tuple(sorted(levels, key=lambda x: x[0]))
    else:
        levels = tuple(sorted(levels, key=lambda x: -x[0]))
    requested = max(0.0, float(requested_shares))
    if not levels or requested <= 0:
        return Fill(side, requested, 0.0, 0.0, None, None, None, False, 0)

    best = levels[0][0]
    remaining = requested
    budget_left = None if budget_usd is None else max(0.0, float(budget_usd))
    filled = 0.0
    notional = 0.0
    levels_used = 0
    for price, size in levels:
        if remaining <= EPS:
            break
        if budget_left is not None and budget_left <= EPS:
            break
        if price <= 0 or size <= 0:
            continue
        take = min(float(size), remaining)
        if budget_left is not None:
            take = min(take, budget_left / price)
        if take <= EPS:
            continue
        filled += take
        notional += price * take
        remaining -= take
        if budget_left is not None:
            budget_left -= price * take
        levels_used += 1

    avg = notional / filled if filled > EPS else None
    slippage = None
    if avg is not None:
        slippage = (avg - best) * 100.0 if side == "buy" else (best - avg) * 100.0
    return Fill(
        side=side,
        requested_shares=requested,
        filled_shares=filled,
        notional_usd=notional,
        best_price=best,
        avg_price=avg,
        slippage_pp=slippage,
        partial=filled < requested - 1e-9,
        levels_used=levels_used,
    )


def commission_usd(notional_usd: float, *, fees_enabled: bool = True, fee_rate: float | None = 0.0) -> float:
    """Taker-комиссия = fee_rate × оборот (если комиссии включены)."""
    if not fees_enabled or fee_rate is None:
        return 0.0
    rate = float(fee_rate)
    if rate <= 0:
        return 0.0
    return max(0.0, float(notional_usd or 0.0)) * rate


@dataclass(frozen=True)
class ExecutionResult:
    episode_id: str
    horizon_minutes: int
    status: str  # 'ok' | 'no_fill' | 'no_detection' | 'no_book' | 'no_snapshot' | 'stale' | 'gap_spanned'
    direction: str
    entry_side: str  # 'buy' | 'sell'
    exit_side: str
    order_type: str = "market"  # 'market' | 'limit'
    entry_at: str = "detection"  # 'detection' | 'start' (альтернативный момент входа)
    entry_limit_price: float | None = None
    eligible_volume_shares: float | None = None
    entry_shares: float = 0.0
    exit_shares: float = 0.0
    entry_best_price: float | None = None
    entry_avg_price: float | None = None
    exit_best_price: float | None = None
    exit_avg_price: float | None = None
    entry_notional_usd: float | None = None
    exit_notional_usd: float | None = None
    entry_slippage_pp: float | None = None
    exit_slippage_pp: float | None = None
    entry_commission_usd: float = 0.0
    exit_commission_usd: float = 0.0
    gross_pp: float | None = None
    net_pp: float | None = None
    gross_pnl_usd: float | None = None
    net_pnl_usd: float | None = None
    partial: bool = False

    @property
    def commission_usd_total(self) -> float:
        return self.entry_commission_usd + self.exit_commission_usd


def _find_snapshot(rows, snapshot_id, fetched_at) -> ValidSnapshot | None:
    if snapshot_id is not None:
        for s in rows:
            if s.snapshot_id == snapshot_id:
                return s
    if fetched_at is not None:
        for s in rows:
            if s.fetched_at == fetched_at:
                return s
    return None


def _best_price(levels, side: str) -> float | None:
    prices = [p for p, _ in levels]
    if not prices:
        return None
    return min(prices) if side == "buy" else max(prices)


def _sides(direction: str) -> tuple[str, str]:
    """Стороны рыночных ордеров по направлению эпизода (продолжение движения)."""
    if direction == "up":
        return "buy", "sell"
    return "sell", "buy"


def _skip_episode(episode: Episode, minutes: int, status: str, entry_at: str = "detection") -> ExecutionResult:
    entry_side, exit_side = _sides(episode.direction)
    return ExecutionResult(
        episode_id=episode.episode_id, horizon_minutes=minutes, status=status,
        direction=episode.direction, entry_side=entry_side, exit_side=exit_side,
        entry_at=entry_at,
    )


def execute_episode(
    episode: Episode,
    rows,
    *,
    entry_notional_usd: float = DEFAULT_ENTRY_NOTIONAL_USD,
    fee_rate: float | None = 0.0,
    fees_enabled: bool = False,
    max_age_minutes: float = 15.0,
    max_gap_minutes: float = 15.0,
    entry_at: str = "detection",
) -> list[ExecutionResult]:
    """Смоделировать исполнение эпизода на каждом его горизонте.

    Вход — рыночный ордер на снимке обнаружения (entry_at='detection', по
    умолчанию) или на снимке старта всплеска (entry_at='start' — ретроспективный
    вариант: в реальном времени эпизод ещё не обнаружен, но он показывает,
    не «съедено» ли движение до детекции). Выход — на снимке горизонта,
    посчитанного от момента детекции, если горизонт ok. Без книги/горизонта/
    при разрыве — честный статус, без выдуманных цен.
    """
    if entry_at not in ("detection", "start"):
        raise ValueError(f"unknown entry_at: {entry_at!r}")
    rows = sorted(rows, key=lambda s: s.fetched_at)
    det = _find_snapshot(rows, episode.snapshot_id_detection, episode.detection_time)
    if entry_at == "detection":
        entry_snap = det
    else:
        entry_snap = _find_snapshot(rows, episode.snapshot_id_start, episode.start_time)
    results: list[ExecutionResult] = []
    for h in episode.horizons:
        minutes = h.minutes
        if det is None:
            results.append(_skip_episode(episode, minutes, "no_detection", entry_at))
            continue
        if entry_snap is None:
            results.append(_skip_episode(episode, minutes, "no_entry", entry_at))
            continue
        exit_snap, _age, reason = find_horizon_snapshot(
            rows, det, minutes, max_age_minutes, max_gap_minutes
        )
        if reason != "ok" or exit_snap is None:
            results.append(_skip_episode(episode, minutes, reason, entry_at))
            continue

        entry_side, exit_side = _sides(episode.direction)
        if episode.direction == "up":
            entry_levels, exit_levels = entry_snap.asks, exit_snap.bids
        else:
            entry_levels, exit_levels = entry_snap.bids, exit_snap.asks
        if not entry_levels or not exit_levels:
            results.append(_skip_episode(episode, minutes, "no_book", entry_at))
            continue
        best_entry = _best_price(entry_levels, entry_side)
        if not best_entry or best_entry <= 0:
            results.append(_skip_episode(episode, minutes, "no_book", entry_at))
            continue

        requested_shares = max(0.0, float(entry_notional_usd)) / best_entry
        if requested_shares <= 0:
            results.append(_skip_episode(episode, minutes, "no_book", entry_at))
            continue

        entry_fill = walk_book(
            entry_levels, entry_side, requested_shares,
            budget_usd=entry_notional_usd if entry_side == "buy" else None,
        )
        if entry_fill.filled_shares <= EPS:
            results.append(_skip_episode(episode, minutes, "no_book", entry_at))
            continue

        exit_fill = walk_book(exit_levels, exit_side, entry_fill.filled_shares)
        entry_comm = commission_usd(
            entry_fill.notional_usd, fees_enabled=fees_enabled, fee_rate=fee_rate
        )
        exit_comm = commission_usd(
            exit_fill.notional_usd, fees_enabled=fees_enabled, fee_rate=fee_rate
        )

        closed = min(entry_fill.filled_shares, exit_fill.filled_shares)
        gross_pp = net_pp = gross_usd = net_usd = None
        if (
            closed > EPS
            and entry_fill.avg_price is not None
            and exit_fill.avg_price is not None
        ):
            sign = 1.0 if episode.direction == "up" else -1.0
            per_share = sign * (exit_fill.avg_price - entry_fill.avg_price)
            gross_pp = per_share * 100.0
            gross_usd = per_share * closed
            total_comm = entry_comm + exit_comm
            net_usd = gross_usd - total_comm
            net_pp = gross_pp - (total_comm / closed) * 100.0

        partial = (
            entry_fill.partial
            or exit_fill.partial
            or exit_fill.filled_shares < entry_fill.filled_shares - 1e-9
        )
        results.append(ExecutionResult(
            episode_id=episode.episode_id,
            horizon_minutes=minutes,
            status="ok",
            direction=episode.direction,
            entry_side=entry_side,
            exit_side=exit_side,
            order_type="market",
            entry_at=entry_at,
            entry_shares=entry_fill.filled_shares,
            exit_shares=exit_fill.filled_shares,
            entry_best_price=entry_fill.best_price,
            entry_avg_price=entry_fill.avg_price,
            exit_best_price=exit_fill.best_price,
            exit_avg_price=exit_fill.avg_price,
            entry_notional_usd=entry_fill.notional_usd,
            exit_notional_usd=exit_fill.notional_usd,
            entry_slippage_pp=entry_fill.slippage_pp,
            exit_slippage_pp=exit_fill.slippage_pp,
            entry_commission_usd=entry_comm,
            exit_commission_usd=exit_comm,
            gross_pp=gross_pp,
            net_pp=net_pp,
            gross_pnl_usd=gross_usd,
            net_pnl_usd=net_usd,
            partial=partial,
        ))
    return results


def eligible_passive_volume(
    trades,
    passive_side: str,
    limit_price: float,
    start: datetime,
    end: datetime,
) -> float:
    """Объём сделок, который мог бы исполнить пассивный лимит на YES.

    Пассивная покупка по цене L исполняется тейкерскими продажами (side='SELL')
    по цене ≤ L; пассивная продажа по L — тейкерскими покупками (side='BUY')
    по цене ≥ L. Окно времени: (start, end]. Приоритет очереди здесь не
    учитывается (он задаётся отдельно параметром queue_ahead_shares).
    """
    if passive_side not in ("buy", "sell"):
        raise ValueError(f"unknown passive side: {passive_side!r}")
    total = 0.0
    for t in trades or ():
        if not (start < t.ts <= end):
            continue
        if passive_side == "buy":
            if t.side == "SELL" and t.price <= limit_price + 1e-12:
                total += t.size
        else:
            if t.side == "BUY" and t.price >= limit_price - 1e-12:
                total += t.size
    return total


def execute_episode_limit(
    episode: Episode,
    rows,
    trades,
    *,
    entry_notional_usd: float = DEFAULT_ENTRY_NOTIONAL_USD,
    fee_rate: float | None = 0.0,
    fees_enabled: bool = False,
    fee_taker_only: bool = True,
    queue_ahead_shares: float = 0.0,
    max_age_minutes: float = 15.0,
    max_gap_minutes: float = 15.0,
    entry_at: str = "detection",
) -> list[ExecutionResult]:
    """Лимитный (пассивный) вход с моделью очереди; выход — рыночный на горизонте.

    Лимит входа ставится на лучшую пассивную котировку снимка обнаружения
    (entry_at='detection', по умолчанию) или снимка старта всплеска
    (entry_at='start', ретроспективный вариант). up → buy по best_bid,
    down → sell по best_ask. Заливка — по сделкам market_trades в окне
    (снимок входа, снимок горизонта]: учитываются сделки, которые могли бы
    исполнить лимит (см. eligible_passive_volume), за вычетом
    queue_ahead_shares («впереди в очереди»; по умолчанию 0). Если заливки нет —
    статус no_fill, позиция не открывается и выход не считается.
    Комиссия мейкера: 0 при fee_taker_only, иначе fee_rate × оборот входа.
    Выход — рыночный ордер по книге горизонта (как в execute_episode).
    """
    if entry_at not in ("detection", "start"):
        raise ValueError(f"unknown entry_at: {entry_at!r}")
    rows = sorted(rows, key=lambda s: s.fetched_at)
    det = _find_snapshot(rows, episode.snapshot_id_detection, episode.detection_time)
    if entry_at == "detection":
        entry_snap = det
    else:
        entry_snap = _find_snapshot(rows, episode.snapshot_id_start, episode.start_time)
    entry_side, exit_side = _sides(episode.direction)
    results: list[ExecutionResult] = []
    for h in episode.horizons:
        minutes = h.minutes
        if det is None:
            results.append(_skip_limit(episode, minutes, "no_detection", None, None, entry_at))
            continue
        if entry_snap is None:
            results.append(_skip_limit(episode, minutes, "no_entry", None, None, entry_at))
            continue
        exit_snap, _age, reason = find_horizon_snapshot(
            rows, det, minutes, max_age_minutes, max_gap_minutes
        )
        if reason != "ok" or exit_snap is None:
            results.append(_skip_limit(episode, minutes, reason, None, None, entry_at))
            continue

        limit_price = entry_snap.best_bid if entry_side == "buy" else entry_snap.best_ask
        if not limit_price or limit_price <= 0:
            results.append(_skip_limit(episode, minutes, "no_book", None, None, entry_at))
            continue
        requested_shares = max(0.0, float(entry_notional_usd)) / limit_price
        if requested_shares <= 0:
            results.append(_skip_limit(episode, minutes, "no_book", limit_price, None, entry_at))
            continue

        eligible = eligible_passive_volume(
            trades, entry_side, limit_price, entry_snap.fetched_at, exit_snap.fetched_at
        )
        filled = max(0.0, min(requested_shares, eligible - max(0.0, float(queue_ahead_shares))))
        if filled <= EPS:
            results.append(_skip_limit(episode, minutes, "no_fill", limit_price, eligible, entry_at))
            continue

        exit_levels = exit_snap.bids if episode.direction == "up" else exit_snap.asks
        if not exit_levels:
            results.append(_skip_limit(episode, minutes, "no_book", limit_price, eligible, entry_at))
            continue
        exit_fill = walk_book(exit_levels, exit_side, filled)

        entry_notional = limit_price * filled
        entry_comm = 0.0
        if fees_enabled and not fee_taker_only:
            entry_comm = commission_usd(entry_notional, fees_enabled=True, fee_rate=fee_rate)
        exit_comm = commission_usd(
            exit_fill.notional_usd, fees_enabled=fees_enabled, fee_rate=fee_rate
        )

        closed = min(filled, exit_fill.filled_shares)
        gross_pp = net_pp = gross_usd = net_usd = None
        if closed > EPS and exit_fill.avg_price is not None:
            sign = 1.0 if episode.direction == "up" else -1.0
            per_share = sign * (exit_fill.avg_price - limit_price)
            gross_pp = per_share * 100.0
            gross_usd = per_share * closed
            total_comm = entry_comm + exit_comm
            net_usd = gross_usd - total_comm
            net_pp = gross_pp - (total_comm / closed) * 100.0

        partial = (
            filled < requested_shares - 1e-9
            or exit_fill.partial
            or exit_fill.filled_shares < filled - 1e-9
        )
        results.append(ExecutionResult(
            episode_id=episode.episode_id,
            horizon_minutes=minutes,
            status="ok",
            direction=episode.direction,
            entry_side=entry_side,
            exit_side=exit_side,
            order_type="limit",
            entry_at=entry_at,
            entry_limit_price=limit_price,
            eligible_volume_shares=eligible,
            entry_shares=filled,
            exit_shares=exit_fill.filled_shares,
            entry_best_price=limit_price,
            entry_avg_price=limit_price,
            exit_best_price=exit_fill.best_price,
            exit_avg_price=exit_fill.avg_price,
            entry_notional_usd=entry_notional,
            exit_notional_usd=exit_fill.notional_usd,
            entry_slippage_pp=0.0,
            exit_slippage_pp=exit_fill.slippage_pp,
            entry_commission_usd=entry_comm,
            exit_commission_usd=exit_comm,
            gross_pp=gross_pp,
            net_pp=net_pp,
            gross_pnl_usd=gross_usd,
            net_pnl_usd=net_usd,
            partial=partial,
        ))
    return results


def _skip_limit(
    episode: Episode,
    minutes: int,
    status: str,
    limit_price: float | None,
    eligible: float | None,
    entry_at: str = "detection",
) -> ExecutionResult:
    entry_side, exit_side = _sides(episode.direction)
    return ExecutionResult(
        episode_id=episode.episode_id,
        horizon_minutes=minutes,
        status=status,
        direction=episode.direction,
        entry_side=entry_side,
        exit_side=exit_side,
        order_type="limit",
        entry_at=entry_at,
        entry_limit_price=limit_price,
        eligible_volume_shares=eligible,
    )
