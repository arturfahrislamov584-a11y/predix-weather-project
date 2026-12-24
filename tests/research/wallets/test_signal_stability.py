"""Тесты статистической устойчивости сигнала «концентрация без скачка цены»."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from predix.research.wallets.analysis import analyze, format_report, row_to_trade
from predix.research.wallets.stability import (
    classify_outcome_window,
    non_overlapping_windows,
    stability_analysis,
)

BASE = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def _ts(minutes_ago: int) -> int:
    return int(BASE.timestamp()) - minutes_ago * 60


def _row(**overrides):
    base = {
        "event_id": "polymarket:stability",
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


def test_classify_signal_flat_price():
    """Один доминирующий адрес (≥50%) при неподвижной цене — signal."""
    trades = [
        _trade(size="10.0", wallet="0xdom", traded_at_ts=_ts(12)),
        _trade(size="2.0", wallet="0xa", traded_at_ts=_ts(11)),
        _trade(size="1.0", wallet="0xb", traded_at_ts=_ts(10)),
    ]
    metrics, cls = classify_outcome_window(trades)
    assert cls == "signal"
    assert metrics["top_buyer_share"] == 10.0 / 13.0
    assert metrics["move_pct"] == 0.0


def test_classify_price_shock():
    """Заметное движение цены (≥5%) — price_shock, даже при доминирующем адресе."""
    trades = [
        _trade(price="0.50", traded_at_ts=_ts(12)),
        _trade(price="0.60", traded_at_ts=_ts(10)),
        _trade(price="0.60", traded_at_ts=_ts(9)),
    ]
    _, cls = classify_outcome_window(trades)
    assert cls == "price_shock"


def test_classify_neutral_low_concentration():
    """Три независимых адреса без доминирующего — neutral."""
    trades = [
        _trade(size="1.0", wallet="0xa", traded_at_ts=_ts(12)),
        _trade(size="1.0", wallet="0xb", traded_at_ts=_ts(11)),
        _trade(size="1.0", wallet="0xc", traded_at_ts=_ts(10)),
    ]
    _, cls = classify_outcome_window(trades)
    assert cls == "neutral"


def test_classify_too_few_fills():
    """Меньше min_fills покупок — класс too_few, метрик нет."""
    trades = [_trade(wallet="0xdom"), _trade(wallet="0xdom", traded_at_ts=_ts(9))]
    metrics, cls = classify_outcome_window(trades, min_fills=3)
    assert cls == "too_few"
    assert metrics is None


def test_windows_do_not_lose_boundary_trade():
    """Сделка ровно на границе окна попадает в окно и не теряется."""
    t = _trade(traded_at_ts=int(datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc).timestamp()))
    start_epoch, windows = non_overlapping_windows([t], window_minutes=30)
    assert windows
    idx = (t.traded_at_ts - start_epoch) // (30 * 60)
    assert 0 <= idx < len(windows)


def test_stability_aggregates_over_windows():
    """Несколько окон: сигнал считается по окнам, повторяемость и серия — честно."""
    trades = []
    # Окно 1 (11:00–11:30): доминирующий адрес, цена ровная → signal
    for i, wallet in enumerate(["0xdom", "0xa", "0xb"]):
        trades.append(_trade(size="10.0" if i == 0 else "1.0", wallet=wallet, price="0.50",
                             traded_at_ts=int(datetime(2026, 12, 23, 11, 5 + i, tzinfo=timezone.utc).timestamp())))
    # Окно 2 (11:30–12:00): тот же адрес доминирует, цена ровная → signal (серия 2)
    for i, wallet in enumerate(["0xdom", "0xa", "0xb"]):
        trades.append(_trade(size="10.0" if i == 0 else "1.0", wallet=wallet, price="0.50",
                             traded_at_ts=int(datetime(2026, 12, 23, 11, 35 + i, tzinfo=timezone.utc).timestamp())))
    # Окно 3 (12:00–12:30): цена выросла на 10% → price_shock
    trades.append(_trade(size="1.0", wallet="0xa", price="0.50",
                         traded_at_ts=int(datetime(2026, 12, 23, 12, 1, tzinfo=timezone.utc).timestamp())))
    trades.append(_trade(size="1.0", wallet="0xb", price="0.60",
                         traded_at_ts=int(datetime(2026, 12, 23, 12, 2, tzinfo=timezone.utc).timestamp())))
    trades.append(_trade(size="1.0", wallet="0xc", price="0.55",
                         traded_at_ts=int(datetime(2026, 12, 23, 12, 3, tzinfo=timezone.utc).timestamp())))

    st = stability_analysis(trades, as_of=datetime(2026, 12, 23, 12, 30, tzinfo=timezone.utc), window_minutes=30)
    assert st["n_windows"] == 3
    assert st["classes"]["signal"] == 2
    assert st["classes"]["price_shock"] == 1
    assert st["signal_outcomes"] == 1
    assert st["repeated_outcomes"] == 1
    assert st["longest_run"] == 2
    assert st["windows_with_signal"] == 2
    assert st["span"]["start"] == "2026-12-23T11:05:00Z"
    assert st["span"]["end"] == "2026-12-23T12:03:00Z"


def test_stability_empty():
    """Пустой ввод не падает."""
    st = stability_analysis([], as_of=BASE)
    assert st["n_windows"] == 0
    assert st["classes"]["signal"] == 0


def test_report_renders_stability_section():
    """Отчёт содержит раздел устойчивости и числа из stability_analysis."""
    trades = []
    for i, wallet in enumerate(["0xdom", "0xa", "0xb"]):
        trades.append(_trade(size="10.0" if i == 0 else "1.0", wallet=wallet, price="0.50",
                             traded_at_ts=_ts(10 - i)))
    report = analyze(trades, as_of=BASE)
    st = stability_analysis(trades, as_of=BASE, window_minutes=30)
    text = format_report(report, source_label="test", is_demo=True, stability=st)
    assert "Статистическая устойчивость сигнала" in text
    assert "концентрация без скачка цены (signal)" in text
    assert "Демонстрационные данные" in text
