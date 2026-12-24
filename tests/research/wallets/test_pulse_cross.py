"""Тесты сопоставления сигнальных окон 03 с эпизодами 02 Market Pulse."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from predix.research.wallets.analysis import row_to_trade
from predix.research.wallets.pulse_cross import (
    ANCHOR_DETECTION,
    ANCHOR_OVERLAP,
    ANCHOR_START,
    match_pulse_episodes,
    outcome_tokens_from_rows,
    reverse_signal_overlap,
    wallet_signal_windows,
)

BASE = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def _trade(minutes_ago: float, *, wallet="0xdom", size="10.0", price="0.50", token="tok-yes",
           condition="0xcond", event="polymarket:test"):
    row = {
        "event_id": event,
        "condition_id": condition,
        "token_id": token,
        "outcome_id": "out-1",
        "outcome_label": "Test label",
        "side": "BUY",
        "size": size,
        "price": price,
        "traded_at_ts": int((BASE - timedelta(minutes=minutes_ago)).timestamp()),
        "wallet": wallet,
        "fetched_at": "2026-12-23T12:00:00Z",
    }
    return row_to_trade(row)


def _signal_window_trades(token="tok-yes"):
    """Три покупки в окне 11:30–12:00: доминирующий адрес, цена ровная → signal."""
    return [
        _trade(10, wallet="0xdom", size="10.0", token=token),
        _trade(9, wallet="0xa", size="1.0", token=token),
        _trade(8, wallet="0xb", size="1.0", token=token),
    ]


def test_outcome_tokens_mapping():
    """Справочник исходов даёт token_yes/token_no по (event_id, outcome_id)."""
    rows = [
        {"event_id": "ev1", "outcome_id": "o1", "condition_id": "c1",
         "token_yes": "yes-1", "token_no": "no-1", "label": "62°F"},
        {"event_id": "ev1", "outcome_id": "o2", "condition_id": "c2",
         "token_yes": None, "token_no": None, "label": "64°F"},
    ]
    m = outcome_tokens_from_rows(rows)
    assert m[("ev1", "o1")]["token_yes"] == "yes-1"
    assert m[("ev1", "o1")]["token_no"] == "no-1"
    assert m[("ev1", "o1")]["label"] == "62°F"
    assert m[("ev1", "o2")]["token_yes"] is None


def test_wallet_signal_windows_detects_dominant_flat():
    """Сигнальные окна 03 находят доминирующий адрес при ровной цене."""
    trades = _signal_window_trades()
    windows = wallet_signal_windows(trades, window_minutes=30)
    assert len(windows) == 1
    (ws, token), info = next(iter(windows.items()))
    assert token == "tok-yes"
    assert info["n_buys"] == 3
    assert info["top_buyer_share"] == 10.0 / 12.0


def test_match_detection_window_finds_signal():
    """Эпизод Pulse с detection_time в сигнальном окне засчитывается как signal."""
    trades = _signal_window_trades()
    episodes = [
        {
            "event_id": "polymarket:test",
            "outcome_id": "out-1",
            "episode_id": "E1",
            "direction": "up",
            "delta_pp": 12.0,
            "start_time": "2026-12-23T11:52:00Z",
            "detection_time": "2026-12-23T11:55:00Z",
            "end_time": "2026-12-23T11:58:00Z",
        }
    ]
    outcome_tokens = {("polymarket:test", "out-1"): {"token_yes": "tok-yes", "label": "Test label"}}
    res = match_pulse_episodes(trades, episodes, outcome_tokens=outcome_tokens, window_minutes=30, anchor=ANCHOR_DETECTION)
    assert res["counts"]["episodes_total"] == 1
    assert res["counts"]["signal"] == 1
    assert res["counts"]["episodes_with_wallet_signal"] == 1
    row = res["episode_rows"][0]
    assert row["wallet_signal"] is True
    assert row["window_start"] == "2026-12-23T11:30:00Z"
    assert row["window_end"] == "2026-12-23T12:00:00Z"
    assert row["token_id"] == "tok-yes"
    assert row["outcome_label"] == "Test label"


def test_match_price_shock_not_signal():
    """Эпизод в окне со скачком цены — price_shock, а не signal."""
    trades = [
        _trade(12, wallet="0xdom", size="10.0", price="0.50"),
        _trade(11, wallet="0xa", size="1.0", price="0.60"),
        _trade(10, wallet="0xb", size="1.0", price="0.60"),
    ]
    episodes = [
        {
            "event_id": "polymarket:test", "outcome_id": "out-1", "episode_id": "E1",
            "start_time": "2026-12-23T11:51:00Z", "detection_time": "2026-12-23T11:52:00Z",
            "end_time": "2026-12-23T11:55:00Z",
        }
    ]
    outcome_tokens = {("polymarket:test", "out-1"): {"token_yes": "tok-yes"}}
    res = match_pulse_episodes(trades, episodes, outcome_tokens=outcome_tokens, window_minutes=30)
    assert res["counts"]["price_shock"] == 1
    assert res["counts"]["episodes_with_wallet_signal"] == 0


def test_match_no_trades_window():
    """Эпизод вне окна со сделками по токену — no_window."""
    trades = _signal_window_trades()
    episodes = [
        {
            "event_id": "polymarket:test", "outcome_id": "out-1", "episode_id": "E1",
            "start_time": "2026-12-23T09:00:00Z", "detection_time": "2026-12-23T09:02:00Z",
            "end_time": "2026-12-23T09:05:00Z",
        }
    ]
    outcome_tokens = {("polymarket:test", "out-1"): {"token_yes": "tok-yes"}}
    res = match_pulse_episodes(trades, episodes, outcome_tokens=outcome_tokens, window_minutes=30)
    assert res["counts"]["no_window"] == 1
    assert res["counts"]["episodes_with_wallet_signal"] == 0


def test_match_token_mismatch_no_signal():
    """Если эпизод относится к другому токену, сигнал 03 не засчитывается."""
    trades = _signal_window_trades(token="tok-yes")
    episodes = [
        {
            "event_id": "polymarket:test", "outcome_id": "out-1", "token_id": "tok-no",
            "episode_id": "E1",
            "start_time": "2026-12-23T11:52:00Z", "detection_time": "2026-12-23T11:55:00Z",
            "end_time": "2026-12-23T11:58:00Z",
        }
    ]
    res = match_pulse_episodes(trades, episodes, window_minutes=30)
    assert res["counts"]["episodes_with_wallet_signal"] == 0
    assert res["counts"]["no_window"] == 1


def test_anchor_start_window_differs():
    """Привязка по start_time может дать другое окно, чем по detection_time."""
    trades = _signal_window_trades()
    # start в окне 11:30–12:00, а detection уже в следующем окне 12:00–12:30
    episodes = [
        {
            "event_id": "polymarket:test", "outcome_id": "out-1", "episode_id": "E1",
            "start_time": "2026-12-23T11:58:00Z",
            "detection_time": "2026-12-23T12:02:00Z",
            "end_time": "2026-12-23T12:04:00Z",
        }
    ]
    ot = {("polymarket:test", "out-1"): {"token_yes": "tok-yes"}}
    res_start = match_pulse_episodes(trades, episodes, outcome_tokens=ot, window_minutes=30, anchor=ANCHOR_START)
    res_det = match_pulse_episodes(trades, episodes, outcome_tokens=ot, window_minutes=30, anchor=ANCHOR_DETECTION)
    assert res_start["counts"]["signal"] == 1
    assert res_det["counts"]["signal"] == 0


def test_anchor_overlap():
    """any_overlap находит сигнальное окно, перекрывающее интервал эпизода."""
    trades = _signal_window_trades()
    episodes = [
        {
            "event_id": "polymarket:test", "outcome_id": "out-1", "episode_id": "E1",
            "start_time": "2026-12-23T11:40:00Z", "detection_time": "2026-12-23T11:45:00Z",
            "end_time": "2026-12-23T11:50:00Z",
        }
    ]
    ot = {("polymarket:test", "out-1"): {"token_yes": "tok-yes"}}
    res = match_pulse_episodes(trades, episodes, outcome_tokens=ot, window_minutes=30, anchor=ANCHOR_OVERLAP)
    assert res["counts"]["signal"] == 1
    assert res["episode_rows"][0]["overlap_signal_windows"] == 1


def test_reverse_overlap_counts_signal_windows_in_covered_tokens():
    """Обратная проверка считает сигнальные окна в покрытых токенах и пересечения."""
    trades = _signal_window_trades()
    episodes = [
        {
            "event_id": "polymarket:test", "outcome_id": "out-1", "episode_id": "E1",
            "start_time": "2026-12-23T11:52:00Z", "detection_time": "2026-12-23T11:55:00Z",
            "end_time": "2026-12-23T11:58:00Z",
        }
    ]
    ot = {("polymarket:test", "out-1"): {"token_yes": "tok-yes"}}
    rev = reverse_signal_overlap(trades, episodes, outcome_tokens=ot, window_minutes=30)
    assert rev["signal_windows_total"] == 1
    assert rev["signal_windows_in_covered_tokens"] == 1
    assert rev["signal_windows_overlapping_episodes"] == 1
    # без токена эпизода сигнальные окна не покрыты
    rev_none = reverse_signal_overlap(trades, [], outcome_tokens=ot, window_minutes=30)
    assert rev_none["signal_windows_in_covered_tokens"] == 0
    assert rev_none["signal_windows_overlapping_episodes"] == 0


def test_empty_trades_and_episodes():
    """Пустые входы не падают."""
    res = match_pulse_episodes([], [], window_minutes=30)
    assert res["episodes_total"] == 0
    assert res["episode_rows"] == []
    rev = reverse_signal_overlap([], [], window_minutes=30)
    assert rev["signal_windows_total"] == 0
