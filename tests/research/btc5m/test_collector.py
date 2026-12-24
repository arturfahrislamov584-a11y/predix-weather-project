"""Тесты сборщика тиков Chainlink BTC/USD и разбора ответа потока.

Все фикстуры в этом файле — SYNTHETIC: времена и цены выдуманы для проверки
пайплайна и честной обработки ошибок. Сетевой поток на 2026-12-24 отдаёт
HTTP 429 (см. reports/research/btc5m/README.md), поэтому реальные тики
тестами не покрываются.
"""
from __future__ import annotations

import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from predix.research.btc5m.collector import (
    CollectResult,
    collect,
    parse_stream_payload,
    poll_collect,
    write_jsonl,
)
from predix.research.btc5m.messages import load_messages

RECEIVED = datetime(2026, 4, 25, 13, 0, 0, tzinfo=timezone.utc)
HTTP_429_URL = "https://data.chain.link/streams/btc-usd"


def _synthetic_ticks():
    # SYNTHETIC фикстуры: формат ответа похож на ожидаемое JSON-тело
    return {
        "data": [
            {"id": "t1", "price": "77600.97", "timestamp": "2026-04-25T13:05:00Z"},
            {"id": "t2", "price": "77610.50", "timestamp": 1777122300},
            {"price": "77620.10", "timestamp": "2026-04-25T13:05:30Z"},
        ]
    }


def test_parse_stream_payload_list_and_container():
    msgs = parse_stream_payload(_synthetic_ticks(), received_at=RECEIVED)
    assert len(msgs) == 3
    assert msgs[0].message_id == "t1"
    assert msgs[0].source == "chainlink_btc_usd"
    assert msgs[0].source_ts == datetime(2026, 4, 25, 13, 5, 0, tzinfo=timezone.utc)
    assert msgs[0].received_at == RECEIVED
    assert msgs[1].price == msgs[1].price  # Decimal
    from decimal import Decimal

    assert msgs[1].price == Decimal("77610.50")
    assert msgs[2].message_id == "chainlink_btc_usd-2026-04-25T13:05:30+00:00"  # derived id

    msgs_list = parse_stream_payload(_synthetic_ticks()["data"], received_at=RECEIVED)
    assert msgs_list[0].price == msgs[0].price


def test_parse_stream_payload_supports_epoch_ms_and_missing_id():
    payload = [{"price": "77600.97", "source_ts": 1777122300000}]
    msgs = parse_stream_payload(payload, received_at=RECEIVED)
    assert msgs[0].source_ts == datetime.fromtimestamp(1777122300, tz=timezone.utc)


def test_parse_stream_payload_rejects_malformed():
    with pytest.raises(ValueError):
        parse_stream_payload({"not": "a list"}, received_at=RECEIVED)
    with pytest.raises(ValueError):
        parse_stream_payload([{"price": "1.00"}], received_at=RECEIVED)
    with pytest.raises(ValueError):
        parse_stream_payload("bad", received_at=RECEIVED)


def test_collect_writes_only_real_messages(tmp_path):
    out = tmp_path / "messages.jsonl"
    result = collect(HTTP_429_URL, out=out, fetcher=lambda url: _synthetic_ticks())
    assert result.ok is True
    assert result.status == 200
    assert result.received_at_mode == "collection_time"
    assert len(result.messages) == 3
    assert Path(result.out).exists()

    messages = load_messages(out)
    assert [m.message_id for m in messages] == ["t1", "t2", "chainlink_btc_usd-2026-04-25T13:05:30+00:00"]

    meta = json.loads(Path(result.out).with_suffix(".meta.json").read_text(encoding="utf-8"))
    assert meta["received_at_mode"] == "collection_time"
    assert meta["message_count"] == 3
    assert "не" in meta["note"] or "не измеряется" in meta["note"] or "огранич" in meta["note"]


def test_collect_http_429_writes_nothing(tmp_path):
    out = tmp_path / "messages.jsonl"

    def failing(url):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", hdrs={}, fp=None)

    result = collect(HTTP_429_URL, out=out, fetcher=failing)
    assert result.ok is False
    assert result.status == 429
    assert "429" in result.error
    assert result.messages == []
    assert result.out is None
    assert not out.exists()  # честно: вывод не создан


def test_collect_network_error_writes_nothing(tmp_path):
    out = tmp_path / "messages.jsonl"

    def failing(url):
        raise OSError("connection refused")

    result = collect(HTTP_429_URL, out=out, fetcher=failing)
    assert result.ok is False
    assert result.status is None
    assert "не выполнен" in result.error
    assert not out.exists()


def test_poll_collect_assigns_poll_time_per_new_tick(tmp_path):
    fake_clock = {"now": datetime(2026, 4, 25, 13, 0, 0, tzinfo=timezone.utc)}
    ticks_seen = []

    def fake_now():
        return fake_clock["now"]

    def fake_sleep(seconds):
        fake_clock["now"] += timedelta(seconds=seconds)

    def fake_fetcher(url):
        now = fake_now()
        received_idx = int((now - datetime(2026, 4, 25, 13, 0, 0, tzinfo=timezone.utc)).total_seconds())
        ticks_seen.append((now, received_idx))
        # на первом опросе 1 тик, на втором тика 2, на третьем тиков нет (повтор)
        if received_idx < 1:
            return {"data": [{"id": "t1", "price": "77600.97", "timestamp": "2026-04-25T13:00:00Z"}]}
        if received_idx < 2:
            return {"data": [
                {"id": "t1", "price": "77600.97", "timestamp": "2026-04-25T13:00:00Z"},
                {"id": "t2", "price": "77610.50", "timestamp": "2026-04-25T13:00:05Z"},
            ]}
        return {"data": []}

    out = tmp_path / "messages.jsonl"
    result = poll_collect(
        HTTP_429_URL,
        duration_seconds=3.0,
        poll_seconds=1.0,
        out=out,
        fetcher=fake_fetcher,
        now_fn=fake_now,
        sleep_fn=fake_sleep,
    )
    assert result.ok is True
    assert result.received_at_mode == "poll_observed"
    assert len(result.messages) == 2  # повторы одного тика пропускаются
    ids = [m.message_id for m in result.messages]
    assert ids == ["t1", "t2"]
    assert result.messages[0].received_at == datetime(2026, 4, 25, 13, 0, 0, tzinfo=timezone.utc)
    assert result.messages[1].received_at == datetime(2026, 4, 25, 13, 0, 1, tzinfo=timezone.utc)
    assert Path(result.out).exists()


def test_poll_collect_http_429_records_errors_and_writes_nothing(tmp_path):
    fake_clock = {"now": datetime(2026, 4, 25, 13, 0, 0, tzinfo=timezone.utc)}

    def fake_now():
        return fake_clock["now"]

    def fake_sleep(seconds):
        fake_clock["now"] += timedelta(seconds=seconds)

    def failing(url):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", hdrs={}, fp=None)

    out = tmp_path / "messages.jsonl"
    result = poll_collect(
        HTTP_429_URL,
        duration_seconds=2.0,
        poll_seconds=1.0,
        out=out,
        fetcher=failing,
        now_fn=fake_now,
        sleep_fn=fake_sleep,
    )
    assert result.ok is False
    assert result.status == 429
    assert result.errors  # хотя бы один опрос попал в ошибки
    assert result.messages == []
    assert not out.exists()


def test_write_jsonl_roundtrip(tmp_path):
    out = tmp_path / "sub" / "messages.jsonl"
    msgs = parse_stream_payload(
        [{"id": "m1", "price": "77600.97", "timestamp": "2026-04-25T13:05:00Z"}],
        received_at=RECEIVED,
    )
    write_jsonl(msgs, out)
    loaded = load_messages(out)
    assert len(loaded) == 1
    assert loaded[0].message_id == "m1"
