"""Синтетический демо-пример для сканера набора исходов (06 «Arbitrage»).

Данные полностью синтетические — не наблюдение и не сравнимо с реальными.
Собирается на трёх взаимоисключающих диапазонах температурной сетки, где
сумма верхних цен 0,98 при объёме 100 лотов превращается в 1,03 —
тестовая проверка «0,98 → 1,03 на заданном объёме».
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .core import AskLevel, OutcomeBook, OutcomeSpec

DEMO_EVENT_ID = "demo-temp-2026-12-24"
DEMO_TITLE = "Demo: Highest temperature in NYC on 2026-12-24? (синтетическое событие)"
DEMO_FETCHED_AT = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
DEMO_FETCHED_AT_FUTURE = DEMO_FETCHED_AT + timedelta(minutes=30)

# Сумма верхних цен: 0,30 + 0,35 + 0,33 = 0,98.
# При объёме 100: 33 + 37 + 33 = 103 (1,03 на лот) — эффект проскальзывания.
DEMO_SPECS = [
    OutcomeSpec(
        outcome_id="A", label="≤57°F",
        lower=None, upper=Decimal("57"), lower_inclusive=False, upper_inclusive=True,
        unit="F", sort_order=1, token_yes="demo-token-a",
        min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
        fee_rate=Decimal("0"), fees_enabled=False,
    ),
    OutcomeSpec(
        outcome_id="B", label="58°F to 59°F",
        lower=Decimal("58"), upper=Decimal("59"), lower_inclusive=True, upper_inclusive=True,
        unit="F", sort_order=2, token_yes="demo-token-b",
        min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
        fee_rate=Decimal("0"), fees_enabled=False,
    ),
    OutcomeSpec(
        outcome_id="C", label="≥60°F",
        lower=Decimal("60"), upper=None, lower_inclusive=True, upper_inclusive=False,
        unit="F", sort_order=3, token_yes="demo-token-c",
        min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
        fee_rate=Decimal("0"), fees_enabled=False,
    ),
]

DEMO_BOOKS = {
    "A": OutcomeBook(
        outcome_id="A",
        token_id="demo-token-a",
        asks=[AskLevel(Decimal("0.30"), Decimal("70")), AskLevel(Decimal("0.40"), Decimal("100"))],
        best_ask=Decimal("0.30"),
        fetched_at=DEMO_FETCHED_AT,
        source_ts="demo-a-1",
        book_hash="demo-hash-a",
        snapshot_kind="full",
        best_bid=Decimal("0.28"),
    ),
    "B": OutcomeBook(
        outcome_id="B",
        token_id="demo-token-b",
        asks=[AskLevel(Decimal("0.35"), Decimal("60")), AskLevel(Decimal("0.40"), Decimal("100"))],
        best_ask=Decimal("0.35"),
        fetched_at=DEMO_FETCHED_AT,
        source_ts="demo-b-1",
        book_hash="demo-hash-b",
        snapshot_kind="full",
        best_bid=Decimal("0.33"),
    ),
    "C": OutcomeBook(
        outcome_id="C",
        token_id="demo-token-c",
        asks=[AskLevel(Decimal("0.33"), Decimal("100"))],
        best_ask=Decimal("0.33"),
        fetched_at=DEMO_FETCHED_AT,
        source_ts="demo-c-1",
        book_hash="demo-hash-c",
        snapshot_kind="full",
        best_bid=Decimal("0.30"),
    ),
}

# Синтетический «будущий» снимок (+30 минут, цены на ~5% выше) — демонстрация
# сценария задержки. Это синтетические данные, не наблюдения.
DEMO_BOOKS_FUTURE = {
    "A": OutcomeBook(
        outcome_id="A",
        token_id="demo-token-a",
        asks=[AskLevel(Decimal("0.33"), Decimal("70")), AskLevel(Decimal("0.42"), Decimal("100"))],
        best_ask=Decimal("0.33"),
        fetched_at=DEMO_FETCHED_AT_FUTURE,
        source_ts="demo-a-2",
        book_hash="demo-hash-a-2",
        snapshot_kind="full",
        best_bid=Decimal("0.29"),
    ),
    "B": OutcomeBook(
        outcome_id="B",
        token_id="demo-token-b",
        asks=[AskLevel(Decimal("0.38"), Decimal("60")), AskLevel(Decimal("0.42"), Decimal("100"))],
        best_ask=Decimal("0.38"),
        fetched_at=DEMO_FETCHED_AT_FUTURE,
        source_ts="demo-b-2",
        book_hash="demo-hash-b-2",
        snapshot_kind="full",
        best_bid=Decimal("0.34"),
    ),
    "C": OutcomeBook(
        outcome_id="C",
        token_id="demo-token-c",
        asks=[AskLevel(Decimal("0.36"), Decimal("100"))],
        best_ask=Decimal("0.36"),
        fetched_at=DEMO_FETCHED_AT_FUTURE,
        source_ts="demo-c-2",
        book_hash="demo-hash-c-2",
        snapshot_kind="full",
        best_bid=Decimal("0.32"),
    ),
}

# Синтетическое правило: правила верифицированы (важно, что это демо).
DEMO_RULES_STATUS = "RULES_VERIFIED"
DEMO_SIZES = (5, 10, 100)


def demo_scan(sizes=DEMO_SIZES):
    """Скан демо-примера. Данные синтетические — не наблюдение."""
    from .core import scan_set, latency_scenarios_for_snapshots

    result = scan_set(
        DEMO_SPECS, DEMO_BOOKS, sizes,
        rules_status=DEMO_RULES_STATUS,
        precision=0,
    )
    result["event"] = {
        "event_id": DEMO_EVENT_ID,
        "title": DEMO_TITLE,
        "station_id": "DEMO",
        "profile_id": "demo_verified",
        "profile_version": 1,
        "closed": False,
        "end_at": "2026-12-25T12:00:00Z",
        "outcomes": [],
    }
    result["profile"] = None
    result["fetched_at"] = DEMO_FETCHED_AT.strftime("%Y-%m-%dT%H:%M:%SZ")
    result["synchronized"] = True
    result["rules_status"] = DEMO_RULES_STATUS
    result["latency"] = latency_scenarios_for_snapshots(
        DEMO_SPECS, sizes,
        [
            (DEMO_FETCHED_AT.strftime("%Y-%m-%dT%H:%M:%SZ"), DEMO_BOOKS),
            (DEMO_FETCHED_AT_FUTURE.strftime("%Y-%m-%dT%H:%M:%SZ"), DEMO_BOOKS_FUTURE),
        ],
    )
    return result


# --------------------------------------------------------------------------
# Синтетический межплощадочный пример (Polymarket ↔ Kalshi).
# Числа таблицы из IDEA.md: Polymarket YES 43¢ / NO 58¢, Kalshi YES 51¢ / NO 50¢.
# Это синтетика: правила и комиссии заданы условно (RULES_VERIFIED только в демо).

from .cross import VenueMarket, cross_venue_scan, match_venues
from .core import AskLevel

DEMO_CROSS_STATION = "KLGA"
DEMO_CROSS_END_AT = "2026-12-26T12:00:00Z"
DEMO_CROSS_SOURCE = "demo-synthetic-source"
DEMO_CROSS_VOID = "demo-synthetic-void"
DEMO_CROSS_SIZE = Decimal("1000")


def _demo_cross_outcomes():
    return [
        OutcomeSpec(
            outcome_id="le_59", label="≤59°F",
            lower=None, upper=Decimal("59"), lower_inclusive=False, upper_inclusive=True,
            unit="F", sort_order=1, token_yes="demo-cross-tok-le59",
            min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
            fee_rate=Decimal("0"), fees_enabled=False,
        ),
        OutcomeSpec(
            outcome_id="ge_60", label="≥60°F",
            lower=Decimal("60"), upper=None, lower_inclusive=True, upper_inclusive=False,
            unit="F", sort_order=2, token_yes="demo-cross-tok-ge60",
            min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
            fee_rate=Decimal("0"), fees_enabled=False,
        ),
    ]


DEMO_CROSS_MARKET_A = VenueMarket(
    venue="polymarket",
    event_id="demo-cross-pm",
    title="Demo: KLGA max ≥ 60°F? (синтетика, Polymarket)",
    station_id=DEMO_CROSS_STATION,
    end_at=DEMO_CROSS_END_AT,
    rules_status="RULES_VERIFIED",  # только демо; в реальных данных не выставляется
    outcomes=_demo_cross_outcomes(),
    aggregation="max",
    day_boundary="local_midnight",
    unit="F",
    precision=0,
    resolution_source=DEMO_CROSS_SOURCE,
    void_policy=DEMO_CROSS_VOID,
)

DEMO_CROSS_MARKET_B = VenueMarket(
    venue="kalshi",
    event_id="demo-cross-kalshi",
    title="Demo: KLGA max ≥ 60°F? (синтетика, Kalshi)",
    station_id=DEMO_CROSS_STATION,
    end_at=DEMO_CROSS_END_AT,
    rules_status="RULES_VERIFIED",  # только демо; в реальных данных не выставляется
    outcomes=_demo_cross_outcomes(),
    aggregation="max",
    day_boundary="local_midnight",
    unit="F",
    precision=0,
    resolution_source=DEMO_CROSS_SOURCE,
    void_policy=DEMO_CROSS_VOID,
)

DEMO_CROSS_QUOTES = {
    "a_yes_asks": [AskLevel(Decimal("0.43"), Decimal("5000"))],
    "a_no_asks": [AskLevel(Decimal("0.58"), Decimal("5000"))],
    "b_yes_asks": [AskLevel(Decimal("0.51"), Decimal("5000"))],
    "b_no_asks": [AskLevel(Decimal("0.50"), Decimal("5000"))],
    "a_fee_rate": Decimal("0"),
    "b_fee_rate": Decimal("0"),
}


def demo_cross_venue_scan(size=DEMO_CROSS_SIZE):
    """Синтетический межплощадочный скан (не наблюдение)."""
    verdict = match_venues(DEMO_CROSS_MARKET_A, DEMO_CROSS_MARKET_B)
    scan = cross_venue_scan(
        DEMO_CROSS_MARKET_A.venue, DEMO_CROSS_MARKET_B.venue,
        size=size,
        match_verdict=verdict,
        **DEMO_CROSS_QUOTES,
    )
    return {"match": verdict, "scan": scan, "demo": True}
