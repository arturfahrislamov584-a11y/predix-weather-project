"""Тесты загрузки и валидации сообщений."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from predix.research.btc5m.messages import (
    Message, load_messages, parse_message, parse_price, dedup, sort_by_receipt,
)


def _msg(mid="m1", source_ts="2026-04-25T13:05:00Z", received_at="2026-04-25T13:05:01Z", price="77600.97"):
    return parse_message({
        "message_id": mid,
        "source": "chainlink_btc_usd",
        "source_ts": source_ts,
        "received_at": received_at,
        "price": price,
    })


def test_parse_message_keeps_decimal_precision():
    m = _msg(price="77600.97")
    assert m.price == Decimal("77600.97")
    assert isinstance(m.price, Decimal)


def test_parse_price_accepts_string_and_int():
    assert parse_price("77600.97") == Decimal("77600.97")
    assert parse_price(77600.97) == Decimal("77600.97")
    with pytest.raises(Exception):
        parse_price("not-a-number")


def test_parse_message_treats_naive_timestamps_as_utc():
    # parse_utc предполагает UTC для naive-меток (поведение общего helper)
    m = parse_message({
        "message_id": "m1", "source": "s",
        "source_ts": "2026-04-25T13:05:00",
        "received_at": "2026-04-25T13:05:01Z",
        "price": "1.00",
    })
    assert m.source_ts.utcoffset() is not None
    assert m.source_ts.hour == 13


def test_dedup_identical_payloads_are_duplicates():
    m1 = _msg(mid="m1", price="100.00")
    m2 = _msg(mid="m1", price="100.00")
    kept, counters = dedup([m1, m2])
    assert len(kept) == 1
    assert counters["duplicates"] == 1
    assert counters["conflicts"] == 0


def test_dedup_conflict_keeps_first_and_counts():
    m1 = _msg(mid="m1", price="100.00")
    m2 = _msg(mid="m1", price="100.01")
    kept, counters = dedup([m1, m2])
    assert len(kept) == 1
    assert kept[0].price == Decimal("100.00")
    assert counters["conflicts"] == 1


def test_sort_by_receipt_orders_by_received_time():
    a = _msg(mid="b", source_ts="2026-04-25T13:06:00Z", received_at="2026-04-25T13:06:05Z", price="1")
    b = _msg(mid="a", source_ts="2026-04-25T13:05:00Z", received_at="2026-04-25T13:05:01Z", price="1")
    ordered = sort_by_receipt([a, b])
    assert [m.message_id for m in ordered] == ["a", "b"]


def test_load_jsonl_from_tmp_file(tmp_path):
    p = tmp_path / "messages.jsonl"
    p.write_text(
        json.dumps({"message_id": "m1", "source": "s", "source_ts": "2026-04-25T13:05:00Z",
                    "received_at": "2026-04-25T13:05:01Z", "price": "77600.97"}) + "\n"
        + json.dumps({"message_id": "m2", "source": "s", "source_ts": "2026-04-25T13:06:00Z",
                      "received_at": "2026-04-25T13:06:02Z", "price": "77610.50"}) + "\n",
        encoding="utf-8",
    )
    loaded = load_messages(p)
    assert len(loaded) == 2
    assert loaded[0].message_id == "m1"
    assert loaded[1].price == Decimal("77610.50")


def test_load_csv_from_tmp_file(tmp_path):
    p = tmp_path / "messages.csv"
    p.write_text(
        "message_id,source,source_ts,received_at,price\n"
        "m1,s,2026-04-25T13:05:00Z,2026-04-25T13:05:01Z,77600.97\n"
        "m2,s,2026-04-25T13:10:00Z,2026-04-25T13:10:01Z,77615.10\n",
        encoding="utf-8",
    )
    loaded = load_messages(p)
    assert len(loaded) == 2
    assert loaded[1].price == Decimal("77615.10")


def test_load_invalid_row_raises(tmp_path):
    p = tmp_path / "bad.jsonl"
    p.write_text('{"message_id":"","source":"s","source_ts":"2026-04-25T13:05:00Z","received_at":"2026-04-25T13:05:01Z","price":"1"}\n',
                 encoding="utf-8")
    with pytest.raises(ValueError):
        load_messages(p)

