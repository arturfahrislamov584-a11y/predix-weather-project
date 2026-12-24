"""Тесты метрик задержки source_ts -> received_at и частоты тиков.

Все сообщения в этом файле — SYNTHETIC: времена и цены выдуманы для проверки
формул и порогов, это не реальные наблюдения Chainlink.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from predix.research.btc5m.latency import (
    analyze_messages,
    lag_stats,
    tick_interval_stats,
)
from predix.research.btc5m.messages import Message


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _m(mid: str, source_ts: str, received_at: str, price: str = "77600.00") -> Message:
    # SYNTHETIC fixture
    return Message(
        message_id=mid,
        source="chainlink_btc_usd",
        source_ts=_dt(source_ts),
        received_at=_dt(received_at),
        price=Decimal(price),
    )


def test_lag_stats_on_synthetic_fixture():
    # задержки: 2с, 2с, 4с -> min 2, median 2, mean 8/3, p95 2 + 0.9*(4-2)=3.8, max 4
    msgs = [
        _m("s1", "2026-04-25T13:05:00Z", "2026-04-25T13:05:02Z"),
        _m("s2", "2026-04-25T13:05:15Z", "2026-04-25T13:05:17Z"),
        _m("s3", "2026-04-25T13:05:30Z", "2026-04-25T13:05:34Z"),
    ]
    stats = lag_stats(msgs)
    assert stats.count == 3
    assert stats.min_seconds == 2.0
    assert stats.median_seconds == 2.0
    assert abs(stats.mean_seconds - 8 / 3) < 1e-9
    assert abs(stats.p95_seconds - 3.8) < 1e-9
    assert stats.max_seconds == 4.0
    assert stats.negative_count == 0


def test_lag_stats_empty():
    stats = lag_stats([])
    assert stats.count == 0
    assert stats.min_seconds is None
    assert stats.max_seconds is None
    assert stats.to_dict()["count"] == 0


def test_lag_stats_counts_negative_clock_skew():
    msgs = [
        _m("s1", "2026-04-25T13:05:00Z", "2026-04-25T13:04:59Z"),
        _m("s2", "2026-04-25T13:05:15Z", "2026-04-25T13:05:16Z"),
    ]
    stats = lag_stats(msgs)
    assert stats.negative_count == 1
    assert stats.min_seconds == -1.0
    assert stats.max_seconds == 1.0


def test_tick_interval_stats_deduplicates_same_source_ts():
    msgs = [
        _m("s1", "2026-04-25T13:04:45Z", "2026-04-25T13:04:47Z"),
        _m("s2", "2026-04-25T13:05:00Z", "2026-04-25T13:05:02Z"),
        _m("s3", "2026-04-25T13:05:00Z", "2026-04-25T13:05:03Z"),  # тот же source_ts
        _m("s4", "2026-04-25T13:05:15Z", "2026-04-25T13:05:17Z"),
    ]
    stats = tick_interval_stats(msgs)
    assert stats.count == 2
    assert stats.min_seconds == 15.0
    assert stats.median_seconds == 15.0
    assert stats.max_seconds == 15.0


def test_tick_interval_stats_single_tick():
    stats = tick_interval_stats([_m("s1", "2026-04-25T13:05:00Z", "2026-04-25T13:05:02Z")])
    assert stats.count == 0
    assert stats.median_seconds is None


def test_batch_collection_does_not_claim_tick_lag():
    # все received_at одинаковые -> пакетная запись, тиковая задержка не измерена
    batch = _dt("2026-04-25T13:10:30Z")
    msgs = [
        Message("s1", "chainlink_btc_usd", _dt("2026-04-25T13:05:00Z"), batch, Decimal("77600.00")),
        Message("s2", "chainlink_btc_usd", _dt("2026-04-25T13:05:15Z"), batch, Decimal("77601.00")),
    ]
    analysis = analyze_messages(msgs)
    assert analysis["received_at_mode"] == "collection_time"
    assert analysis["decision_frequency"]["tick_level_lag_measured"] is False
    assert analysis["decision_frequency"]["suggested_decision_offset_seconds"] is None
    assert "1 решение за окно" in analysis["decision_frequency"]["recommended_frequency"]
    # сами числа задержки посчитаны, но помечены как невалидные для тикового вывода
    assert analysis["lag_seconds"]["count"] == 2


def test_per_tick_mode_gives_decision_offset_from_p95():
    # SYNTHETIC: задержки 1с, 2с, 3с -> p95 = 1 + 0.9*(3-1) = 2.8 -> ceil = 3
    msgs = [
        _m("s1", "2026-04-25T13:05:00Z", "2026-04-25T13:05:01Z"),
        _m("s2", "2026-04-25T13:05:15Z", "2026-04-25T13:05:17Z"),
        _m("s3", "2026-04-25T13:05:30Z", "2026-04-25T13:05:33Z"),
    ]
    analysis = analyze_messages(msgs, received_at_mode="poll_observed")
    rec = analysis["decision_frequency"]
    assert rec["tick_level_lag_measured"] is True
    assert rec["suggested_decision_offset_seconds"] == 3
    assert "end + 3с" in rec["recommended_frequency"]
    assert analysis["received_at_mode"] == "poll_observed"


def test_analyze_empty_messages():
    analysis = analyze_messages([])
    assert analysis["message_count"] == 0
    assert analysis["received_at_mode"] == "none"
    assert analysis["decision_frequency"]["tick_level_lag_measured"] is False
    assert analysis["period_start"] is None
