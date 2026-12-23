from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any

from .http import HttpClient, HttpError

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
DATA_API = "https://data-api.polymarket.com"


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _float(value: Any) -> float | None:
    dec = _dec(value)
    return float(dec) if dec is not None else None


def json_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return val if isinstance(val, list) else []
    return []


def outcome_winner(market: dict) -> str | None:
    """Вернуть 'YES'/'NO' по outcomePrices закрытого рынка или None при неопределённости."""
    outcomes = json_list(market.get("outcomes"))
    prices = json_list(market.get("outcomePrices"))
    if len(prices) != len(outcomes) or not outcomes:
        return None
    winners = [str(o) for o, p in zip(outcomes, prices) if _dec(p) == Decimal(1)]
    if len(winners) == 1:
        return winners[0].upper()
    return None


def summarize_market(market: dict) -> dict:
    tokens = json_list(market.get("clobTokenIds"))
    fee = market.get("feeSchedule") or {}
    return {
        "market_id": str(market.get("id")),
        "slug": market.get("slug"),
        "label": market.get("groupItemTitle") or market.get("question"),
        "question": market.get("question"),
        "condition_id": market.get("conditionId"),
        "token_yes": tokens[0] if len(tokens) > 0 else None,
        "token_no": tokens[1] if len(tokens) > 1 else None,
        "volume": _float(market.get("volumeNum", market.get("volume"))) or 0.0,
        "liquidity": _float(market.get("liquidityNum", market.get("liquidity"))) or 0.0,
        "spread": _float(market.get("spread")),
        "best_bid": _float(market.get("bestBid")),
        "best_ask": _float(market.get("bestAsk")),
        "tick_size": _float(market.get("orderPriceMinTickSize")),
        "min_order_size": _float(market.get("orderMinSize")),
        "fees_enabled": bool(market.get("feesEnabled", False)),
        "fee_rate": _float(fee.get("rate")),
        "fee_taker_only": fee.get("takerOnly"),
        "fee_rebate_rate": _float(fee.get("rebateRate")),
        "neg_risk": bool(market.get("negRisk", False)),
        "accepting_orders": bool(market.get("acceptingOrders", False)),
        "closed": bool(market.get("closed", False)),
        "winner": outcome_winner(market),
        "resolution_source": market.get("resolutionSource"),
        "uma_end_date": market.get("umaEndDate"),
    }


def summarize_event(event: dict) -> dict:
    markets = [summarize_market(m) for m in event.get("markets", [])]
    sources = {m["resolution_source"] for m in markets if m.get("resolution_source")}
    return {
        "event_id": str(event.get("id")),
        "slug": event.get("slug"),
        "title": event.get("title"),
        "start_date": event.get("startDate"),
        "end_date": event.get("endDate"),
        "closed": bool(event.get("closed")),
        "closed_time": event.get("closedTime"),
        "description": event.get("description") or "",
        "resolution_source": next(iter(sources)) if len(sources) == 1 else (sources or None),
        "markets": markets,
    }


def fetch_events_page(
    client: HttpClient,
    *,
    series_id: int,
    closed: bool,
    offset: int,
    limit: int = 50,
    order: str = "endDate",
    ascending: bool = False,
) -> list[dict]:
    params = {
        "series_id": series_id,
        "limit": limit,
        "closed": str(closed).lower(),
        "order": order,
        "ascending": str(ascending).lower(),
        "offset": offset,
    }
    try:
        data, _ = client.get_json(f"{GAMMA}/events", params, category="polymarket/gamma_events")
    except HttpError as exc:
        # Эмпирически (2026-12-23) Gamma отвечает 406 Not Acceptable на limit >= 100.
        if exc.status == 406 and limit > 10:
            return fetch_events_page(
                client, series_id=series_id, closed=closed, offset=offset,
                limit=10, order=order, ascending=ascending,
            )
        raise
    return data if isinstance(data, list) else []


def fetch_series_events(
    client: HttpClient,
    series_id: int,
    *,
    closed: bool,
    max_events: int = 1000,
    page_size: int = 50,
) -> list[dict]:
    events: list[dict] = []
    offset = 0
    while len(events) < max_events:
        page = fetch_events_page(
            client, series_id=series_id, closed=closed, offset=offset, limit=page_size
        )
        if not page:
            break
        events.extend(page)
        offset += len(page)
        if len(page) < 10:
            break
    return events[:max_events]


def fetch_event_by_slug(client: HttpClient, slug: str) -> dict | None:
    data, _ = client.get_json(
        f"{GAMMA}/events", {"slug": slug}, category="polymarket/gamma_events"
    )
    if isinstance(data, list) and data:
        return data[0]
    return None


def parse_book(raw: dict) -> dict:
    def norm(levels: list[dict]) -> list[dict]:
        out = []
        for lv in levels:
            price = _dec(lv.get("price"))
            size = _dec(lv.get("size"))
            if price is not None and size is not None:
                out.append({"price": price, "size": size})
        return out

    bids = sorted(norm(raw.get("bids", [])), key=lambda x: x["price"], reverse=True)
    asks = sorted(norm(raw.get("asks", [])), key=lambda x: x["price"])
    return {
        "timestamp": raw.get("timestamp"),
        "hash": raw.get("hash"),
        "bids": bids,
        "asks": asks,
        "best_bid": bids[0]["price"] if bids else None,
        "best_ask": asks[0]["price"] if asks else None,
        "min_order_size": _dec(raw.get("min_order_size")),
        "tick_size": _dec(raw.get("tick_size")),
        "neg_risk": raw.get("neg_risk"),
        "last_trade_price": _dec(raw.get("last_trade_price")),
    }


def fetch_book(client: HttpClient, token_id: str) -> dict:
    raw, _ = client.get_json(
        f"{CLOB}/book", {"token_id": token_id}, category="polymarket/clob_book"
    )
    return parse_book(raw)


def fetch_price_history(client: HttpClient, token_id: str, **params) -> dict:
    query = {"token_id": token_id, **params}
    data, _ = client.get_json(
        f"{DATA_API}/v2/prices-history", query, category="polymarket/prices_history"
    )
    return data if isinstance(data, dict) else {"data": [], "pagination": {}}


def fetch_trades(client: HttpClient, condition_id: str, limit: int = 100) -> list[dict]:
    data, _ = client.get_json(
        f"{DATA_API}/v2/trades",
        {"condition": condition_id, "limit": limit},
        category="polymarket/trades",
    )
    if isinstance(data, dict):
        return data.get("data", [])
    return data if isinstance(data, list) else []


def buy_cost(asks: list[dict], size: Decimal, limit_price: Decimal | None = None) -> dict:
    """Проход по ask от низкой цены к высокой для покупки ``size`` (как в разделе 8.1 ТЗ)."""
    filled = Decimal(0)
    cost = Decimal(0)
    used: list[tuple[Decimal, Decimal]] = []
    for lv in asks:
        if filled >= size:
            break
        if limit_price is not None and lv["price"] > limit_price:
            break
        take = min(lv["size"], size - filled)
        if take <= 0:
            continue
        filled += take
        cost += take * lv["price"]
        used.append((lv["price"], take))
    return {
        "filled": filled,
        "cost": cost,
        "vwap": (cost / filled) if filled else None,
        "levels": used,
        "unfilled": size - filled,
    }


def depth_within(asks: list[dict], best_ask: Decimal | None, money: Decimal) -> Decimal:
    if best_ask is None:
        return Decimal(0)
    limit = best_ask + money
    return sum((lv["size"] for lv in asks if lv["price"] <= limit), Decimal(0))
