from __future__ import annotations

from decimal import Decimal

from predix.audit.http import HttpClient
from predix.audit.polymarket import (
    buy_cost,
    json_list,
    outcome_winner,
    parse_book,
)
from predix.audit.ranges import parse_range_label, value_in_range
from predix.audit.timeutil import parse_utc
from predix.audit.weather import parse_iem_asos


def test_parse_range_label_formats():
    assert parse_range_label("≤57°F") == (None, 57)
    assert parse_range_label("57°F or below") == (None, 57)
    assert parse_range_label("58–59°F") == (58, 59)
    assert parse_range_label("58-59°F") == (58, 59)
    assert parse_range_label("58°F to 59°F") == (58, 59)
    assert parse_range_label("≥60°F") == (60, None)
    assert parse_range_label("46°F or higher") == (46, None)
    assert parse_range_label("<29°F") == (None, 28)
    assert parse_range_label(">60°F") == (61, None)
    assert parse_range_label("") is None
    assert parse_range_label("непонятно") is None


def test_value_in_range_and_boundaries():
    assert value_in_range(57.0, (None, 57)) is True
    assert value_in_range(58.0, (None, 57)) is False
    assert value_in_range(58.0, (58, 59)) is True
    assert value_in_range(59.0, (58, 59)) is True
    assert value_in_range(60.0, (60, None)) is True
    assert value_in_range(None, (60, None)) is None


def test_parse_iem_asos_csv():
    text = "station,valid,tmpf\nLGA,2026-02-19 00:51,37.00\nLGA,2026-02-19 01:51,M\nLGA,2026-02-19 02:51,36.00\n"
    rows = parse_iem_asos(text)
    assert len(rows) == 3
    assert rows[0][1] == Decimal("37.00")
    assert rows[1][1] is None
    assert rows[2][0].strftime("%H:%M") == "02:51"


def test_buy_cost_matches_spec_t06():
    # T06 ТЗ: 10 YES, 4 по $0,20 и 6 по $0,25 → C=$2,30, VWAP=$0,23
    asks = [
        {"price": Decimal("0.20"), "size": Decimal("4")},
        {"price": Decimal("0.25"), "size": Decimal("6")},
    ]
    res = buy_cost(asks, Decimal("10"))
    assert res["filled"] == Decimal("10")
    assert res["cost"] == Decimal("2.30")
    assert res["vwap"] == Decimal("0.23")
    assert res["unfilled"] == Decimal("0")


def test_buy_cost_limit_price_and_partial():
    asks = [
        {"price": Decimal("0.20"), "size": Decimal("4")},
        {"price": Decimal("0.30"), "size": Decimal("6")},
    ]
    res = buy_cost(asks, Decimal("10"), limit_price=Decimal("0.25"))
    assert res["filled"] == Decimal("4")
    assert res["cost"] == Decimal("0.80")
    assert res["unfilled"] == Decimal("6")


def test_parse_book_sorts_and_reports_best():
    raw = {
        "bids": [{"price": "0.01", "size": "5"}, {"price": "0.55", "size": "2"}],
        "asks": [{"price": "0.60", "size": "3"}, {"price": "0.58", "size": "7"}],
        "timestamp": "123",
        "hash": "abc",
    }
    book = parse_book(raw)
    assert book["best_bid"] == Decimal("0.55")
    assert book["best_ask"] == Decimal("0.58")
    assert [lv["price"] for lv in book["asks"]] == [Decimal("0.58"), Decimal("0.60")]


def test_outcome_winner_parsing():
    assert outcome_winner({"outcomes": '["Yes", "No"]', "outcomePrices": '["1", "0"]'}) == "YES"
    assert outcome_winner({"outcomes": ["Yes", "No"], "outcomePrices": ["0", "1"]}) == "NO"
    assert outcome_winner({"outcomes": '["Yes", "No"]', "outcomePrices": '["0.5", "0.5"]'}) is None
    assert json_list('[1, 2]') == [1, 2]
    assert json_list(None) == []


def test_parse_utc_variants():
    assert parse_utc("2026-02-20T09:25:40Z").hour == 9
    assert parse_utc("2026-02-20 09:25:40+00").hour == 9
    assert parse_utc(None) is None
    assert parse_utc("не дата") is None


def test_http_store_is_idempotent(tmp_path):
    client = HttpClient(raw_dir=tmp_path)
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    r1 = client._store("https://example.test/x", 200, now, "application/json", b'{"a":1}', "cat")
    meta_before = r1.path.with_suffix("").with_suffix(".meta.json")
    meta_text = meta_before.read_text(encoding="utf-8")
    r2 = client._store("https://example.test/x", 200, now, "application/json", b'{"a":1}', "cat")
    assert r1.path == r2.path
    assert meta_before.read_text(encoding="utf-8") == meta_text
    assert len(list((tmp_path / "cat").glob("*.json"))) == 2  # один файл данных + один meta
