"""Тесты проигрывателя: равенство, граница окон, позднее, дубль, out-of-order, разрыв."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from predix.research.btc5m.messages import Message
from predix.research.btc5m.player import replay_interval
from predix.research.btc5m.profile import EXAMPLE_PROFILE

START = datetime(2026, 4, 25, 13, 5, 0, tzinfo=timezone.utc)
END = datetime(2026, 4, 25, 13, 10, 0, tzinfo=timezone.utc)


def _msg(mid, source_ts, received_at, price):
    def _d(t):
        return datetime.fromisoformat(t.replace("Z", "+00:00"))

    return Message(
        message_id=mid,
        source="chainlink_btc_usd",
        source_ts=_d(source_ts),
        received_at=_d(received_at),
        price=Decimal(price),
    )


def _clean_stream(start_price="77600.97", end_price="77615.10"):
    """Чистый ряд: тиков каждые ~15-30 секунд, минимум 1 шаг ближе к окну."""
    return [
        _msg("s1", "2026-04-25T13:04:45Z", "2026-04-25T13:04:47Z", start_price),
        _msg("s2", "2026-04-25T13:05:30Z", "2026-04-25T13:05:32Z", "77601.50"),
        _msg("s3", "2026-04-25T13:07:00Z", "2026-04-25T13:07:02Z", "77610.00"),
        _msg("s4", "2026-04-25T13:09:00Z", "2026-04-25T13:09:01Z", end_price),
    ]


def test_clean_interval_up():
    res = replay_interval(_clean_stream(), EXAMPLE_PROFILE, START)
    assert res.outcome == "up"
    assert res.start_price == Decimal("77600.97")
    assert res.end_price == Decimal("77615.10")
    assert res.start_source_ts == datetime(2026, 4, 25, 13, 4, 45, tzinfo=timezone.utc)
    assert res.end_source_ts == datetime(2026, 4, 25, 13, 9, 0, tzinfo=timezone.utc)


def test_equality_goes_up():
    res = replay_interval(_clean_stream(start_price="77600.97", end_price="77600.97"), EXAMPLE_PROFILE, START)
    assert res.outcome == "up"


def test_down_when_price_drops():
    res = replay_interval(_clean_stream(start_price="77600.97", end_price="77500.00"), EXAMPLE_PROFILE, START)
    assert res.outcome == "down"


def test_boundary_shared_between_two_intervals():
    # Тик ровно на границе 13:10:00 принадлежит концу окна A и началу окна B
    messages = _clean_stream() + [
        _msg("b1", "2026-04-25T13:10:00Z", "2026-04-25T13:10:02Z", "77616.00"),
        _msg("b2", "2026-04-25T13:12:00Z", "2026-04-25T13:12:02Z", "77618.00"),
        _msg("b3", "2026-04-25T13:15:00Z", "2026-04-25T13:15:02Z", "77620.00"),
    ]
    res_a = replay_interval(messages, EXAMPLE_PROFILE, START)
    res_b = replay_interval(messages, EXAMPLE_PROFILE, END)
    # A не использует тик после своей границы (источник 13:10:00, получен 13:10:02 > decision_at)
    assert res_a.end_price == Decimal("77615.10")
    # B начинает со стартового источника 13:10:00? Смотрим — received 13:10:02 > start(13:10:00)
    # значит стартовая цена B — последний тиков с received <= start: тот же тик 13:09:00
    assert res_b.start_price == Decimal("77615.10")
    # ...но end цены B — тик 13:12:00 (после decision_at 13:15:00 не попадёт: received 13:15:02 > decision)
    assert res_b.end_price == Decimal("77618.00")


def test_late_message_excluded_after_decision_at():
    messages = _clean_stream() + [
        _msg("late", "2026-04-25T13:09:30Z", "2026-04-25T13:10:05Z", "77699.99"),
    ]
    res = replay_interval(messages, EXAMPLE_PROFILE, START)
    assert res.outcome == "up"
    assert res.end_price == Decimal("77615.10")  # поздний тик не использовался
    assert res.late_messages_seen == 1


def test_late_message_used_with_later_decision_at():
    messages = _clean_stream() + [
        _msg("late", "2026-04-25T13:09:30Z", "2026-04-25T13:10:05Z", "77699.99"),
    ]
    res = replay_interval(
        messages, EXAMPLE_PROFILE, START,
        decision_at=datetime(2026, 4, 25, 13, 10, 10, tzinfo=timezone.utc),
    )
    assert res.end_price == Decimal("77699.99")


def test_duplicate_message_does_not_change_outcome():
    messages = _clean_stream() + [
        _msg("s2", "2026-04-25T13:05:30Z", "2026-04-25T13:05:32Z", "77601.50"),  # дубль
    ]
    res1 = replay_interval(_clean_stream(), EXAMPLE_PROFILE, START)
    res2 = replay_interval(messages, EXAMPLE_PROFILE, START)
    assert res1.outcome == res2.outcome
    assert res2.duplicates_seen == 1
    assert res1.end_price == res2.end_price


def test_out_of_order_flagged_but_used():
    messages = _clean_stream() + [
        _msg("ooo", "2026-04-25T13:06:30Z", "2026-04-25T13:09:30Z", "77650.00"),
    ]
    res = replay_interval(messages, EXAMPLE_PROFILE, START)
    assert res.out_of_order_seen == 1
    # тик с более ранним source_ts не вытесняет свежий тик по границам окна
    assert res.end_price == Decimal("77615.10")


def test_boundary_gap_leads_to_not_determined():
    # тиков после 13:21 нет; окно [13:20, 13:25)
    messages = [
        _msg("g1", "2026-04-25T13:19:55Z", "2026-04-25T13:19:57Z", "77600.97"),
        _msg("g2", "2026-04-25T13:21:00Z", "2026-04-25T13:21:02Z", "77601.00"),
    ]
    res = replay_interval(messages, EXAMPLE_PROFILE, datetime(2026, 4, 25, 13, 20, 0, tzinfo=timezone.utc), gap_minutes=1)
    assert res.outcome == "not_determined"
    assert res.gap_before_boundary is True
    assert "разрыв" in res.reason


def test_missing_start_price_not_determined():
    messages = [
        _msg("m1", "2026-04-25T13:05:30Z", "2026-04-25T13:05:32Z", "77601.00"),
    ]
    res = replay_interval(messages, EXAMPLE_PROFILE, START)
    assert res.outcome == "not_determined"
    assert res.reason == "нет цены на старте окна"


def test_missing_end_price_not_determined():
    # только тик у начала окна: нет свежего тиков на границе -> разрыв
    messages = [
        _msg("m1", "2026-04-25T13:04:45Z", "2026-04-25T13:04:47Z", "77600.97"),
    ]
    res = replay_interval(messages, EXAMPLE_PROFILE, START)
    assert res.outcome == "not_determined"
    assert res.gap_before_boundary is True
    assert "разрыв" in res.reason


def test_repeat_same_outcome():
    messages = _clean_stream()
    r1 = replay_interval(messages, EXAMPLE_PROFILE, START)
    r2 = replay_interval(messages, EXAMPLE_PROFILE, START)
    assert r1.outcome == r2.outcome
    assert r1.end_price == r2.end_price
    assert r1.start_price == r2.start_price


def test_official_match_true_and_false():
    res = replay_interval(_clean_stream(), EXAMPLE_PROFILE, START, official_outcome="up")
    assert res.official_match is True
    res2 = replay_interval(_clean_stream(), EXAMPLE_PROFILE, START, official_outcome="down")
    assert res2.official_match is False


def test_official_not_determined_matches_not_determined():
    messages = [_msg("s", "2026-04-25T13:04:45Z", "2026-04-25T13:04:47Z", "1")]
    res = replay_interval(messages, EXAMPLE_PROFILE, START, official_outcome="not_determined")
    assert res.official_match is True


def test_official_not_determined_mismatch():
    res = replay_interval(_clean_stream(), EXAMPLE_PROFILE, START, official_outcome="not_determined")
    assert res.official_match is False

