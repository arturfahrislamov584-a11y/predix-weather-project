"""Тесты анализа концентрации покупок по адресам."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from predix.research.wallets.analysis import (
    analyze,
    dedupe_trades,
    filter_window,
    pulse_events,
    row_to_trade,
)


def _ts(minutes_ago: int) -> int:
    return int(datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc).timestamp()) - minutes_ago * 60


def _row(**overrides):
    base = {
        "event_id": "polymarket:test",
        "condition_id": "0xcond",
        "token_id": "tok",
        "outcome_id": "out-1",
        "outcome_label": "Test label",
        "side": "BUY",
        "size": "1.0",
        "price": "0.50",
        "traded_at_ts": _ts(10),
        "wallet": "0xaaa",
        "fetched_at": "2026-12-23T12:00:00Z",
        "trade_key": None,
    }
    base.update(overrides)
    return base


def _trade(**overrides):
    return row_to_trade(_row(**overrides))


def test_ten_purchases_one_address_one_buyer():
    """Десять разных покупок одного адреса дают одного покупателя."""
    trades = [_trade(size=f"{1.0 + i * 0.1}", traded_at_ts=_ts(10 - i % 3)) for i in range(10)]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    outcomes = report["events"][0]["outcomes"]
    assert outcomes[0]["n_buyers"] == 1
    assert outcomes[0]["n_buys"] == 10
    assert outcomes[0]["buy_volume"] == sum(Decimal(str(t.size)) for t in trades)
    assert report["total_buyers"] == 1


def test_duplicates_do_not_increase_volume():
    """Дубли повторной загрузки не меняют сумму и не считаются покупателем заново."""
    trades = [_trade() for _ in range(3)]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    assert report["n_trades_after_dedup"] == 1
    assert report["n_duplicates_dropped"] == 2
    outcomes = report["events"][0]["outcomes"]
    assert outcomes[0]["buy_volume"] == Decimal("1.0")


def test_same_second_fills_kept():
    """Разные исполнения одной транзакции (одинаковый адрес/время, разные размер/цена) сохраняются."""
    trades = [
        _trade(size="1.0", price="0.50", traded_at_ts=_ts(10)),
        _trade(size="2.0", price="0.51", traded_at_ts=_ts(10)),
    ]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    outcomes = report["events"][0]["outcomes"]
    assert outcomes[0]["n_buys"] == 2
    assert outcomes[0]["buy_volume"] == Decimal("3.0")


def test_no_wallet_not_counted_as_buyer():
    """Объём без адреса считается в объёме, но не как покупатель."""
    trades = [_trade(wallet=None, traded_at_ts=_ts(10 - i)) for i in range(3)]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    outcomes = report["events"][0]["outcomes"]
    assert outcomes[0]["n_buyers"] == 0
    assert outcomes[0]["no_wallet_buy_fills"] == 3
    assert outcomes[0]["no_wallet_buy_volume"] == Decimal("3.0")
    assert report["total_buyers"] == 0
    assert report["total_buy_volume"] == Decimal("3.0")


def test_limit_hit_flag():
    """Сделок >= лимита выгрузки — признак возможной обрезки."""
    trades = []
    for i in range(200):
        trades.append(_trade(size="0.5", price="0.50", traded_at_ts=_ts(9) - i, wallet=f"0x{i:040x}"))
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    outcomes = report["events"][0]["outcomes"]
    assert outcomes[0]["coverage"]["limit_hit"] is True
    assert outcomes[0]["coverage"]["partial_window"] is True


def test_window_filter():
    """Сделки за пределами окна отсекаются."""
    trades = [
        _trade(traded_at_ts=_ts(40)),  # вне окна
        _trade(traded_at_ts=_ts(10)),  # в окне
        _trade(traded_at_ts=_ts(29)),  # в окне
    ]
    window, start = filter_window(
        trades, datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc), 30
    )
    assert len(window) == 2
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    assert report["n_trades_after_dedup"] == 2


def test_side_split():
    """Покупки и продажи разделены."""
    trades = [
        _trade(side="BUY", size="2.0", wallet="0xaaa"),
        _trade(side="SELL", size="3.0", wallet="0xaaa", traded_at_ts=_ts(9)),
    ]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    outcome = report["events"][0]["outcomes"][0]
    assert outcome["n_buys"] == 1
    assert outcome["n_sells"] == 1
    assert outcome["buy_volume"] == Decimal("2.0")
    assert outcome["sell_volume"] == Decimal("3.0")


def test_two_independent_vs_one_dominant():
    """Два независимых адреса и один доминирующий — доли различаются."""
    trades = [
        _trade(side="BUY", size="10.0", wallet="0xdom", traded_at_ts=_ts(12)),
        _trade(side="BUY", size="4.0", wallet="0xa", traded_at_ts=_ts(13)),
        _trade(side="BUY", size="3.0", wallet="0xb", traded_at_ts=_ts(14)),
    ]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    outcome = report["events"][0]["outcomes"][0]
    assert outcome["n_buyers"] == 3
    top = outcome["top_buyer"]
    assert top["wallet"] == "0xdom"
    assert top["share_of_buy_volume"] == 10.0 / 17.0
    assert outcome["residual"]["volume"] == Decimal("7.0")
    assert outcome["residual"]["n_wallets"] == 2


def test_pulse_event_format():
    """Связь с Pulse: один элемент на исход, без списка адресов."""
    trades = [_trade() for _ in range(3)]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    events = pulse_events(report)
    assert len(events) == 1
    e = events[0]
    assert e["kind"] == "wallet_purchase_window"
    assert e["event_id"] == "polymarket:test"
    assert e["condition_id"] == "0xcond"
    assert "wallet" not in e
    assert "wallets" not in e
    assert e["n_buyers"] == 1


def test_invalid_rows_skipped():
    """Странные строки не падают, их пропускают до агрегации."""
    assert row_to_trade(_row(size="not-a-number")) is None
    assert row_to_trade(_row(size="")) is None
    assert row_to_trade(_row(size="0")) is None
    assert row_to_trade(_row(traded_at_ts="bad")) is None
    assert row_to_trade(_row(size="5.0")) is not None


def test_price_signal_from_trades():
    """Движение цены считается по сделкам: первый → последний."""
    from predix.research.wallets.analysis import price_signal_from_trades

    trades = [
        _trade(price="0.50", traded_at_ts=_ts(12)),
        _trade(price="0.60", traded_at_ts=_ts(10)),
        _trade(price="0.55", traded_at_ts=_ts(8)),
    ]
    p = price_signal_from_trades(trades)
    assert p is not None
    assert p["price_first"] == Decimal("0.50")
    assert p["price_last"] == Decimal("0.55")
    assert p["move_pct"] == 0.05 / 0.50
    assert p["n_buys_with_price"] == 3


def test_price_signal_no_buys_returns_none():
    """Без покупок с ценой — признак отсутствует."""
    from predix.research.wallets.analysis import price_signal_from_trades

    sells = [_trade(side="SELL", price="0.50")]
    assert price_signal_from_trades(sells) is None


def test_market_price_enrichment():
    """Снимки рынка обогащают исход (если переданы)."""
    trades = [_trade() for _ in range(2)]
    report = analyze(
        trades,
        as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        market_price_by_token={"tok": {"first": 0.5, "last": 0.6, "move_pct": 0.2, "n_snapshots": 2}},
    )
    outcome = report["events"][0]["outcomes"][0]
    assert outcome["market_price"]["move_pct"] == 0.2


def test_report_contains_price_comparison():
    """В отчёте есть раздел сравнения с движением цены."""
    from predix.research.wallets.analysis import format_report

    trades = [_trade(price="0.50", traded_at_ts=_ts(12)), _trade(price="0.60", traded_at_ts=_ts(8))]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    text = format_report(report, source_label="test", is_demo=True, repro_cmd="test")
    assert "Сравнение с движением цены" in text
    assert "Движение цены (сделки)" in text


def test_pulse_events_have_price_fields():
    """События для Pulse несут ценовые поля."""
    trades = [_trade(price="0.50")]
    report = analyze(trades, as_of=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    events = pulse_events(report)
    assert events[0]["price_move_pct"] == 0.0
    assert "price_vwap" in events[0]
    assert "market_price_move_pct" in events[0]
