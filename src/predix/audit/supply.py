from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .config import AuditConfig
from .http import HttpClient
from .polymarket import (
    buy_cost,
    depth_within,
    fetch_book,
    fetch_event_by_slug,
    fetch_price_history,
    fetch_series_events,
    summarize_event,
)
from .ranges import parse_range_label
from .timeutil import fmt_num, iso_utc, parse_utc

FIVE_CENTS = Decimal("0.05")


def _stats(values: list[float]) -> dict:
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return {"n": 0}

    def q(p: float) -> float:
        k = (len(vals) - 1) * p
        f = int(k)
        c = min(f + 1, len(vals) - 1)
        return vals[f] + (vals[c] - vals[f]) * (k - f)

    return {
        "n": len(vals),
        "min": vals[0],
        "p25": q(0.25),
        "median": q(0.5),
        "p75": q(0.75),
        "max": vals[-1],
        "mean": sum(vals) / len(vals),
    }


def _history_probe(ph: dict) -> dict:
    data = ph.get("data", []) if isinstance(ph, dict) else []
    return {
        "n": len(data),
        "first": data[0] if data else None,
        "last": data[-1] if data else None,
    }


def _snapshot_event(client: HttpClient, event: dict, cfg: AuditConfig, checked_at: str) -> dict:
    ranges = []
    for m in event["markets"]:
        row = {
            "label": m["label"],
            "market_id": m["market_id"],
            "volume": m["volume"],
            "accepting_orders": m["accepting_orders"],
            "fees_enabled": m["fees_enabled"],
            "yes": None,
            "no": None,
        }
        if m.get("token_yes"):
            try:
                book = fetch_book(client, m["token_yes"])
                best_ask = book["best_ask"]
                buys = {}
                for size in cfg.size_grid:
                    res = buy_cost(book["asks"], Decimal(size))
                    buys[str(size)] = {
                        "filled": str(res["filled"]),
                        "cost": str(res["cost"].quantize(Decimal("0.0001"))) if res["cost"] else "0",
                        "vwap": str(res["vwap"].quantize(Decimal("0.0001"))) if res["vwap"] else None,
                    }
                row["yes"] = {
                    "timestamp": book["timestamp"],
                    "hash": book["hash"],
                    "best_bid": str(book["best_bid"]) if book["best_bid"] is not None else None,
                    "best_ask": str(best_ask) if best_ask is not None else None,
                    "spread": str(best_ask - book["best_bid"])
                    if (best_ask is not None and book["best_bid"] is not None)
                    else None,
                    "n_bid_levels": len(book["bids"]),
                    "n_ask_levels": len(book["asks"]),
                    "ask_depth_5c": str(depth_within(book["asks"], best_ask, FIVE_CENTS)),
                    "buy": buys,
                }
            except Exception as exc:  # noqa: BLE001
                row["yes"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        if m.get("token_no"):
            try:
                book_no = fetch_book(client, m["token_no"])
                row["no"] = {
                    "best_bid": str(book_no["best_bid"]) if book_no["best_bid"] is not None else None,
                    "best_ask": str(book_no["best_ask"]) if book_no["best_ask"] is not None else None,
                    "ask_depth_5c": str(depth_within(book_no["asks"], book_no["best_ask"], FIVE_CENTS)),
                    "n_ask_levels": len(book_no["asks"]),
                }
            except Exception as exc:  # noqa: BLE001
                row["no"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        ranges.append(row)

    yes_ok = [r["yes"] for r in ranges if r["yes"] and "error" not in r["yes"]]
    both = [r for r in yes_ok if r["best_bid"] is not None and r["best_ask"] is not None]
    spreads = [float(r["spread"]) for r in both]
    depths = [float(r["ask_depth_5c"]) for r in yes_ok if r["best_ask"] is not None]
    total_ask_depth = sum(depths)
    return {
        "event_id": event["event_id"],
        "slug": event["slug"],
        "end_date": event["end_date"],
        "checked_at": checked_at,
        "ranges": ranges,
        "aggregate": {
            "n_ranges": len(ranges),
            "n_with_yes_book": len(yes_ok),
            "n_both_sides": len(both),
            "median_spread": _stats(spreads).get("median"),
            "ask_depth_5c_sum": total_ask_depth,
            "ask_depth_5c_median": _stats(depths).get("median"),
        },
    }


def run_supply_audit(
    client: HttpClient, cfg: AuditConfig, out_dir: Path, data_dir: Path
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    checked_at = iso_utc(now)

    raw_closed = fetch_series_events(
        client, cfg.series_id, closed=True, max_events=cfg.max_closed_events
    )
    raw_open = fetch_series_events(client, cfg.series_id, closed=False, max_events=40)
    closed = [summarize_event(e) for e in raw_closed]
    opened = [summarize_event(e) for e in raw_open]

    closed_dates = [
        parse_utc(ev["end_date"]).date().isoformat()
        for ev in closed
        if parse_utc(ev.get("end_date"))
    ]
    date_counter = Counter(closed_dates)
    first_date, last_date = (min(closed_dates), max(closed_dates)) if closed_dates else (None, None)

    markets_per_event = [len(ev["markets"]) for ev in closed]
    range_labels = [m["label"] for ev in closed for m in ev["markets"]]
    parsed_labels = sum(1 for lb in range_labels if parse_range_label(lb) is not None)
    unparsed_labels = sorted({lb for lb in range_labels if parse_range_label(lb) is None})

    event_volumes = [sum(m["volume"] for m in ev["markets"]) for ev in closed]
    market_volumes = [m["volume"] for ev in closed for m in ev["markets"]]
    event_liquidity = [sum(m["liquidity"] for m in ev["markets"]) for ev in closed]
    zero_volume_markets = sum(1 for v in market_volumes if v <= 0)

    durations = []
    start_hours = Counter()
    end_times = Counter()
    resolution_delays = []
    for ev in closed:
        s = parse_utc(ev.get("start_date"))
        e = parse_utc(ev.get("end_date"))
        c = parse_utc(ev.get("closed_time"))
        if s and e:
            durations.append((e - s).total_seconds() / 3600)
            start_hours[s.hour] += 1
            end_times[e.strftime("%H:%M")] += 1
        if e and c:
            resolution_delays.append((c - e).total_seconds() / 3600)

    # Текущий снимок стакана по ещё торгующемуся событию серии.
    trading = [ev for ev in opened if (parse_utc(ev.get("end_date")) or now) > now]
    chosen = (trading or opened or [None])[0]
    snapshot = _snapshot_event(client, chosen, cfg, checked_at) if chosen else None

    # Доступность истории цен: активный токен и старое событие из примера ТЗ.
    history: dict = {}
    if chosen and chosen["markets"]:
        mid = chosen["markets"][len(chosen["markets"]) // 2]
        token = mid.get("token_yes")
        if token:
            for bucket in (300, 3600):
                try:
                    ph = fetch_price_history(
                        client, token, interval="1d", bucket_seconds=bucket
                    )
                    history[f"active_1d_bucket_{bucket}"] = {
                        "range": mid["label"],
                        **_history_probe(ph),
                    }
                except Exception as exc:  # noqa: BLE001
                    history[f"active_1d_bucket_{bucket}"] = {"error": str(exc)[:200]}

    old_slug = "highest-temperature-in-nyc-on-february-19-2026"
    try:
        old_raw = fetch_event_by_slug(client, old_slug)
        if old_raw:
            old = summarize_event(old_raw)
            winners = [m for m in old["markets"] if m["winner"] == "YES"]
            if winners and winners[0].get("token_yes"):
                token = winners[0]["token_yes"]
                end_dt = parse_utc(old["end_date"])
                closed_dt = parse_utc(old["closed_time"]) or end_dt
                if end_dt and closed_dt:
                    start_ts = int((end_dt.timestamp() - 2 * 86400))
                    end_ts = int(closed_dt.timestamp() + 86400)
                    for bucket in (60, 300, 10800):
                        try:
                            ph = fetch_price_history(
                                client, token, start=start_ts, end=end_ts, bucket_seconds=bucket
                            )
                            key = f"old_2026_02_19_winner_bucket_{bucket}"
                            history[key] = {
                                "range": winners[0]["label"],
                                "window_utc": [
                                    iso_utc(datetime.fromtimestamp(start_ts, tz=timezone.utc)),
                                    iso_utc(datetime.fromtimestamp(end_ts, tz=timezone.utc)),
                                ],
                                **_history_probe(ph),
                            }
                        except Exception as exc:  # noqa: BLE001
                            history[f"old_winner_bucket_{bucket}"] = {"error": str(exc)[:200]}
    except Exception as exc:  # noqa: BLE001
        history["old_event_error"] = str(exc)[:200]

    summary = {
        "meta": {
            "checked_at": checked_at,
            "series_id": cfg.series_id,
            "series_slug": cfg.series_slug,
            "station_id": cfg.station_id,
            "timezone": cfg.timezone,
            "period_start_config": cfg.period_start.isoformat(),
            "closed_events_fetched": len(closed),
            "open_events_fetched": len(opened),
            "first_closed_date": first_date,
            "last_closed_date": last_date,
            "size_grid": cfg.size_grid,
            "decision_moments_local": cfg.decision_moments_local,
            "inclusion": cfg.inclusion,
            "exclusions": cfg.exclusions,
        },
        "ranges": {
            "total_markets": len(range_labels),
            "markets_per_event": _stats(markets_per_event),
            "labels_parsed": parsed_labels,
            "labels_total": len(range_labels),
            "labels_unparsed": unparsed_labels,
            "duplicate_event_dates": sorted(
                d for d, c in date_counter.items() if c > 1
            ),
        },
        "volume": {
            "event_volume": _stats(event_volumes),
            "market_volume": _stats(market_volumes),
            "total_closed_volume_usd": sum(event_volumes),
            "zero_volume_markets": zero_volume_markets,
            "zero_volume_share": (zero_volume_markets / len(market_volumes))
            if market_volumes
            else None,
            "event_liquidity": _stats(event_liquidity),
        },
        "timing": {
            "start_to_end_hours": _stats(durations),
            "start_utc_hours_top": start_hours.most_common(5),
            "end_utc_times_top": end_times.most_common(5),
            "resolution_delay_hours_after_end": _stats(resolution_delays),
            "start_after_end_count": sum(1 for x in durations if x < 0),
            "delay_over_72h_count": sum(1 for x in resolution_delays if x > 72),
        },
        "active_snapshot": snapshot,
        "history_availability": history,
    }
    (data_dir / "supply.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    md = _render_supply(summary)
    path = out_dir / "market_supply.md"
    path.write_text(md, encoding="utf-8")
    return path


def _render_supply(s: dict) -> str:
    meta = s["meta"]
    rg = s["ranges"]
    vol = s["volume"]
    tm = s["timing"]
    snap = s["active_snapshot"]
    hist = s["history_availability"]
    lines: list[str] = []
    add = lines.append

    add("# market_supply — инвентаризация рынков (этап 0, автоотчёт)")
    add("")
    add(f"- Дата и время проверки (UTC): {meta['checked_at']}")
    add("- Источники: Gamma API (`https://gamma-api.polymarket.com`), CLOB API "
        "(`https://clob.polymarket.com`), data-api v2 (`https://data-api.polymarket.com/v2`)")
    add(f"- Серия: `{meta['series_slug']}` (series_id={meta['series_id']}); "
        f"станция-кандидат {meta['station_id']}, часовой пояс {meta['timezone']}")
    add(f"- Период анализа: {meta['first_closed_date']} … {meta['last_closed_date']} "
        f"(закрытые события, всего {meta['closed_events_fetched']}); "
        f"открытых событий на момент проверки: {meta['open_events_fetched']}")
    add("- Моменты решения (локально): " + ", ".join(meta["decision_moments_local"]))
    add("- Сетка тестовых объёмов, шт: " + ", ".join(str(x) for x in meta["size_grid"]))
    add("- Критерии включения: " + "; ".join(meta["inclusion"]))
    add("- Ограничения: " + "; ".join(meta["exclusions"]))
    add("")

    add("## 1. Предложение событий и диапазонов")
    add("")
    add(f"- Уникальных закрытых событий: **{meta['closed_events_fetched']}**; "
        f"дат с дублирующимися событиями: {len(rg['duplicate_event_dates'])}")
    add(f"- Всего диапазонов (бинарных рынков) в закрытых событиях: **{rg['total_markets']}**")
    mpe = rg["markets_per_event"]
    add(f"- Диапазонов на событие: min {mpe.get('min')}, медиана {fmt_num(mpe.get('median'), 1)}, "
        f"p25 {fmt_num(mpe.get('p25'), 1)}, p75 {fmt_num(mpe.get('p75'), 1)}, max {mpe.get('max')}")
    add(f"- Подписи диапазонов распознаны парсером: {rg['labels_parsed']} из {rg['labels_total']}")
    if rg.get("labels_unparsed"):
        add("- Нераспознанные подписи (проверить вручную): "
            + "; ".join(f"`{x}`" for x in rg["labels_unparsed"][:10]))
    add("")

    add("## 2. Время жизни и расчёт")
    add("")
    d = tm["start_to_end_hours"]
    add(f"- От старта рынков (startDate) до endDate: медиана {fmt_num(d.get('median'), 1)} ч, "
        f"p25–p75 {fmt_num(d.get('p25'), 1)}–{fmt_num(d.get('p75'), 1)} ч, "
        f"min {fmt_num(d.get('min'), 1)} ч, max {fmt_num(d.get('max'), 1)} ч")
    add(f"- Время старта (UTC, час суток), топ: {tm['start_utc_hours_top']}")
    add(f"- Время endDate (UTC), топ: {tm['end_utc_times_top']}")
    rd = tm["resolution_delay_hours_after_end"]
    add(f"- Задержка закрытия (closedTime − endDate): медиана {fmt_num(rd.get('median'), 2)} ч, "
        f"p25–p75 {fmt_num(rd.get('p25'), 2)}–{fmt_num(rd.get('p75'), 2)} ч, "
        f"min {fmt_num(rd.get('min'), 2)} ч, max {fmt_num(rd.get('max'), 2)} ч")
    add(f"- Аномалии: startDate позже endDate у {tm.get('start_after_end_count', 0)} событий; "
        f"задержка закрытия >72 ч у {tm.get('delay_over_72h_count', 0)} событий")
    add("- Вывод: средства заморожены от покупки до closeTime; типичный срок блокировки "
        "складывается из времени до endDate и задержки закрытия (см. economics.md).")
    add("")

    add("## 3. Объём и ликвидность (по данным Gamma на момент проверки)")
    add("")
    ev = vol["event_volume"]
    mk = vol["market_volume"]
    add(f"- Объём закрытых событий, сумма по всем рынкам: ${fmt_num(vol['total_closed_volume_usd'], 0)}")
    add(f"- Объём события (сумма диапазонов): медиана ${fmt_num(ev.get('median'), 0)}, "
        f"p25–p75 ${fmt_num(ev.get('p25'), 0)}–${fmt_num(ev.get('p75'), 0)}, "
        f"среднее ${fmt_num(ev.get('mean'), 0)}, max ${fmt_num(ev.get('max'), 0)}")
    add(f"- Объём одного диапазона: медиана ${fmt_num(mk.get('median'), 0)}, "
        f"p25–p75 ${fmt_num(mk.get('p25'), 0)}–${fmt_num(mk.get('p75'), 0)}, max ${fmt_num(mk.get('max'), 0)}")
    add(f"- Диапазонов с нулевым объёмом: {vol['zero_volume_markets']} "
        f"({fmt_num((vol['zero_volume_share'] or 0) * 100, 1)}%)")
    liq = vol["event_liquidity"]
    add(f"- Суммарная ликвидность события (поле liquidity Gamma, последнее известное значение): "
        f"медиана ${fmt_num(liq.get('median'), 0)}, p25–p75 ${fmt_num(liq.get('p25'), 0)}–${fmt_num(liq.get('p75'), 0)}")
    add("- Ограничение: для закрытых событий liquidity/spread/bestBid из Gamma — последнее известное "
        "состояние, а не исторический ряд; использовать его как историческую глубину нельзя.")
    add("")

    add("## 4. Текущий снимок стакана (YES-токены, событие ещё торгуется)")
    add("")
    if snap:
        agg = snap["aggregate"]
        add(f"Событие: `{snap['slug']}` (event_id={snap['event_id']}), endDate={snap['end_date']}, "
            f"снимок {snap['checked_at']}")
        add("")
        add(f"- Диапазонов: {agg['n_ranges']}; с полученным стаканом YES: {agg['n_with_yes_book']}; "
            f"с обеими сторонами (bid и ask): {agg['n_both_sides']}")
        add(f"- Медианный спред (где есть обе стороны): {fmt_num(agg['median_spread'], 4)} $")
        add(f"- Суммарная глубина ask YES в пределах +5¢ от лучшего ask: {fmt_num(agg['ask_depth_5c_sum'], 1)} шт; "
            f"медиана по диапазонам: {fmt_num(agg['ask_depth_5c_median'], 1)} шт")
        add("")
        add("| Диапазон | bid YES | ask YES | спред, ¢ | ask YES ≤+5¢, шт | 25 шт: заполнено / стоимость $ / VWAP | "
            "100 шт: заполнено / стоимость $ / VWAP | bid NO | ask NO |")
        add("|---|---:|---:|---:|---:|---|---|---:|---:|")
        for r in snap["ranges"]:
            yes = r["yes"] or {}
            no = r["no"] or {}

            def cell(buy: dict | None) -> str:
                if not buy:
                    return "—"
                filled = buy["filled"]
                cost = buy["cost"]
                vwap = buy["vwap"]
                if Decimal(filled) == 0:
                    return "0 / — / —"
                return f"{filled} / {cost} / {vwap}"

            buys = yes.get("buy", {})
            spread_txt = fmt_num(float(yes["spread"]) * 100, 2) if yes.get("spread") else "—"
            add(
                f"| {r['label']} | {yes.get('best_bid') or '—'} | {yes.get('best_ask') or '—'} | "
                f"{spread_txt} | {fmt_num(float(yes.get('ask_depth_5c', 0)), 1)} | "
                f"{cell(buys.get('25'))} | {cell(buys.get('100'))} | "
                f"{no.get('best_bid') or '—'} | {no.get('best_ask') or '—'} |"
            )
        add("")
        add("- Примечание: это один момент времени; доля доступных рынков и спред в другие моменты "
            "по публичным данным не восстанавливается (истории L2-стаканов нет, см. раздел 5).")
    else:
        add("Нет открытых событий для снимка.")
    add("")

    add("## 5. Доступность истории цен и стаканов (проверено на живых запросах)")
    add("")
    add("API стакана `GET /book` возвращает только текущее состояние (timestamp, hash, bids, asks); "
        "исторического эндпоинта стаканов в документации не найдено. Для H3 историю придётся вести самим.")
    add("")
    add("| Проверка | Точка входа | Получено точек | Первая запись | Последняя запись |")
    add("|---|---|---|---|---|")
    for key, item in hist.items():
        if "error" in item:
            add(f"| {key} | — | ошибка: {item['error']} | — | — |")
            continue
        add(f"| {key} ({item.get('range', '—')}) | data-api v2 prices-history | {item['n']} | "
            f"{json.dumps(item['first'], ensure_ascii=False) if item['first'] else '—'} | "
            f"{json.dumps(item['last'], ensure_ascii=False) if item['last'] else '—'} |")
    add("")
    add("Ограничения хранения истории цен (из документации Polymarket на 2026-12-23): "
        "1-минутные данные — не менее 7 дней, 5-минутные — не менее 60 дней, "
        "30-минутные — не менее 90 дней, 3-часовые и 12-часовые — постоянно; "
        "CLOB `/prices-history` и data-api v1 отключены (HTTP 410), актуальны `/v2/*`.")
    add("")

    add("## 6. Примеры исходных записей")
    add("")
    if snap and snap["ranges"]:
        r0 = snap["ranges"][0]
        add("Фрагмент снимка стакана (первый диапазон):")
        add("```json")
        add(json.dumps({k: r0[k] for k in ("label", "market_id", "yes", "no")}, ensure_ascii=False, default=str)[:1200])
        add("```")
    for key, item in hist.items():
        if isinstance(item, dict) and item.get("first"):
            add(f"Пример точки истории цен `{key}`:")
            add("```json")
            add(json.dumps(item["first"], ensure_ascii=False))
            add("```")
            break
    add("")
    add("Сырые ответы сохранены в `data/raw/` (SHA-256 по содержимому, без перезаписи).")
    return "\n".join(lines) + "\n"
