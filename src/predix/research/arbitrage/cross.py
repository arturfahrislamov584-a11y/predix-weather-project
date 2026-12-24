"""Межплощадочное сопоставление (Polymarket ↔ Kalshi) — 06 «Arbitrage».

Два независимых этапа:

1. ``match_venues`` — явный чек-лист эквивалентности событий/контрактов:
   станция, дата/время окончания, единицы, точность, агрегация, граница дня,
   источник расчёта, политика отмены, разбиение и сетка диапазонов, статус
   правил на обеих площадках. ``verified`` истинно только если КАЖДЫЙ пункт
   подтверждён; статус ``RULES_VERIFIED`` код никогда не выставляет — он
   берётся из профиля/входных данных площадки.

2. ``cross_venue_scan`` — стоимость двух направлений (YES на A + NO на B и
   YES на B + NO на A) по уровням ask с комиссиями и частичным заполнением.
   Сравнение с выплатой помечается как заблокированное, если сопоставление не
   подтверждено, комиссии неизвестны или кавычки не синхронны.

В базе ``data/predix.db`` сейчас есть только Polymarket (см.
``venue_inventory`` / ``cross_venue_availability``); поэтому реальный
межплощадочный расчёт не выполняется — модуль готовит проверки, расчёт и
честно сообщает об отсутствии данных Kalshi. Демо-пример синтетический.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from ...audit.polymarket import buy_cost
from ...execution.costs import taker_fee
from ...rules.partition import check_partition
from .core import AskLevel, OutcomeBook, OutcomeSpec, book_from_snapshot, spec_from_row, _parse_fetched_at


# --------------------------------------------------------------------------- вход

@dataclass
class VenueMarket:
    """Событие площадки в объёме, нужном для сопоставления и проверки условий."""
    venue: str
    event_id: str
    title: str
    station_id: str | None = None
    end_at: str | None = None
    rules_status: str | None = None
    outcomes: list[OutcomeSpec] = field(default_factory=list)
    aggregation: str | None = None
    day_boundary: str | None = None
    unit: str | None = None
    precision: int | None = None
    resolution_source: str | None = None
    void_policy: str | None = None


@dataclass
class LegQuote:
    """Кавычки одной стороны контракта на площадке (YES или NO)."""
    venue: str
    side: str
    asks: list[AskLevel]
    fee_rate: Decimal | None
    min_order_size: Decimal | None = None


# --------------------------------------------------------------------------- сопоставление

def _norm_text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def _norm_end_at(value) -> str | None:
    dt = _parse_fetched_at(value)
    if dt is None:
        return _norm_text(value)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bracket_key(o: OutcomeSpec):
    lo = o.lower if o.lower is None else Decimal(o.lower).normalize()
    hi = o.upper if o.upper is None else Decimal(o.upper).normalize()
    return (lo, bool(o.lower_inclusive), hi, bool(o.upper_inclusive))


def _bracket_label(key) -> str:
    lo, lo_inc, hi, hi_inc = key
    left = "(" if not lo_inc else "["
    right = ")" if not hi_inc else "]"
    lo_txt = "-inf" if lo is None else str(lo)
    hi_txt = "+inf" if hi is None else str(hi)
    return f"{left}{lo_txt}, {hi_txt}{right}"


def match_venues(a: VenueMarket, b: VenueMarket) -> dict:
    """Чек-лист эквивалентности двух событий разных площадок.

    Возвращает dict с checks (name/status/detail), verified, blockers,
    warnings, bracket_map. Статусы: ok / fail / unknown. verified=True только
    при всех ok.
    """
    checks: list[dict] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    def compare_text(name: str, x, y) -> None:
        if x is None or y is None:
            add(name, "unknown", f"нет данных: A={x!r}, B={y!r}")
        elif x == y:
            add(name, "ok", f"{x}")
        else:
            add(name, "fail", f"A={x!r} != B={y!r}")

    # Разные площадки.
    if _norm_text(a.venue) and _norm_text(b.venue) and _norm_text(a.venue) != _norm_text(b.venue):
        add("venues_differ", "ok", f"{a.venue} vs {b.venue}")
    else:
        add("venues_differ", "fail", f"A={a.venue!r}, B={b.venue!r} (нужны разные площадки)")

    compare_text("station", _norm_text(a.station_id), _norm_text(b.station_id))
    compare_text("end_at", _norm_end_at(a.end_at), _norm_end_at(b.end_at))
    compare_text("aggregation", _norm_text(a.aggregation), _norm_text(b.aggregation))
    compare_text("day_boundary", _norm_text(a.day_boundary), _norm_text(b.day_boundary))
    compare_text("unit", _norm_text(a.unit), _norm_text(b.unit))
    compare_text(
        "resolution_source",
        _norm_text(a.resolution_source), _norm_text(b.resolution_source),
    )
    compare_text("void_policy", _norm_text(a.void_policy), _norm_text(b.void_policy))

    if a.precision is None or b.precision is None:
        add("precision", "unknown", f"A={a.precision!r}, B={b.precision!r}")
    elif a.precision == b.precision:
        add("precision", "ok", str(a.precision))
    else:
        add("precision", "fail", f"A={a.precision} != B={b.precision}")

    # Разбиения каждого события.
    part_issues_a = check_partition([o.to_domain_outcome() for o in a.outcomes], a.precision or 0)
    part_issues_b = check_partition([o.to_domain_outcome() for o in b.outcomes], b.precision or 0)
    if part_issues_a or part_issues_b:
        add(
            "partitions", "fail",
            f"A: {part_issues_a or 'ok'}; B: {part_issues_b or 'ok'}",
        )
    else:
        add("partitions", "ok", f"A: {len(a.outcomes)} исходов, B: {len(b.outcomes)}")

    # Совпадение сетки диапазонов.
    keys_a = {_bracket_key(o): o.outcome_id for o in a.outcomes}
    keys_b = {_bracket_key(o): o.outcome_id for o in b.outcomes}
    bracket_map: dict[str, str] = {}
    if not keys_a or not keys_b:
        add("brackets", "fail", "пустой набор исходов")
    elif set(keys_a) == set(keys_b):
        bracket_map = {keys_a[k]: keys_b[k] for k in keys_a}
        add("brackets", "ok", f"{len(keys_a)} диапазонов совпадают")
    else:
        only_a = sorted(_bracket_label(k) for k in set(keys_a) - set(keys_b))
        only_b = sorted(_bracket_label(k) for k in set(keys_b) - set(keys_a))
        add("brackets", "fail", f"только A: {only_a}; только B: {only_b}")

    # Правила обеих площадок: только из источника, не выставляем сами.
    for label, market in (("a", a), ("b", b)):
        status = (market.rules_status or "unknown").upper()
        if status == "RULES_VERIFIED":
            add(f"rules_{label}", "ok", f"{market.venue}: RULES_VERIFIED")
        else:
            add(
                f"rules_{label}", "fail",
                f"{market.venue}: status={status} (нужен RULES_VERIFIED; вручную не выставляется)",
            )

    blockers = [
        f"{c['name']}: {c['detail']}" for c in checks if c["status"] != "ok"
    ]
    warnings = [
        f"{c['name']}: {c['detail']}" for c in checks if c["status"] == "unknown"
    ]
    verified = all(c["status"] == "ok" for c in checks)
    return {
        "verified": verified,
        "checks": checks,
        "blockers": blockers,
        "warnings": warnings,
        "bracket_map": bracket_map,
    }


# --------------------------------------------------------------------------- расчёт

def _leg_fill(leg: LegQuote, q: Decimal) -> dict:
    if leg.side not in ("YES", "NO"):
        raise ValueError(f"side must be YES or NO, got {leg.side!r}")
    below_min = leg.min_order_size is not None and q < leg.min_order_size
    if below_min:
        return {
            "venue": leg.venue, "side": leg.side,
            "filled": Decimal(0), "unfilled": q,
            "cost_pre_fee": Decimal(0), "fee": Decimal(0),
            "total_cost": Decimal(0), "vwap": None,
            "levels": 0, "fee_known": leg.fee_rate is not None,
            "below_min": True,
            "skipped_reason": f"q={q} below minimum order {leg.min_order_size}",
        }
    asks = [{"price": lv.price, "size": lv.size} for lv in leg.asks]
    res = buy_cost(asks, q)
    fee = Decimal(0)
    if leg.fee_rate is not None:
        for price, take in res["levels"]:
            fee += taker_fee(take, price, leg.fee_rate)
    total = res["cost"] + fee
    return {
        "venue": leg.venue, "side": leg.side,
        "filled": res["filled"], "unfilled": res["unfilled"],
        "cost_pre_fee": res["cost"], "fee": fee,
        "total_cost": total, "vwap": res["vwap"],
        "levels": len(res["levels"]), "fee_known": leg.fee_rate is not None,
        "below_min": False, "skipped_reason": None,
    }


def cross_direction(
    yes_leg: LegQuote,
    no_leg: LegQuote,
    size,
    *,
    match_verified: bool,
    blockers: list[str] | None = None,
) -> dict:
    """Одно направление: купить YES на одной площадке и NO на другой.

    Если события строго противоположны и сопоставление подтверждено, каждая
    парная единица выплачивает 1. Если правила могут разойтись — возможен
    сценарий, где обе позиции проигрывают (выплата 0). Частичное заполнение
    оставляет нехеджированный остаток.
    """
    q = Decimal(str(size))
    yes = _leg_fill(yes_leg, q)
    no = _leg_fill(no_leg, q)
    total_cost = yes["total_cost"] + no["total_cost"]
    hedged = min(yes["filled"], no["filled"])
    unhedged_yes = yes["filled"] - hedged
    unhedged_no = no["filled"] - hedged

    fees_known = yes["fee_known"] and no["fee_known"]
    all_blockers = list(blockers or [])
    if not match_verified:
        all_blockers.append("сопоставление не подтверждено (match_venues.verified=False)")
    if not fees_known:
        for item in (yes, no):
            if not item["fee_known"]:
                all_blockers.append(f"{item['venue']}: unknown fee rate ({item['side']})")

    comparison_blocked = bool(all_blockers)
    if match_verified:
        worst_payout = hedged
        best_payout = max(yes["filled"], no["filled"])
    else:
        # Правила не подтверждены: возможен проигрыш обеих позиций.
        worst_payout = Decimal(0)
        best_payout = max(yes["filled"], no["filled"])

    explicit_edge = (hedged - total_cost) if not comparison_blocked else None
    return {
        "size": q,
        "yes": yes,
        "no": no,
        "total_cost": total_cost,
        "total_cost_pre_fee": yes["cost_pre_fee"] + no["cost_pre_fee"],
        "total_fee": yes["fee"] + no["fee"],
        "hedged_size": hedged,
        "unhedged_yes": unhedged_yes,
        "unhedged_no": unhedged_no,
        "worst_payout": worst_payout,
        "best_payout": best_payout,
        "worst_profit": worst_payout - total_cost,
        "best_profit": best_payout - total_cost,
        "explicit_edge": explicit_edge,
        "explicit_edge_pct_of_cost": (
            explicit_edge / total_cost * 100
            if explicit_edge is not None and total_cost > 0 else None
        ),
        "comparison_blocked": comparison_blocked,
        "blockers": all_blockers,
    }


def cross_venue_scan(
    venue_a: str,
    venue_b: str,
    *,
    a_yes_asks,
    a_no_asks,
    b_yes_asks,
    b_no_asks,
    a_fee_rate,
    b_fee_rate,
    size,
    match_verdict: dict | None = None,
    a_min_order_size=None,
    b_min_order_size=None,
    quote_skew_seconds: float | None = None,
    tolerance_seconds: float = 1.0,
) -> dict:
    """Оба направления межплощадочного арбитража для одной пары контрактов.

    Кавычки — списки AskLevel (или пары (price, size)). Комиссии — Decimal или
    None (неизвестная комиссия блокирует сравнение, а не подменяется нулём).
    ``quote_skew_seconds`` — расхождение времени кавычек площадок; больше
    допуска блокирует расчёт.
    """
    q = Decimal(str(size))

    def _asks(items) -> list[AskLevel]:
        out = []
        for item in items:
            if isinstance(item, AskLevel):
                out.append(item)
            else:
                price, sz = item
                out.append(AskLevel(Decimal(str(price)), Decimal(str(sz))))
        return out

    def _fee(value):
        return None if value is None else Decimal(str(value))

    verdict = match_verdict or {
        "verified": False,
        "blockers": ["сопоставление не передано (match_verdict=None)"],
        "warnings": [],
        "checks": [],
        "bracket_map": {},
    }
    blockers = list(verdict.get("blockers") or [])
    if quote_skew_seconds is not None and quote_skew_seconds > tolerance_seconds:
        blockers.append(
            f"quotes not synchronized: skew {quote_skew_seconds:.1f}s > tolerance {tolerance_seconds:.1f}s"
        )
    verified = bool(verdict.get("verified")) and not (
        quote_skew_seconds is not None and quote_skew_seconds > tolerance_seconds
    )

    a_yes = LegQuote(venue_a, "YES", _asks(a_yes_asks), _fee(a_fee_rate),
                     None if a_min_order_size is None else Decimal(str(a_min_order_size)))
    a_no = LegQuote(venue_a, "NO", _asks(a_no_asks), _fee(a_fee_rate),
                    None if a_min_order_size is None else Decimal(str(a_min_order_size)))
    b_yes = LegQuote(venue_b, "YES", _asks(b_yes_asks), _fee(b_fee_rate),
                     None if b_min_order_size is None else Decimal(str(b_min_order_size)))
    b_no = LegQuote(venue_b, "NO", _asks(b_no_asks), _fee(b_fee_rate),
                    None if b_min_order_size is None else Decimal(str(b_min_order_size)))

    directions = {
        "a_yes_b_no": cross_direction(
            a_yes, b_no, q, match_verified=verified, blockers=blockers,
        ),
        "b_yes_a_no": cross_direction(
            b_yes, a_no, q, match_verified=verified, blockers=blockers,
        ),
    }
    return {
        "size": q,
        "venue_a": venue_a,
        "venue_b": venue_b,
        "match_verified": verified,
        "comparison_blocked": any(d["comparison_blocked"] for d in directions.values()),
        "blockers": blockers,
        "directions": directions,
    }


# --------------------------------------------------------------------------- реальная база

def venue_inventory(conn) -> dict:
    """События по площадкам в базе (только чтение)."""
    rows = conn.execute(
        "SELECT venue, COUNT(*) AS n FROM events GROUP BY venue ORDER BY venue"
    ).fetchall()
    venues: dict[str, int] = {}
    for row in rows:
        venue = row[0] if not hasattr(row, "keys") else row["venue"]
        count = row[1] if not hasattr(row, "keys") else row["n"]
        venues[str(venue)] = int(count)
    return {
        "venues": venues,
        "total_events": sum(venues.values()),
        "polymarket_present": venues.get("polymarket", 0) > 0,
        "kalshi_present": venues.get("kalshi", 0) > 0,
    }


def cross_venue_availability(conn) -> dict:
    """Готова ли база к межплощадочному расчёту (честно, без домыслов)."""
    inv = venue_inventory(conn)
    venues = inv["venues"]
    required = ("polymarket", "kalshi")
    missing = [v for v in required if venues.get(v, 0) == 0]
    available = len(venues) >= 2 and not missing
    if available:
        reason = (
            "в базе есть события нескольких площадок; для расчёта нужно "
            "сопоставить пары (match_venues) и загрузить синхронные снимки стаканов обеих площадок"
        )
    elif not venues:
        reason = "в базе нет событий; межплощадочный расчёт невозможен"
    else:
        present = ", ".join(f"{k}={v}" for k, v in sorted(venues.items()))
        reason = (
            f"в базе события только одной площадки или отсутствует Kalshi: {present}; "
            f"нет событий площадок: {', '.join(missing) or '—'}. "
            "Межплощадочный расчёт не выполняется до загрузки данных Kalshi "
            "(события, правила, снимки стаканов YES/NO)."
        )
    return {
        "available": available,
        "inventory": inv,
        "missing_venues": missing,
        "reason": reason,
    }


def market_from_db(conn, event_id: str) -> VenueMarket | None:
    """Построить VenueMarket по событию из реальной базы (только чтение)."""
    ev = conn.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
    if ev is None:
        return None
    evd = dict(ev)
    profile = None
    if evd.get("profile_id"):
        row = conn.execute(
            "SELECT * FROM resolution_profiles WHERE profile_id=? AND version=?",
            (evd["profile_id"], evd.get("profile_version") or 1),
        ).fetchone()
        profile = dict(row) if row else None
    rows = conn.execute(
        "SELECT * FROM outcomes WHERE event_id=? ORDER BY sort_order", (event_id,)
    ).fetchall()
    specs = [spec_from_row(dict(r)) for r in rows]
    specs.sort(key=lambda s: s.sort_order)
    return VenueMarket(
        venue=str(evd["venue"]),
        event_id=str(evd["event_id"]),
        title=str(evd.get("title") or ""),
        station_id=evd.get("station_id"),
        end_at=evd.get("end_at"),
        rules_status=(profile or {}).get("status"),
        outcomes=specs,
        aggregation=(profile or {}).get("aggregation"),
        day_boundary=(profile or {}).get("day_boundary"),
        unit=(profile or {}).get("unit"),
        precision=(profile or {}).get("precision"),
        resolution_source=None,
        void_policy=None,
    )
