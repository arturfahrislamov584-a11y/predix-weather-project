"""Агрегация публичных сделок по адресам (30-минутное окно).

Чистое ядро направления 03 «Wallet Analysis»: не читает базу и не пишет файлы,
принимает список сделок (dict или sqlite3.Row) и возвращает словарь с агрегатами.

Что считает:

- разделяет покупок и продажи (BUY/SELL), токены/исходы и рынки/события;
- удаляет повторно загруженные записи (одинаковые наборы полей), сохраняя разные
  исполнения одного и того же сеанса (одинаковые адрес/время, разные размер/цена);
- считает уникальных покупателей (адреса с заполненным wallet), объём, долю
  крупнейшего покупателя и остаток без него;
- отчёт о торговле без адреса отдельно от покупателей;
- признаки обрезанной выгрузки (лимит запрашиваемых сделок на условие) и пропуски
  по времени между сделками внутри окна;
- агрегаты без попыток установить личности владельцев.
"""
from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterable, Mapping, Sequence

FETCH_LIMIT_DEFAULT = 200  # лимит выгрузки данных по условию за запрос (limit=200)
DEFAULT_WINDOW_MINUTES = 30
GAP_FLAG_SECONDS = 15 * 60  # пропуск внутри окна, заслуживающий отметки


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dec(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d


def _ts(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        return int(value)
    text = str(value).strip()
    try:
        num = float(text)
    except ValueError:
        # Не число — попробуем разобрать ISO-время
        try:
            dt = parse_iso(text)
        except ValueError:
            return None
        return int(dt.timestamp())
    if num <= 0:
        return None
    return int(num)


def parse_iso(text: str) -> datetime:
    text = text.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _norm_wallet(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("none", "null", ""):
        return None
    return text.lower()


def _norm_side(value) -> str:
    text = str(value or "").strip().upper()
    if text in ("BUY", "BU", "P", "9"):
        return "BUY"
    if text in ("SELL", "SE", "S", "10"):
        return "SELL"
    return "UNKNOWN"


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Trade:
    """Одна сделка после приведения к общему виду."""

    event_id: str | None
    condition_id: str | None
    token_id: str | None
    outcome_id: str | None
    outcome_label: str | None
    side: str  # BUY | SELL | UNKNOWN
    size: Decimal
    price: Decimal | None
    spend: Decimal | None
    traded_at_ts: int
    wallet: str | None
    fetched_at: str | None
    trade_key: str | None = None

    @property
    def row_key(self) -> tuple:
        """Ключ для удаления повторно загруженных полей (не покупки за одно мгновение)."""
        return (
            self.condition_id,
            self.token_id,
            self.traded_at_ts,
            self.wallet,
            self.side,
            str(self.size),
            str(self.price) if self.price is not None else "",
        )


def row_to_trade(row: Mapping) -> Trade | None:
    """Приведение строки БД/JSON к Trade. Возвращает None, если время/размер нечитаемы."""
    ts = _ts(row.get("traded_at_ts", row.get("traded_at")))
    size = _dec(row.get("size"))
    if ts is None or size is None or size <= 0:
        return None
    price = _dec(row.get("price"))
    spend = (size * price) if price is not None else None
    return Trade(
        event_id=(str(row["event_id"]) if row.get("event_id") not in (None, "") else None),
        condition_id=(str(row["condition_id"]) if row.get("condition_id") not in (None, "") else None),
        token_id=(str(row["token_id"]) if row.get("token_id") not in (None, "") else None),
        outcome_id=(str(row["outcome_id"]) if row.get("outcome_id") not in (None, "") else None),
        outcome_label=(str(row["outcome_label"]) if row.get("outcome_label") not in (None, "") else None),
        side=_norm_side(row.get("side")),
        size=size,
        price=price,
        spend=spend,
        traded_at_ts=ts,
        wallet=_norm_wallet(row.get("wallet", row.get("proxy_wallet"))),
        fetched_at=(str(row["fetched_at"]) if row.get("fetched_at") not in (None, "") else None),
        trade_key=(str(row["trade_key"]) if row.get("trade_key") not in (None, "") else None),
    )


def dedupe_trades(trades: Iterable[Trade]) -> tuple[list[Trade], int]:
    """Удалить полностью одинаковые повторно загруженные записи.

    Разные исполнения одной транзакции (одинаковый wallet/время, но разные
    size/price) НЕ удаляются. Возвращает (сделки, число удаленных дублей).
    """
    seen: set[tuple] = set()
    kept: list[Trade] = []
    dropped = 0
    for t in trades:
        key = t.row_key
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        kept.append(t)
    return kept, dropped


def filter_window(trades: Sequence[Trade], as_of: datetime, window_minutes: int) -> tuple[list[Trade], datetime]:
    """Окно [as_of - window_minutes, as_of] (UTC)."""
    end = as_of
    start = end - timedelta(minutes=window_minutes)
    start_ts = start.timestamp()
    end_ts = end.timestamp()
    return [t for t in trades if start_ts <= t.traded_at_ts <= end_ts], start


def _share(part: Decimal, whole: Decimal) -> float | None:
    if whole <= 0 or part < 0:
        return None
    return float(part / whole)


def _max_gap_seconds(trades: Sequence[Trade]) -> tuple[int, int]:
    """Максимальный разрыв между соседними сделками (секунды, максимальный разрыв и число разрывов)."""
    if len(trades) < 2:
        return 0, 0
    ordered = sorted(trades, key=lambda t: t.traded_at_ts)
    gaps: list[int] = []
    for prev, cur in zip(ordered, ordered[1:]):
        gap = cur.traded_at_ts - prev.traded_at_ts
        if gap > 0:
            gaps.append(gap)
    if not gaps:
        return 0, 0
    return max(gaps), len(gaps)


def price_signal_from_trades(trades: Sequence[Trade]) -> dict | None:
    """Движение цены в окне по собственным сделкам (покупкам).

    Показывает, меняется ли цена в окне вместе с концентрацией покупок.
    Это расчёт по сделкам (implied), а не по биржевой книге — это честная
    оценка без внешних данных. Возвращает None, если нет покупок с ценой.
    """
    buys = [t for t in trades if t.side == "BUY" and t.price is not None]
    if not buys:
        return None
    ordered = sorted(buys, key=lambda t: t.traded_at_ts)
    first_p, last_p = ordered[0].price, ordered[-1].price
    prices = [t.price for t in buys]
    total_spend = sum((t.spend or Decimal(0) for t in buys), Decimal(0))
    total_size = sum((t.size for t in buys), Decimal(0))
    move_pct = (last_p - first_p) / first_p if first_p else None
    return {
        "price_first": first_p,
        "price_last": last_p,
        "move_pct": float(move_pct) if move_pct is not None else None,
        "spread": max(prices) - min(prices),
        "vwap": (total_spend / total_size) if total_size else None,
        "n_buys_with_price": len(buys),
    }


def analyze_outcome(trades: Sequence[Trade], *, fetch_limit: int = FETCH_LIMIT_DEFAULT) -> dict:
    """Агрегаты по одному исходу (одному токену/условию) за окно."""
    buys = [t for t in trades if t.side == "BUY"]
    sells = [t for t in trades if t.side == "SELL"]
    unknown = [t for t in trades if t.side == "UNKNOWN"]

    buy_volume = sum((t.size for t in buys), Decimal(0))
    sell_volume = sum((t.size for t in sells), Decimal(0))
    buy_spend = sum((t.spend for t in buys if t.spend is not None), Decimal(0))
    sell_spend = sum((t.spend for t in sells if t.spend is not None), Decimal(0))

    buyers = [t for t in buys if t.wallet]
    buyer_wallets = {t.wallet for t in buyers}
    volume_by_wallet: dict[str, Decimal] = {}
    fills_by_wallet: Counter[str] = Counter()
    for t in buyers:
        volume_by_wallet[t.wallet] = volume_by_wallet.get(t.wallet, Decimal(0)) + t.size
        fills_by_wallet[t.wallet] += 1

    top_wallet = max(volume_by_wallet, key=lambda w: volume_by_wallet[w], default=None)
    top_volume = volume_by_wallet.get(top_wallet, Decimal(0)) if top_wallet else Decimal(0)
    top_share = _share(top_volume, buy_volume)
    residual_volume = buy_volume - top_volume
    residual_wallets = buyer_wallets - {top_wallet}

    no_wallet_buy_fills = sum(1 for t in buys if not t.wallet)
    no_wallet_buy_volume = sum((t.size for t in buys if not t.wallet), Decimal(0))

    # Признаки обрезанной выгрузки / пропуски
    gap_max, gap_count = _max_gap_seconds(buys + sells)
    n_trades = len(trades)
    limit_hit = n_trades >= fetch_limit
    gap_flag = gap_max >= GAP_FLAG_SECONDS
    fetch_batches = len({t.fetched_at for t in trades if t.fetched_at})

    return {
        "n_trades": n_trades,
        "n_buys": len(buys),
        "n_sells": len(sells),
        "n_unknown_side": len(unknown),
        "buy_volume": buy_volume,
        "buy_spend": buy_spend,
        "sell_volume": sell_volume,
        "sell_spend": sell_spend,
        "n_buyers": len(buyer_wallets),
        "buyer_wallets": sorted(buyer_wallets),
        "top_buyer": (
            {
                "wallet": top_wallet,
                "share_of_buy_volume": top_share,
                "fills": fills_by_wallet[top_wallet],
                "volume": top_volume,
            }
            if top_wallet else None
        ),
        "residual": {
            "volume": residual_volume,
            "share_of_buy_volume": _share(residual_volume, buy_volume),
            "n_wallets": len(residual_wallets),
        },
        "no_wallet_buy_fills": no_wallet_buy_fills,
        "no_wallet_buy_volume": no_wallet_buy_volume,
        "price": price_signal_from_trades(trades),
        "no_wallet_total_volume": sum(
            (t.size for t in trades if not t.wallet), Decimal(0)
        ),
        "no_wallet_fills": sum(1 for t in trades if not t.wallet),
        "coverage": {
            "limit_hit": bool(limit_hit),
            "gap_max_seconds": gap_max,
            "gap_count": gap_count,
            "gap_flag": bool(gap_flag),
            "fetch_batches": fetch_batches,
            "fetch_limit": fetch_limit,
            "partial_window": bool(limit_hit),
        },
    }


def _outcome_key(t: Trade) -> str:
    return f"{t.condition_id or '?'}|{t.token_id or '?'}"


def _outcome_label(trades: Sequence[Trade]) -> str | None:
    for t in trades:
        if t.outcome_label:
            return t.outcome_label
    return None


def analyze(
    trades: Sequence[Trade],
    *,
    as_of: datetime,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    fetch_limit: int = FETCH_LIMIT_DEFAULT,
    market_price_by_token: Mapping[str, dict] | None = None,
) -> dict:
    """Общий анализ окна по всем событиям в списке сделок."""
    window, start = filter_window(trades, as_of, window_minutes)
    deduped, dropped = dedupe_trades(window)

    groups: dict[str, list[Trade]] = {}
    order: list[str] = []
    for t in deduped:
        key = _outcome_key(t)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(t)

    markets = market_price_by_token or {}
    outcomes_report = []
    for key in order:
        ts = groups[key]
        first = ts[0]
        agg = analyze_outcome(ts, fetch_limit=fetch_limit)
        agg.update(
            {
                "condition_id": first.condition_id,
                "token_id": first.token_id,
                "event_id": first.event_id,
                "outcome_id": first.outcome_id,
                "outcome_label": _outcome_label(ts),
                "n_trades_after_dedup": agg["n_trades"],
                "market_price": markets.get(first.token_id) if first.token_id else None,
            }
        )
        outcomes_report.append(agg)

    outcomes_report.sort(key=lambda o: o["buy_volume"], reverse=True)

    # Защита от случайного смешивания значений в ключах
    event_map: dict[str, list[dict]] = {}
    for o in outcomes_report:
        event_map.setdefault(o["event_id"] or "?", []).append(o)

    events = []
    for event_id, outs in event_map.items():
        total_buy = sum((o["buy_volume"] for o in outs), Decimal(0))
        total_sell = sum((o["sell_volume"] for o in outs), Decimal(0))
        total_spend = sum((o["buy_spend"] for o in outs), Decimal(0))
        wallets: set[str] = set()
        for o in outs:
            wallets.update(o["buyer_wallets"])
        n_trades = sum(o["n_trades"] for o in outs)
        events.append(
            {
                "event_id": event_id,
                "n_outcomes": len(outs),
                "n_trades": n_trades,
                "total_buy_volume": total_buy,
                "total_sell_volume": total_sell,
                "total_buy_spend": total_spend,
                "unique_buyers": len(wallets),
                "outcomes": outs,
            }
        )
    events.sort(key=lambda e: e["total_buy_volume"], reverse=True)

    total_buy_volume = sum((e["total_buy_volume"] for e in events), Decimal(0))
    total_sell_volume = sum((e["total_sell_volume"] for e in events), Decimal(0))
    total_buy_spend = sum((e["total_buy_spend"] for e in events), Decimal(0))
    total_buyers = set()
    for e in events:
        for o in e["outcomes"]:
            total_buyers.update(o["buyer_wallets"])
    no_wallet_fills = sum(
        o["no_wallet_fills"] for e in events for o in e["outcomes"]
    )
    no_wallet_volume = sum(
        o["no_wallet_total_volume"] for e in events for o in e["outcomes"]
    )

    return {
        "window": {
            "start": iso_z(start),
            "end": iso_z(as_of),
            "minutes": window_minutes,
        },
        "as_of": iso_z(as_of),
        "n_trades_after_dedup": len(deduped),
        "n_duplicates_dropped": dropped,
        "events": events,
        "outcomes_total": sum(e["n_outcomes"] for e in events),
        "total_buyers": len(total_buyers),
        "total_buy_volume": total_buy_volume,
        "total_sell_volume": total_sell_volume,
        "total_buy_spend": total_buy_spend,
        "no_wallet_fills": no_wallet_fills,
        "no_wallet_volume": no_wallet_volume,
        "fetch_limit": fetch_limit,
    }


# --------------------------------------------------------------------------- Pulse-формат


def pulse_events(report: Mapping) -> list[dict]:
    """События для связи с 02 «Market Pulse» (не зависит от реализации Pulse).

    Один элемент на (событие, исход, окно): агрегаты без идентификации адресов.
    """
    events = []
    for evt in report.get("events", []):
        for o in evt.get("outcomes", []):
            top = o.get("top_buyer")
            residual = o.get("residual", {})
            events.append(
                {
                    "kind": "wallet_purchase_window",
                    "event_id": evt["event_id"],
                    "condition_id": o["condition_id"],
                    "token_id": o["token_id"],
                    "outcome_id": o.get("outcome_id"),
                    "outcome_label": o.get("outcome_label"),
                    "window_start": report["window"]["start"],
                    "window_end": report["window"]["end"],
                    "window_minutes": report["window"]["minutes"],
                    "n_fills": o["n_trades"],
                    "n_buyers": o["n_buyers"],
                    "buy_volume": str(o["buy_volume"]),
                    "buy_spend": str(o["buy_spend"]),
                    "top_buyer_share_of_buy_volume": top.get("share_of_buy_volume") if top else None,
                    "top_buyer_fills": top.get("fills") if top else None,
                    "residual_volume": str(residual.get("volume")),
                    "residual_wallets": residual.get("n_wallets"),
                    "n_fills_without_wallet": o["no_wallet_buy_fills"],
                    "volume_without_wallet": str(o["no_wallet_buy_volume"]),
                    "limit_hit": o["coverage"]["limit_hit"],
                    "gap_flag": o["coverage"]["gap_flag"],
                    "gap_max_seconds": o["coverage"]["gap_max_seconds"],
                    "price_move_pct": (o.get("price") or {}).get("move_pct"),
                    "price_vwap": str((o.get("price") or {}).get("vwap")) if (o.get("price") or {}).get("vwap") is not None else None,
                    "market_price_move_pct": (o.get("market_price") or {}).get("move_pct"),
                }
            )
    events.sort(key=lambda e: (e["event_id"] or "", e["condition_id"] or ""))
    return events


# --------------------------------------------------------------------------- Форматирование


def _fmt_dec(v: Decimal | None) -> str:
    if v is None:
        return "—"
    return f"{v:,.2f}".replace(",", " ")


def _fmt_money(v: Decimal | None) -> str:
    if v is None:
        return "—"
    return f"{v:,.2f}$".replace(",", " ")


def _fmt_share(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v * 100:.1f}%"


def _fmt_move(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v * 100:+.1f}%"


def _fmt_time(epoch: int | None) -> str:
    if epoch is None:
        return "—"
    dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _short_wallet(wallet: str | None) -> str:
    if not wallet:
        return "—"
    if len(wallet) <= 18:
        return wallet
    return f"{wallet[:10]}…{wallet[-8:]}"


def _format_stability_section(stability: Mapping, *, is_demo: bool) -> list[str]:
    """Раздел отчёта: статистическая устойчивость сигнала по всем окнам периода."""
    span = stability.get("span") or {}
    classes = stability.get("classes") or {}
    lines: list[str] = []
    lines.append(f"## Статистическая устойчивость сигнала (окна по {stability['window_minutes']} мин)")
    lines.append("")
    lines.append(
        f"Период: {span.get('start')} — {span.get('end')}; "
        f"окон: {stability['n_windows']}, пар «исход × окно»: {stability['outcome_windows']}. "
        f"Сигнал считается при ≥ {stability['min_fills']} покупках в окне, доле крупнейшего ≥ 50% "
        f"и |движении цены| < 3%."
    )
    lines.append("")
    lines.append("| Класс | Пар «исход × окно» |")
    lines.append("|---|---:|")
    lines.append(f"| концентрация без скачка цены (signal) | {classes.get('signal', 0)} |")
    lines.append(f"| скачок цены ≥ 5% (price_shock) | {classes.get('price_shock', 0)} |")
    lines.append(f"| остальные (neutral) | {classes.get('neutral', 0)} |")
    lines.append(f"| мало покупок (< {stability['min_fills']}, too_few) | {classes.get('too_few', 0)} |")
    lines.append("")
    lines.append(f"- Окон с сигналом: {stability['windows_with_signal']} из {stability['n_windows']}")
    lines.append(f"- Разных исходов, отмеченных сигналом: {stability['signal_outcomes']}")
    lines.append(f"- Из них повторялись в ≥ 2 окнах: {stability['repeated_outcomes']}")
    lines.append(f"- Самая длинная серия подряд идущих окон одного исхода: {stability['longest_run']}")
    lines.append(f"- Разных адресов-покупателей в окнах с сигналом: {stability['n_wallets_in_signal_windows']} (только счётчик)")
    lines.append("")
    per_date = stability.get("per_date") or {}
    if per_date:
        lines.append("По датам (UTC):")
        lines.append("")
        lines.append("| Дата | Пар «исход × окно» | Из них signal |")
        lines.append("|---|---:|---:|")
        for d, v in per_date.items():
            lines.append(f"| {d} | {v['total']} | {v['signal']} |")
        lines.append("")
    per_event = stability.get("per_event") or {}
    if per_event:
        lines.append("По рынкам (только рынки с сигналом):")
        lines.append("")
        lines.append("| Рынок | Пар «исход × окно» | Из них signal |")
        lines.append("|---|---:|---:|")
        for evt, v in per_event.items():
            if v["signal"]:
                lines.append(f"| {evt} | {v['total']} | {v['signal']} |")
        lines.append("")
    top = stability.get("top_signal_outcomes") or []
    if top:
        lines.append("Крупнейшие по объёму сигнальные наблюдения:")
        lines.append("")
        lines.append("| Рынок | Исход | Окно (UTC) | Покупок | Доля макс. | Движение цены |")
        lines.append("|---|---|---|---:|---:|---:|")
        for t in top:
            lines.append(
                f"| {t['event_id']} | {t['label'] or '—'} | {t['window_start']} — {t['window_end']} | "
                f"{t['n_buys']} | {_fmt_share(t['top_buyer_share'])} | {_fmt_move(t['move_pct'])} |"
            )
        lines.append("")
    max_span_days = 0.0
    try:
        if span.get("start") and span.get("end"):
            s = parse_iso(span["start"])
            e = parse_iso(span["end"])
            max_span_days = (e - s).total_seconds() / 86400.0
    except Exception:
        max_span_days = 0.0
    if is_demo:
        lines.append("- **Демонстрационные данные (синтетика):** числа синтетические, не для выводов.")
    elif max_span_days < 7:
        lines.append(
            f"- **Ограничение периода:** доступно {max_span_days:.1f} сут — меньше недели. "
            "Это недостаточно для статистического вывода об устойчивости: числа показывают, "
            "как часто сигнал появляется в доступном периоде, а не доказанную закономерность."
        )
    else:
        lines.append(f"- Период: {max_span_days:.1f} сут — сравнение по нескольким дням, но всё равно наблюдение.")
    return lines


def format_report(
    report: dict,
    *,
    source_label: str,
    is_demo: bool,
    repro_cmd: str = "",
    stability: Mapping | None = None,
    batch_evidence: Mapping[str, Mapping] | None = None,
    pulse_cross_section: Sequence[str] | None = None,
) -> str:
    lines: list[str] = []
    mode_label = "ДЕМОНСТРАЦИОННЫЕ ДАННЫЕ" if is_demo else "РЕАЛЬНЫЕ ДАННЫЕ"
    lines.append("# Wallet Analysis · концентрация покупок по публичным адресам")
    lines.append("")
    lines.append(f"**Режим:** {mode_label} · **Источник:** `{source_label}`")
    lines.append(f"**Окно:** {report['window']['start']} — {report['window']['end']} ({report['window']['minutes']} мин, UTC)")
    lines.append(f"**Сделок после удаления дублей:** {report['n_trades_after_dedup']} (дублей удалено: {report['n_duplicates_dropped']})")
    lines.append("")
    lines.append("> Адреса — публичные биржевые кошельки, не личности. Все цифры — агрегаты, "
                 "не поиск владельца. Разные исполнения одной транзакции сохранены.")
    lines.append("")

    lines.append(f"## Итог по окну")
    lines.append("")
    lines.append(f"- Событий (рынков): {len(report['events'])}")
    lines.append(f"- Исходов: {report['outcomes_total']}")
    lines.append(f"- Уникальных покупателей (адресов с данными): {report['total_buyers']}")
    lines.append(f"- Объём покупок: {_fmt_dec(report['total_buy_volume'])} штук ({_fmt_money(report['total_buy_spend'])})")
    lines.append(f"- Объём продаж: {_fmt_dec(report['total_sell_volume'])} штук")
    if report["no_wallet_fills"]:
        lines.append(
            f"- Сделок без адреса: {report['no_wallet_fills']} "
            f"({_fmt_dec(report['no_wallet_volume'])} штук) — включены в объём, но НЕ в покупатели"
        )
    lines.append("")

    lines.append("## По рынкам и исходам")
    lines.append("")
    if not report["events"]:
        lines.append("_Окно пустое: сделок не найдено._")
    for evt in report["events"]:
        lines.append(f"### {evt['event_id']}")
        lines.append("")
        lines.append(f"- Исходов: {evt['n_outcomes']}")
        lines.append(f"- Покупки: {_fmt_dec(evt['total_buy_volume'])} ({_fmt_money(evt['total_buy_spend'])}) · "
                      f"продажи: {_fmt_dec(evt['total_sell_volume'])}")
        lines.append(f"- Уникальных покупателей в событии: {evt['unique_buyers']}")
        lines.append("")
        lines.append("| Исход / токен | Куп. | Адреса | Доля макс. | Остаток без него | Признаки |")
        lines.append("|---|---:|---:|---:|---:|---|")
        for o in evt["outcomes"]:
            label = o["outcome_label"] or o["outcome_id"] or o["token_id"] or "—"
            token = _short_wallet(o["token_id"])
            top = o["top_buyer"]
            top_pct = _fmt_share(top.get("share_of_buy_volume") if top else None)
            residual = o["residual"]
            if o["n_trades"] >= (o["coverage"]["fetch_limit"]):
                flag = "обрезание?"
            elif o["coverage"]["gap_flag"]:
                flag = "пропуски"
            else:
                flag = "—"
            lines.append(
                f"| {label} · `{token}` | {_fmt_dec(o['buy_volume'])} | {o['n_buyers']} | "
                f"{top_pct} | {_fmt_dec(residual['volume'])} ({_fmt_share(residual['share_of_buy_volume'])}, {residual['n_wallets']} адресов) | "
                f"{flag} |"
            )
        lines.append("")

    lines.append("## Детали по исходам")
    lines.append("")
    for evt in report["events"]:
        for o in evt["outcomes"]:
            label = o["outcome_label"] or o["outcome_id"] or o["token_id"] or "—"
            lines.append(f"### `{o['event_id']}` · {label}")
            lines.append("")
            lines.append(f"- Условие `{o['condition_id']}` · токен `{o['token_id']}` · исход `{o['outcome_id'] or '—'}`")
            lines.append(f"- Сделок в окне: {o['n_trades']} (покупок {o['n_buys']} · продаж {o['n_sells']} · без стороны {o['n_unknown_side']})")
            lines.append(f"- Объём покупок: {_fmt_dec(o['buy_volume'])} ({_fmt_money(o['buy_spend'])}) · продаж: {_fmt_dec(o['sell_volume'])}")
            lines.append(f"- Уникальных покупателей: {o['n_buyers']}")
            top = o["top_buyer"]
            if top:
                lines.append(
                    f"- Крупнейший покупатель: `{_short_wallet(top['wallet'])}` — "
                    f"{_fmt_share(top['share_of_buy_volume'])} объёма покупок, {top['fills']} исполнений, {_fmt_dec(top['volume'])} штук"
                )
            else:
                lines.append("- Крупнейший покупатель: — (нет подтверждённых адресов)")
            residual = o["residual"]
            lines.append(
                f"- Остаток без крупнейшего покупателя: {_fmt_dec(residual['volume'])} "
                f"({_fmt_share(residual['share_of_buy_volume'])}, {residual['n_wallets']} адресов)"
            )
            if o["no_wallet_buy_fills"]:
                lines.append(
                    f"- Без адреса: {o['no_wallet_buy_fills']} исполнений, {_fmt_dec(o['no_wallet_buy_volume'])} штук покупкой"
                    f" (в покупатели не входят)"
                )
            cov = o["coverage"]
            lines.append(
                f"- Покрытие: лимит {cov['fetch_limit']} (записей {o['n_trades']}) → "
                f"{'ОБРЕЗКА?' if cov['limit_hit'] else 'в пределе'}; пропуски {cov['gap_max_seconds']} с ({cov['gap_count']} раз)"
                f" → {'ПОДЪЁМ' if cov['gap_flag'] else 'в норме'}; батчей выгрузки: {cov['fetch_batches']}"
            )
            if batch_evidence is not None:
                ev = batch_evidence.get(o["condition_id"]) if o["condition_id"] else None
                if ev is not None:
                    lines.append(
                        f"- Выгрузка по условию: записей в базе {ev['rows']}, батчей {ev['batches']}, "
                        f"батчей с лимитом {cov['fetch_limit']}: {ev['capped_batches']}"
                    )
            if cov["partial_window"]:
                lines.append("  > Окно может быть неполным: сделок на условие не меньше лимита выгрузки (200).")
            if cov["gap_flag"]:
                lines.append("  > Внутри окна есть разрыв длиннее 15 минут — часть окна могла быть потеряна.")
            lines.append("")

    lines.append("## Признаки обрезанной выгрузки и пропуски")
    lines.append("")
    truncated = [o for e in report["events"] for o in e["outcomes"] if o["coverage"]["limit_hit"]]
    gaps = [o for e in report["events"] for o in e["outcomes"] if o["coverage"]["gap_flag"]]
    if not truncated and not gaps:
        lines.append("Признаков обрезки и длинных пропусков внутри окна нет. Покрытие стоит всё равно "
                     "проверить по истории загрузок — выгрузка ограничена 200 сделками на условие за запрос;"
                     " окно считается полным только если записей в нём меньше лимита.")
    else:
        if truncated:
            lines.append("**Возможна обрезка (записей не меньше лимита выгрузки):**")
            for o in truncated:
                lines.append(f"- `{o['event_id']}` · {o['outcome_label'] or o['condition_id']}: {o['n_trades']} записей")
        if gaps:
            lines.append("**Длинные пропуски внутри окна (>= 15 минут):**")
            for o in gaps:
                lines.append(f"- `{o['event_id']}` · {o['outcome_label'] or o['condition_id']}: разрыв до {o['coverage']['gap_max_seconds']} с")
    if batch_evidence is not None:
        capped_conditions = {
            cid: ev for cid, ev in batch_evidence.items() if ev.get("capped_batches", 0) > 0
        }
        lines.append("")
        lines.append("**Фактическая выгрузка по базе (все батчи условия, не только окно):**")
        if capped_conditions:
            lines.append(
                f"Условий с батчами, дошедшими до лимита выгрузки: {len(capped_conditions)} "
                f"(такие окна могли потерять более старые сделки):"
            )
            for cid, ev in sorted(capped_conditions.items(), key=lambda kv: kv[1]["capped_batches"], reverse=True)[:15]:
                lines.append(
                    f"- `{cid}`: записей {ev['rows']}, батчей {ev['batches']}, "
                    f"с лимитом {ev['capped_batches']}, максимум записей в батче {ev['max_batch_rows']}"
                )
        else:
            lines.append("Батчей, дошедших до лимита выгрузки, нет — по видимым данным обрезка не наблюдалась.")
    lines.append("")

    lines.append("## Сравнение с движением цены")
    lines.append("")
    lines.append("Показывает, зажигается ли признак концентрации покупателей там, где цена не двигается — "
                 "это и есть вопрос, добавляет ли он информацию сверх обычного скачка цены. "
                 "Движение цены считается по сделкам (implied, не биржевая книга), "
                 "плюс по снимкам книг, если они доступны.")
    lines.append("")
    lines.append("| Исход | Движение цены (сделки) | Движение цены (рынок) | Доля крупнейшего | Отметка |")
    lines.append("|---|---:|---:|---:|---|")
    extra_signal = 0
    redundant = 0
    neutral = 0
    for e in report["events"]:
        for o in e["outcomes"]:
            if not o["buy_volume"]:
                continue
            label = o["outcome_label"] or o["outcome_id"] or o["token_id"] or "—"
            p = o.get("price")
            move = p.get("move_pct") if p else None
            mp = o.get("market_price")
            market_move = mp.get("move_pct") if mp else None
            top = o["top_buyer"]
            top_share = top.get("share_of_buy_volume") if top else None
            move_text = _fmt_move(move)
            market_text = _fmt_move(market_move) if market_move is not None else "—"
            # Честная отметка: без гипотез о причине, только констатация
            if move is not None and abs(move) >= 0.05:
                note = "скачок цены"
                redundant += 1
            elif top_share is not None and top_share >= 0.5 and (move is None or abs(move) < 0.03):
                note = "концентрация без скачка цены"
                extra_signal += 1
            else:
                note = "—"
                neutral += 1
            lines.append(f"| {label} | {move_text} | {market_text} | {_fmt_share(top_share)} | {note} |")
    lines.append("")
    lines.append(f"- Индикаторов концентрации без скачка цены (доля крупнейшего ≥ 50%, движение < 3%): {extra_signal}")
    lines.append(f"- Измерений со скачком цены ≥ 5% (совпадают): {redundant}")
    lines.append(f"- Остальные исходы: {neutral}")
    if extra_signal:
        lines.append("- **Сигнал концентрации в этих случаях — кандидат сверх обычного скачка цены**, но это "
                     "наблюдение, не доказанный альфа-источник. Нужны снимки Pulse и более длинный период.")
    lines.append("")

    if stability is not None:
        lines.extend(_format_stability_section(stability, is_demo=is_demo))
        lines.append("")

    if pulse_cross_section:
        lines.extend(pulse_cross_section)

    lines.append("## Ограничения и воспроизведение")
    lines.append("")
    lines.append(f"- **Источник:** `{source_label}` — сделки `market_trades` (UTC, время сделки `traded_at_ts`).")
    lines.append(f"- **Период:** окно {report['window']['start']} — {report['window']['end']} ({report['window']['minutes']} мин).")
    lines.append("- **Ограничения:**")
    lines.append("  - выгрузка данных ограничена 200 сделками на условие за запрос; окно может быть неполным;")
    lines.append("  - адрес — публичный биржевой кошелёк, не личность; цифры — агрегаты;")
    lines.append("  - покрытие окна проверяется по числу записей и разрывам внутри окна, а не по истории загрузок;")
    lines.append("  - разные исполнения одной транзакции сохраняются — они не схлопываются в один счётчик;")
    lines.append("  - устойчивость сигнала считается по непересекающимся окнам всего периода; доступный период "
                 "короче недели — это наблюдение, а не статистический вывод.")
    if repro_cmd:
        lines.append(f"- **Команда воспроизведения:** `{repro_cmd}`")
    lines.append("")

    lines.append("## Связь с Pulse (02 Market Pulse)")
    lines.append("")
    lines.append("Формат события — `kind: wallet_purchase_window`, один элемент на событие/исход/окно; "
                 "см. `projects/03-wallet-analysis/INTEGRATION.md`. Адреса передаются только в виде "
                 "агрегатов (доля крупнейшего покупателя, остаток), не как список адресов.")
    lines.append("")
    lines.append("Сигнал «концентрация без скачка цены» — дополнение к Pulse, а не его замена: Pulse "
                 "ловит скачки цены по снимкам книг, а здесь считается концентрация и implied-движение "
                 "по сделкам. Сопоставление — по `event_id` + `token_id` + окну (раздел выше): на доступном "
                 "периоде сигнальные окна 03 не пересеклись с эпизодами 02 — эпизоды 02 попадали в окна "
                 "со скачком цены (`price_shock`), малым числом покупок или без сделок. Повторный счёт "
                 "одного и того же движения цены как двух подтверждений недопустим. См. `reports/research/pulse/` "
                 "(реальный прогон 02: 24 рынка, 52 эпизода, вердикт `no_stable_advantage`).")
    lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def report_console_summary(report: dict, *, is_demo: bool) -> str:
    mode = "ДЕМО" if is_demo else "РЕАЛЬНЫЕ"
    lines = [
        f"Режим: {mode} · окно {report['window']['start']} → {report['window']['end']}",
        f"Сделок: {report['n_trades_after_dedup']} (дублей удалено {report['n_duplicates_dropped']}) · "
        f"покупателей: {report['total_buyers']} · покупок: {_fmt_dec(report['total_buy_volume'])}",
    ]
    for evt in report["events"][:8]:
        lines.append(f"  {evt['event_id']}: {_fmt_dec(evt['total_buy_volume'])} штук / {evt['unique_buyers']} адресов")
    return "\n".join(lines)
