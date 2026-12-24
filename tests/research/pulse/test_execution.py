"""Тесты модели исполнения Market Pulse на синтетических книгах.

Все книги и цены синтетические; реальные данные не используются.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from predix.research.pulse.core import SnapshotRow, dedupe_snapshots, detect_episodes, validate_snapshots
from predix.research.pulse.execution import (
    Trade,
    commission_usd,
    eligible_passive_volume,
    execute_episode,
    execute_episode_limit,
    walk_book,
)

T0 = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)


def _row(snapshot_id, minute, bid, ask, bids=None, asks=None):
    return SnapshotRow(
        snapshot_id=snapshot_id,
        fetched_at=(T0 + timedelta(minutes=minute)).isoformat(),
        best_bid=bid,
        best_ask=ask,
        bid_depth=sum(s for _, s in (bids or ())),
        ask_depth=sum(s for _, s in (asks or ())),
        kind="test",
        bids=tuple(bids or ()),
        asks=tuple(asks or ()),
    )


def _episode_from_rows(rows, **kwargs):
    valid, issues = validate_snapshots(rows)
    assert issues == []
    deduped, _ = dedupe_snapshots(valid)
    res = detect_episodes(deduped, event_id="t:e", outcome_id="t:o", **kwargs)
    assert res.episodes, "ожидался хотя бы один эпизод"
    return res.episodes[0], deduped


# --- walk_book ----------------------------------------------------------------

def test_buy_walks_asks_and_reports_slippage():
    asks = [(0.50, 10.0), (0.52, 20.0)]
    fill = walk_book(asks, "buy", requested_shares=20.0, budget_usd=10.3)
    assert fill.filled_shares == pytest.approx(20.0)
    # 10 акций @0,50 + 10 @0,52 = 10,20; avg 0,51
    assert fill.notional_usd == pytest.approx(10.20)
    assert fill.avg_price == pytest.approx(0.51)
    assert fill.best_price == pytest.approx(0.50)
    assert fill.slippage_pp == pytest.approx(1.0)
    assert fill.levels_used == 2
    assert fill.partial is False


def test_buy_partial_when_book_is_shallow():
    asks = [(0.50, 5.0)]
    fill = walk_book(asks, "buy", requested_shares=20.0, budget_usd=10.0)
    assert fill.filled_shares == pytest.approx(5.0)
    assert fill.notional_usd == pytest.approx(2.5)
    assert fill.avg_price == pytest.approx(0.50)
    assert fill.partial is True


def test_buy_respects_budget_cap():
    asks = [(0.50, 100.0)]
    fill = walk_book(asks, "buy", requested_shares=100.0, budget_usd=5.0)
    assert fill.filled_shares == pytest.approx(10.0)
    assert fill.notional_usd == pytest.approx(5.0)
    assert fill.partial is True


def test_sell_walks_bids_and_reports_slippage():
    bids = [(0.60, 5.0), (0.58, 20.0)]
    fill = walk_book(bids, "sell", requested_shares=10.0)
    # 5 @0,60 + 5 @0,58 = 5,90; avg 0,59
    assert fill.filled_shares == pytest.approx(10.0)
    assert fill.notional_usd == pytest.approx(5.90)
    assert fill.avg_price == pytest.approx(0.59)
    assert fill.best_price == pytest.approx(0.60)
    assert fill.slippage_pp == pytest.approx(1.0)
    assert fill.partial is False


def test_empty_book_gives_no_fill():
    fill = walk_book((), "buy", requested_shares=10.0)
    assert fill.filled_shares == 0.0
    assert fill.avg_price is None
    assert fill.slippage_pp is None
    assert fill.partial is False


def test_commission_uses_fee_rate_and_toggle():
    assert commission_usd(100.0, fees_enabled=True, fee_rate=0.01) == pytest.approx(1.0)
    assert commission_usd(100.0, fees_enabled=False, fee_rate=0.01) == pytest.approx(0.0)
    assert commission_usd(100.0, fees_enabled=True, fee_rate=None) == pytest.approx(0.0)


# --- execute_episode ----------------------------------------------------------

def _up_rows():
    # 0,35 → 0,48 (detection, +13 п.п. за 5 мин) → 0,55 (через 15 мин)
    return [
        _row(1, 0, 0.34, 0.36,
             bids=[(0.34, 50.0)], asks=[(0.36, 50.0)]),
        _row(2, 5, 0.47, 0.49,
             bids=[(0.47, 30.0), (0.46, 40.0)],
             asks=[(0.49, 30.0), (0.50, 40.0)]),
        _row(3, 20, 0.54, 0.56,
             bids=[(0.54, 30.0), (0.53, 40.0)],
             asks=[(0.56, 30.0), (0.57, 40.0)]),
    ]


def test_up_episode_buys_ask_and_sells_bid():
    ep, rows = _episode_from_rows(_up_rows())
    results = execute_episode(
        ep, rows, entry_notional_usd=10.0, fee_rate=0.01, fees_enabled=True,
    )
    by_h = {r.horizon_minutes: r for r in results}
    r15 = by_h[15]
    assert r15.status == "ok"
    assert r15.entry_side == "buy" and r15.exit_side == "sell"
    # вход: 10 $ / 0.49 = 20.41 акций по ask 0.49 (глубины 30 хватает)
    assert r15.entry_avg_price == pytest.approx(0.49)
    assert r15.entry_slippage_pp == pytest.approx(0.0)
    assert r15.entry_shares == pytest.approx(10.0 / 0.49)
    # выход: продажа по bid 0.54 (глубины 30 хватает)
    assert r15.exit_avg_price == pytest.approx(0.54)
    assert r15.exit_slippage_pp == pytest.approx(0.0)
    assert r15.gross_pp == pytest.approx((0.54 - 0.49) * 100)
    # комиссия 1% от оборота входа и выхода
    expected_comm = 0.01 * r15.entry_notional_usd + 0.01 * r15.exit_notional_usd
    assert r15.entry_commission_usd + r15.exit_commission_usd == pytest.approx(expected_comm)
    assert r15.net_pnl_usd == pytest.approx(r15.gross_pnl_usd - expected_comm)
    assert r15.net_pp == pytest.approx(r15.gross_pp - expected_comm / r15.entry_shares * 100)
    assert r15.partial is False


def test_comission_disabled_makes_net_equal_gross():
    ep, rows = _episode_from_rows(_up_rows())
    results = execute_episode(ep, rows, entry_notional_usd=10.0, fee_rate=0.01, fees_enabled=False)
    r15 = next(r for r in results if r.horizon_minutes == 15)
    assert r15.status == "ok"
    assert r15.entry_commission_usd == 0.0
    assert r15.exit_commission_usd == 0.0
    assert r15.net_pp == pytest.approx(r15.gross_pp)
    assert r15.net_pnl_usd == pytest.approx(r15.gross_pnl_usd)


def test_down_episode_sells_bid_and_buys_ask():
    rows = [
        _row(1, 0, 0.59, 0.61, bids=[(0.59, 50.0)], asks=[(0.61, 50.0)]),
        _row(2, 5, 0.39, 0.41, bids=[(0.39, 30.0)], asks=[(0.41, 30.0)]),
        _row(3, 20, 0.29, 0.31, bids=[(0.29, 40.0)], asks=[(0.31, 40.0)]),
    ]
    ep, rows_v = _episode_from_rows(rows)
    assert ep.direction == "down"
    results = execute_episode(ep, rows_v, entry_notional_usd=10.0, fee_rate=0.0, fees_enabled=False)
    r15 = next(r for r in results if r.horizon_minutes == 15)
    assert r15.status == "ok"
    assert r15.entry_side == "sell" and r15.exit_side == "buy"
    assert r15.entry_avg_price == pytest.approx(0.39)
    assert r15.exit_avg_price == pytest.approx(0.31)
    # продажа дорого → выкуп дешевле: прибыль по направлению вниз
    assert r15.gross_pp == pytest.approx((0.39 - 0.31) * 100)
    assert r15.net_pnl_usd > 0


def test_no_book_is_reported_honestly():
    rows = [
        _row(1, 0, 0.34, 0.36),
        _row(2, 5, 0.47, 0.49),
        _row(3, 20, 0.54, 0.56),
    ]
    ep, rows_v = _episode_from_rows(rows)
    results = execute_episode(ep, rows_v, entry_notional_usd=10.0)
    by_h = {r.horizon_minutes: r for r in results}
    assert by_h[15].status == "no_book"
    assert by_h[15].entry_avg_price is None
    assert by_h[15].net_pp is None


def test_stale_horizon_is_not_executed():
    rows = _up_rows()
    ep, rows_v = _episode_from_rows(rows)
    results = execute_episode(ep, rows_v, entry_notional_usd=10.0, max_age_minutes=5.0)
    by_h = {r.horizon_minutes: r for r in results}
    # detection 00:05: +15 → 00:20 (снимок есть, age 0 → ok); +30 → 00:35,
    # последний снимок 00:20 (age 15 > 5) → stale, исполнение не выдумывается
    assert by_h[15].status == "ok"
    assert by_h[30].status == "stale"
    assert by_h[30].entry_avg_price is None
    assert by_h[30].net_pp is None


def test_partial_fill_flag_when_depth_less_than_requested():
    rows = [
        _row(1, 0, 0.34, 0.36, bids=[(0.34, 10.0)], asks=[(0.36, 10.0)]),
        _row(2, 5, 0.47, 0.49, bids=[(0.47, 2.0)], asks=[(0.49, 2.0)]),
        _row(3, 20, 0.54, 0.56, bids=[(0.54, 10.0)], asks=[(0.56, 10.0)]),
    ]
    ep, rows_v = _episode_from_rows(rows)
    results = execute_episode(ep, rows_v, entry_notional_usd=100.0)
    r15 = next(r for r in results if r.horizon_minutes == 15)
    assert r15.status == "ok"
    assert r15.partial is True
    assert r15.entry_shares == pytest.approx(2.0)
    assert r15.entry_slippage_pp == pytest.approx(0.0)


# --- limit / модель очереди ---------------------------------------------------

def test_eligible_passive_volume_filters_side_price_and_window():
    start = T0 + timedelta(minutes=5)
    end = T0 + timedelta(minutes=20)
    trades = [
        Trade(start + timedelta(minutes=1), "SELL", 0.47, 10.0),   # пассивный buy @0.47 — подходит
        Trade(start + timedelta(minutes=2), "SELL", 0.48, 5.0),    # цена выше лимита — не подходит
        Trade(start + timedelta(minutes=3), "BUY", 0.46, 7.0),     # сторона не та
        Trade(end + timedelta(minutes=1), "SELL", 0.46, 9.0),      # вне окна (end exclusive)
        Trade(start, "SELL", 0.46, 4.0),                           # ровно start — не входит
    ]
    assert eligible_passive_volume(trades, "buy", 0.47, start, end) == pytest.approx(10.0)
    trades_sell = [
        Trade(start + timedelta(minutes=1), "BUY", 0.49, 8.0),     # пассивный sell @0.49 — подходит
        Trade(start + timedelta(minutes=2), "BUY", 0.48, 3.0),     # ниже лимита — не подходит
        Trade(start + timedelta(minutes=3), "SELL", 0.50, 6.0),    # сторона не та
    ]
    assert eligible_passive_volume(trades_sell, "sell", 0.49, start, end) == pytest.approx(8.0)


def test_limit_entry_fills_from_trades_and_exits_market():
    ep, rows_v = _episode_from_rows(_up_rows())
    trades = [
        Trade(T0 + timedelta(minutes=6), "SELL", 0.47, 10.0),
        Trade(T0 + timedelta(minutes=8), "SELL", 0.46, 15.0),
    ]
    results = execute_episode_limit(
        ep, rows_v, trades, entry_notional_usd=10.0, fee_rate=0.01,
        fees_enabled=True, fee_taker_only=True,
    )
    r15 = next(r for r in results if r.horizon_minutes == 15)
    assert r15.status == "ok"
    assert r15.order_type == "limit"
    assert r15.entry_limit_price == pytest.approx(0.47)  # best_bid на детекции
    assert r15.entry_avg_price == pytest.approx(0.47)
    assert r15.entry_shares == pytest.approx(10.0 / 0.47)
    assert r15.eligible_volume_shares == pytest.approx(25.0)
    assert r15.exit_side == "sell"
    assert r15.exit_avg_price == pytest.approx(0.54)  # продажа по bid горизонта
    assert r15.gross_pp == pytest.approx((0.54 - 0.47) * 100)
    # мейкер-комиссия 0 при fee_taker_only, тейкер-комиссия на выходе — 1%
    assert r15.entry_commission_usd == pytest.approx(0.0)
    assert r15.exit_commission_usd == pytest.approx(0.01 * r15.exit_notional_usd)
    assert r15.net_pp == pytest.approx(r15.gross_pp - r15.exit_commission_usd / r15.entry_shares * 100)


def test_limit_no_trades_gives_no_fill():
    ep, rows_v = _episode_from_rows(_up_rows())
    results = execute_episode_limit(ep, rows_v, [], entry_notional_usd=10.0)
    r15 = next(r for r in results if r.horizon_minutes == 15)
    assert r15.status == "no_fill"
    assert r15.entry_avg_price is None
    assert r15.net_pp is None
    assert r15.eligible_volume_shares == pytest.approx(0.0)


def test_limit_queue_ahead_reduces_or_prevents_fill():
    ep, rows_v = _episode_from_rows(_up_rows())
    trades = [
        Trade(T0 + timedelta(minutes=6), "SELL", 0.47, 10.0),
        Trade(T0 + timedelta(minutes=8), "SELL", 0.46, 15.0),
    ]
    # очередь 15 акций впереди → остаётся 10 из 25 → частичное исполнение
    r_part = next(
        r for r in execute_episode_limit(
            ep, rows_v, trades, entry_notional_usd=10.0, queue_ahead_shares=15.0
        ) if r.horizon_minutes == 15
    )
    assert r_part.status == "ok"
    assert r_part.entry_shares == pytest.approx(10.0)
    assert r_part.partial is True
    # очередь 25 акций впереди → заливки нет
    r_none = next(
        r for r in execute_episode_limit(
            ep, rows_v, trades, entry_notional_usd=10.0, queue_ahead_shares=25.0
        ) if r.horizon_minutes == 15
    )
    assert r_none.status == "no_fill"


def test_limit_maker_fee_applied_only_when_not_taker_only():
    ep, rows_v = _episode_from_rows(_up_rows())
    trades = [Trade(T0 + timedelta(minutes=6), "SELL", 0.47, 50.0)]
    r_maker = next(
        r for r in execute_episode_limit(
            ep, rows_v, trades, entry_notional_usd=10.0, fee_rate=0.01,
            fees_enabled=True, fee_taker_only=False,
        ) if r.horizon_minutes == 15
    )
    assert r_maker.entry_commission_usd == pytest.approx(0.01 * 10.0)
    r_taker_only = next(
        r for r in execute_episode_limit(
            ep, rows_v, trades, entry_notional_usd=10.0, fee_rate=0.01,
            fees_enabled=True, fee_taker_only=True,
        ) if r.horizon_minutes == 15
    )
    assert r_taker_only.entry_commission_usd == pytest.approx(0.0)


# --- альтернативный момент входа (старт всплеска vs детекция) -----------------

def test_market_entry_at_start_uses_start_snapshot_book():
    ep, rows_v = _episode_from_rows(_up_rows())
    assert ep.start_time == T0  # старт всплеска — снимок 00:00
    assert ep.detection_time == T0 + timedelta(minutes=5)
    r_det = next(
        r for r in execute_episode(ep, rows_v, entry_notional_usd=10.0, fee_rate=0.0)
        if r.horizon_minutes == 15
    )
    r_start = next(
        r for r in execute_episode(
            ep, rows_v, entry_notional_usd=10.0, fee_rate=0.0, entry_at="start"
        ) if r.horizon_minutes == 15
    )
    assert r_det.entry_at == "detection"
    assert r_start.entry_at == "start"
    assert r_det.entry_avg_price == pytest.approx(0.49)   # ask на детекции
    assert r_start.entry_avg_price == pytest.approx(0.36)  # ask на старте
    assert r_start.entry_shares == pytest.approx(10.0 / 0.36)
    assert r_det.gross_pp == pytest.approx((0.54 - 0.49) * 100)
    assert r_start.gross_pp == pytest.approx((0.54 - 0.36) * 100)
    # выход у обоих вариантов один и тот же — горизонт от детекции
    assert r_start.exit_avg_price == pytest.approx(r_det.exit_avg_price)


def test_limit_entry_at_start_fills_from_trades_since_start():
    ep, rows_v = _episode_from_rows(_up_rows())
    # пассивный buy на старте по best_bid 0.34; сделка SELL по 0.34 после старта
    trades = [Trade(T0 + timedelta(minutes=1), "SELL", 0.34, 100.0)]
    r = next(
        r for r in execute_episode_limit(
            ep, rows_v, trades, entry_notional_usd=10.0, entry_at="start"
        ) if r.horizon_minutes == 15
    )
    assert r.status == "ok"
    assert r.entry_at == "start"
    assert r.entry_limit_price == pytest.approx(0.34)
    assert r.gross_pp == pytest.approx((0.54 - 0.34) * 100)


def test_unknown_entry_at_is_rejected():
    ep, rows_v = _episode_from_rows(_up_rows())
    with pytest.raises(ValueError):
        execute_episode(ep, rows_v, entry_at="open")
    with pytest.raises(ValueError):
        execute_episode_limit(ep, rows_v, [], entry_at="open")


def test_sensitivity_table_reports_entry_at_and_start_variant():
    from predix.research.pulse.controls import sensitivity_table

    ep, rows_v = _episode_from_rows(_up_rows())
    table = sensitivity_table(
        [ep], rows_v, notionals=(10.0,), trades=[], fees=None,
        order_type="market", entry_at="start",
    )
    row = table[0]
    assert row["entry_at"] == "start"
    assert row["n_ok"] == 2  # оба горизонта ok
    assert row["mean_net_pp_15"] == pytest.approx((0.54 - 0.36) * 100)
