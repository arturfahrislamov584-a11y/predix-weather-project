"""Статистическая устойчивость сигнала «концентрация без скачка цены» на длинном периоде.

Читает сделки за весь доступный период и разбивает их на непересекающиеся окна
фиксированной длины (по умолчанию 30 мин). Для каждого исхода в окне считает долю
крупнейшего покупателя и движение implied-цены (первый → последний объём покупки
с ценой) и относится к одному из классов:

- ``signal`` — доля крупнейшего ≥ 0.5 и |движение| < 0.03, при достаточном числе
  покупок (``min_fills``);
- ``price_shock`` — |движение| ≥ 0.05 (сигнал не изолирован от цены);
- ``neutral`` — достаточно покупок, но признаки не совпали;
- ``too_few`` — меньше ``min_fills`` покупок (не считается ни в одном классе).

Агрегаты честно показывают, во скольких окнах сигнал загорается, какие исходы
повторяются и как часто один исход отмечался в подряд идущих окнах. Это
наблюдение, не доказательство альфа-сигнала: доступный период — единицы суток.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Sequence

from .analysis import Trade, price_signal_from_trades

DEFAULT_WINDOW_MINUTES = 30
MIN_BUY_FILLS = 3
SIGNAL_TOP_SHARE = 0.50
SIGNAL_MOVE_PCT = 0.03
SHOCK_MOVE_PCT = 0.05


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def window_index(ts: int, start_epoch: int, window_seconds: int) -> int:
    """Индекс непересекающегося окна для метки времени."""
    return (ts - start_epoch) // window_seconds


def non_overlapping_windows(
    trades: Sequence[Trade],
    *,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
) -> tuple[int, list[tuple[int, int]]]:
    """Непересекающиеся окна фиксированной длины по всему периоду сделок.

    Возвращает ``(start_epoch, [(w_start, w_end), ...])`` в секундах UTC.
    Окна покрывают каждую сделку ровно один раз, последняя сделка не теряется
    на границе окна.
    """
    if not trades:
        return 0, []
    span = window_minutes * 60
    first_ts = min(t.traded_at_ts for t in trades)
    last_ts = max(t.traded_at_ts for t in trades)
    start_epoch = (first_ts // span) * span
    n = (last_ts - start_epoch) // span + 1
    windows = [(start_epoch + i * span, start_epoch + (i + 1) * span) for i in range(n)]
    return start_epoch, windows


def _outcome_key(t: Trade) -> str:
    return f"{t.condition_id or '?'}|{t.token_id or '?'}"


def _outcome_label(trades: Sequence[Trade]) -> str | None:
    for t in trades:
        if t.outcome_label:
            return t.outcome_label
    return None


def _dedupe(trades: Sequence[Trade]) -> list[Trade]:
    seen: set[tuple] = set()
    kept: list[Trade] = []
    for t in trades:
        key = t.row_key
        if key in seen:
            continue
        seen.add(key)
        kept.append(t)
    return kept


def classify_outcome_window(
    trades: Sequence[Trade],
    *,
    min_fills: int = MIN_BUY_FILLS,
    top_share_threshold: float = SIGNAL_TOP_SHARE,
    move_threshold: float = SIGNAL_MOVE_PCT,
    shock_threshold: float = SHOCK_MOVE_PCT,
) -> tuple[dict | None, str]:
    """Класс одной пары (исход, окно). Возвращает (метрики, класс)."""
    buys = [t for t in trades if t.side == "BUY"]
    if len(buys) < min_fills:
        return None, "too_few"

    volume_by_wallet: dict[str, Decimal] = {}
    for t in buys:
        if t.wallet:
            volume_by_wallet[t.wallet] = volume_by_wallet.get(t.wallet, Decimal(0)) + t.size
    total_volume = sum((t.size for t in buys), Decimal(0))
    top_wallet = max(volume_by_wallet, key=lambda w: volume_by_wallet[w], default=None)
    top_volume = volume_by_wallet.get(top_wallet, Decimal(0)) if top_wallet else Decimal(0)
    top_share = float(top_volume / total_volume) if total_volume else None

    p = price_signal_from_trades(trades)
    move = p.get("move_pct") if p else None

    if move is not None and abs(move) >= shock_threshold:
        classification = "price_shock"
    elif top_share is not None and top_share >= top_share_threshold and (move is None or abs(move) < move_threshold):
        classification = "signal"
    else:
        classification = "neutral"

    return (
        {
            "n_buys": len(buys),
            "buy_volume": total_volume,
            "n_buyers": len(volume_by_wallet),
            "top_buyer_share": top_share,
            "move_pct": move,
            "price_vwap": p.get("vwap") if p else None,
            "buyer_wallets": sorted(volume_by_wallet),
            "label": _outcome_label(trades),
            "event_id": trades[0].event_id,
            "condition_id": trades[0].condition_id,
            "token_id": trades[0].token_id,
            "outcome_id": trades[0].outcome_id,
        },
        classification,
    )


def _max_consecutive_run(indices: list[int]) -> int:
    """Самая длинная серия подряд идущих индексов окон для одного исхода."""
    best = 0
    cur = 0
    prev = None
    for i in sorted(set(indices)):
        if prev is not None and i == prev + 1:
            cur += 1
        else:
            cur = 1
        best = max(best, cur)
        prev = i
    return best


def stability_analysis(
    trades: Sequence[Trade],
    *,
    as_of: datetime,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    min_fills: int = MIN_BUY_FILLS,
) -> dict:
    """Анализ устойчивости сигнала на длинном периоде (все окна периода).

    Окна непересекающиеся, длина = ``window_minutes``. Классы считаются независимо
    по каждому исходу в каждом окне.
    """
    as_of_ts = int(as_of.timestamp())
    trades = [t for t in trades if t.traded_at_ts <= as_of_ts]
    if not trades:
        return {
            "window_minutes": window_minutes,
            "min_fills": min_fills,
            "span": {"start": None, "end": None},
            "n_windows": 0,
            "outcome_windows": 0,
            "classes": {"signal": 0, "price_shock": 0, "neutral": 0, "too_few": 0},
            "windows_with_signal": 0,
            "signal_outcomes": 0,
            "repeated_outcomes": 0,
            "longest_run": 0,
            "n_wallets_in_signal_windows": 0,
            "per_event": {},
            "per_date": {},
            "top_signal_outcomes": [],
        }

    span = window_minutes * 60
    start_epoch, windows = non_overlapping_windows(trades, window_minutes=window_minutes)

    # Раскладка сделок по окнам одним проходом
    by_window: dict[int, list[Trade]] = defaultdict(list)
    for t in trades:
        by_window[window_index(t.traded_at_ts, start_epoch, span)].append(t)

    classes: Counter[str] = Counter()
    outcome_windows: list[dict] = []
    per_outcome_indices: dict[str, list[int]] = defaultdict(list)
    per_outcome_meta: dict[str, dict] = {}
    per_event_signal: Counter[str] = Counter()
    per_event_total: Counter[str] = Counter()
    per_date_signal: Counter[str] = Counter()
    per_date_total: Counter[str] = Counter()
    windows_with_signal: set[int] = set()
    signal_wallets: set[str] = set()

    for idx, (w_start, w_end) in enumerate(windows):
        in_window = _dedupe(by_window.get(idx, []))
        if not in_window:
            continue
        groups: dict[str, list[Trade]] = {}
        order: list[str] = []
        for t in in_window:
            key = _outcome_key(t)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(t)
        for key in order:
            ts = groups[key]
            metrics, cls = classify_outcome_window(ts, min_fills=min_fills)
            if cls == "too_few":
                classes["too_few"] += 1
                continue
            event_id = metrics["event_id"]
            date_label = datetime.fromtimestamp(w_start, tz=timezone.utc).strftime("%Y-%m-%d")
            per_event_total[event_id] += 1
            per_date_total[date_label] += 1
            outcome_key = f"{event_id}|{metrics['condition_id']}|{metrics['token_id']}"
            if outcome_key not in per_outcome_meta:
                per_outcome_meta[outcome_key] = {
                    "event_id": event_id,
                    "label": metrics["label"],
                    "classification": cls,
                }
            else:
                # Для одного исхода берём самое частое встречающееся класса (обычно signal/premium)
                if cls != "neutral" and per_outcome_meta[outcome_key]["classification"] == "neutral":
                    per_outcome_meta[outcome_key]["classification"] = cls
            if cls == "signal":
                per_outcome_indices[outcome_key].append(idx)
                signal_wallets.update(metrics["buyer_wallets"])
            metrics.update(
                {
                    "window_index": idx,
                    "window_start": _iso(w_start),
                    "window_end": _iso(w_end),
                    "event_date": date_label,
                    "classification": cls,
                }
            )
            outcome_windows.append(metrics)
            classes[cls] += 1
            if cls == "signal":
                windows_with_signal.add(idx)
                per_event_signal[event_id] += 1
                per_date_signal[date_label] += 1

    signal_outcomes = set(per_outcome_indices)
    repeated = sum(1 for indices in per_outcome_indices.values() if len(indices) >= 2)
    longest_run = max((_max_consecutive_run(v) for v in per_outcome_indices.values()), default=0)

    return {
        "window_minutes": window_minutes,
        "min_fills": min_fills,
        "span": {
            "start": _iso(min(t.traded_at_ts for t in trades)),
            "end": _iso(max(t.traded_at_ts for t in trades)),
        },
        "n_windows": len(windows),
        "outcome_windows": len(outcome_windows),
        "classes": {
            "signal": classes["signal"],
            "price_shock": classes["price_shock"],
            "neutral": classes["neutral"],
            "too_few": classes["too_few"],
        },
        "windows_with_signal": len(windows_with_signal),
        "signal_outcomes": len(signal_outcomes),
        "repeated_outcomes": repeated,
        "longest_run": longest_run,
        "n_wallets_in_signal_windows": len(signal_wallets),
        "per_event": {
            evt: {"signal": per_event_signal[evt], "total": per_event_total[evt]}
            for evt in sorted(per_event_total)
        },
        "per_date": {
            d: {"signal": per_date_signal[d], "total": per_date_total[d]}
            for d in sorted(per_date_total)
        },
        "top_signal_outcomes": [
            {
                "event_id": ew["event_id"],
                "label": ew["label"],
                "condition_id": ew["condition_id"],
                "token_id": ew["token_id"],
                "window_start": ew["window_start"],
                "window_end": ew["window_end"],
                "n_buys": ew["n_buys"],
                "top_buyer_share": ew["top_buyer_share"],
                "move_pct": ew["move_pct"],
            }
            for ew in sorted(
                (ew for ew in outcome_windows if ew["classification"] == "signal"),
                key=lambda ew: (ew["buy_volume"], ew["window_start"]),
                reverse=True,
            )[:10]
        ],
    }
