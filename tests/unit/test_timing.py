from datetime import date
from types import SimpleNamespace

import pytest

from predix.models.timing import best, estimate, panel, split


def test_price_limits_and_fee():
    assert estimate(.099, .01, True) is None
    assert estimate(1, .01, True) is None
    assert estimate(.10, .01, True) == pytest.approx(89.91)
    assert estimate(.50, .01, False) == pytest.approx(-10.05)


def test_choice_excludes_last_open_day_and_test_outcomes():
    rows = [
        dict(day="2026-11-29", pnl=[0, 1, 1, None]),
        dict(day="2026-11-30", pnl=[20, 0, 0, None]),
        dict(day="2026-12-01", pnl=[30, -5, 2, None]),
    ]
    train, check = split(rows, date(2026, 12, 1))
    assert train == rows[:1] and check == rows[-1:]
    assert best(train) == 1
    assert best(check) == 0


def test_ties_are_not_broken_using_the_winner():
    assert panel(None, {"ens": {"probs": [.5, .5]}}, "UTC") is None


def test_fixed_pick_needs_all_four_fresh_prices():
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE outcomes(event_id,outcome_id,fees_enabled,fee_rate);
        INSERT INTO outcomes VALUES ('e','a',1,0.01);
        CREATE TABLE market_price_points(event_id,outcome_id,price,as_of,ts);
    """)
    row = dict(day="2026-12-01", event_id="e", ens={"probs": [.7,.3]},
               outcome_ids=["a","b"], winner_idx=0)
    reg = SimpleNamespace(conn=db)
    for stamp in ("11-30T17", "11-30T23", "12-01T13", "12-01T17"):
        t = f"2026-{stamp}:00:00Z"
        db.execute("INSERT INTO market_price_points VALUES ('e','a',.5,?,unixepoch(?))", (t,t))
    assert panel(reg,row,"America/New_York")["pnl"] == [9.95]*4
    db.execute("UPDATE market_price_points SET ts=ts-901 WHERE as_of=?", (t,))
    assert panel(reg,row,"America/New_York") is None
    db.close()
