from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from predix.audit.polymarket import summarize_event
from predix.execution.paper import run_decide
from predix.execution.reconcile import run_reconcile
from predix.execution.valuation import evaluate_buy_no, evaluate_portfolio
from predix.rules.loader import load_profile, load_station
from predix.storage.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "migrations" / "sqlite"
STATION = REPO_ROOT / "configs" / "stations" / "klga.yaml"
PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"
RISK = REPO_ROOT / "configs" / "go_no_go.yaml"

DECISION_AT = "2026-12-23T17:00:00Z"
EVENT_KEY = "polymarket:555"


def _market(mid: str, label: str, fee_rate: float = 0.01) -> dict:
    return {
        "id": mid,
        "slug": mid,
        "groupItemTitle": label,
        "question": "q",
        "conditionId": f"0x{mid}",
        "clobTokenIds": json.dumps([f"yes-{mid}", f"no-{mid}"]),
        "volumeNum": 100,
        "liquidityNum": 50,
        "spread": 0.02,
        "bestBid": 0.3,
        "bestAsk": 0.32,
        "orderPriceMinTickSize": 0.001,
        "orderMinSize": 5,
        "feesEnabled": True,
        "feeSchedule": {"rate": fee_rate, "takerOnly": True, "rebateRate": 0.25},
        "negRisk": True,
        "acceptingOrders": True,
        "closed": False,
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["0.5", "0.5"]',
        "resolutionSource": "https://example.test/rules",
    }


def _raw_event(event_id: str = "555", end_date: str = "2026-12-24T12:00:00Z") -> dict:
    return {
        "id": event_id,
        "slug": f"highest-temperature-in-nyc-on-december-24-2026-{event_id}",
        "title": "Will the highest temperature ...",
        "startDate": "2026-12-23T07:00:00Z",
        "endDate": end_date,
        "closed": False,
        "closedTime": None,
        "description": "rules text",
        "seriesSlug": "nyc-daily-weather",
        "markets": [
            _market("m1", "≤57°F"),
            _market("m2", "58°F to 59°F"),
            _market("m3", "≥60°F"),
        ],
    }


def _book(ask_price: str, size: str = "100") -> dict:
    asks = [{"price": Decimal(ask_price), "size": Decimal(size)}]
    bids = [{"price": Decimal(ask_price) - Decimal("0.02"), "size": Decimal(size)}]
    return {
        "timestamp": "1700000000000",
        "hash": "h",
        "bids": bids,
        "asks": asks,
        "best_bid": bids[0]["price"],
        "best_ask": asks[0]["price"],
    }


def _seed_registry(
    base: Path,
    *,
    sides: tuple[str, ...] = ("YES", "NO"),
    snapshot_outcomes: tuple[str, ...] = ("m1", "m2", "m3"),
    yes_asks: dict[str, str] | None = None,
    no_asks: dict[str, str] | None = None,
    fetched_at: str = DECISION_AT,
) -> tuple[Registry, dict]:
    base.mkdir(parents=True, exist_ok=True)
    reg = Registry(base / "predix.db", migrations_dir=MIGRATIONS)
    station = load_station(STATION)
    profile = load_profile(PROFILE).profile
    reg.upsert_station(station)
    reg.upsert_profile(profile)

    # климатология: 10 лет вокруг дня события (50..62 °F) — источник вероятностей в тесте
    for year in range(2016, 2026):
        for day in range(1, 32):
            tmax = 50 + (day % 13)
            reg.upsert_daily_actual(
                station_id="KLGA", date=f"{year}-12-{day:02d}", tmax_f=float(tmax),
                n_values=24, max_time_local=f"{year}-12-{day:02d} 14:00", source="iem_asos",
            )

    reg.conn.execute("UPDATE daily_actuals SET first_seen_at='2026-01-01T00:00:00Z'")
    reg.conn.execute("UPDATE resolution_profiles SET status='RULES_VERIFIED'")
    ev = summarize_event(_raw_event())
    ev["series_id"] = "10005"
    key, _ = reg.upsert_event(
        ev, station_id="KLGA", profile_id=profile.profile_id, profile_version=profile.version,
    )
    reg.upsert_outcomes(key, ev["markets"])

    yes_asks = yes_asks or {"m1": "0.45", "m2": "0.30", "m3": "0.30"}
    no_asks = no_asks or {"m1": "0.45", "m2": "0.55", "m3": "0.30"}
    tokens = {r["outcome_id"]: (r["token_yes"], r["token_no"]) for r in reg.conn.execute(
        "SELECT outcome_id, token_yes, token_no FROM outcomes WHERE event_id=?", (key,)
    )}
    for oid in snapshot_outcomes:
        ty, tn = tokens[oid]
        if "YES" in sides:
            reg.upsert_market_snapshot(
                event_id=key, outcome_id=oid, token_id=ty, side="YES",
                book=_book(yes_asks[oid]), fetched_at=fetched_at,
            )
        if "NO" in sides:
            reg.upsert_market_snapshot(
                event_id=key, outcome_id=oid, token_id=tn, side="NO",
                book=_book(no_asks[oid]), fetched_at=fetched_at,
            )
    return reg, {"profile": profile, "event_key": key}


def _decide(reg: Registry, tmp_path: Path, **overrides) -> dict:
    kw = dict(
        event_id=EVENT_KEY, decision_at=DECISION_AT, size=10, bankroll=500,
        reports_dir=tmp_path / "reports", data_dir=tmp_path / "data", risk_config=RISK,
    )
    kw.update(overrides)
    return run_decide(reg, **kw)


# --- NO и портфель ---------------------------------------------------------
def test_evaluate_buy_no_complement():
    asks_no = [{"price": Decimal("0.30"), "size": Decimal("100")}]
    val = evaluate_buy_no(Decimal(10), Decimal("0.75"), asks_no, fee_rate=Decimal("0.01"))
    assert val["filled"] == Decimal(10)
    assert val["cost"] == Decimal("3.00")
    assert val["fee"] == Decimal("0.021")
    assert val["total_cost"] == Decimal("3.021")
    assert val["edge"] == Decimal("0.45")
    assert val["ev"] == Decimal(10) * Decimal("0.75") - Decimal("3.021")


def test_portfolio_no_side():
    pf = evaluate_portfolio(
        [{"outcome_id": "a", "size": 1, "cost": Decimal("0.30"), "side": "NO"}],
        {"a": Decimal("0.2"), "b": Decimal("0.8")},
    )
    profits = {s["outcome_id"]: s["profit"] for s in pf["scenarios"]}
    assert profits == {"a": Decimal("-0.30"), "b": Decimal("0.70")}
    assert pf["ev"] == Decimal("0.5")
    assert pf["worst_loss"] == Decimal("0.30")


def test_decide_auto_chooses_no_when_better(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path)
    payload = _decide(reg, tmp_path)
    assert payload["status"] == "PAPER_ORDER"
    assert payload["chosen_side"] == "NO"
    assert payload["chosen_outcome_id"] == "m3"
    assert payload["order"]["side"] == "NO"
    assert payload["order"]["filled"] == 10
    # YES-only режим — выбирает YES
    p_yes = _decide(reg, tmp_path, side="YES", decision_at="2026-12-23T18:00:00Z")
    assert p_yes["chosen_side"] == "YES"
    reg.close()


def test_risk_limit_from_go_no_go(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path)
    # 2% от банка 500 = $10; size 40 при ask ~0.30 → полная стоимость > $10 у всех кандидатов
    payload = _decide(reg, tmp_path, size=40)
    assert payload["status"] == "NO_TRADE"
    assert "RISK_LIMIT_EXCEEDED" in payload["reasons"]
    assert payload["order"] is None
    reg.close()


# --- T09: разрыв обновлений, смена токена, противоречивые правила ----------
def test_t09_token_change_blocks(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path)
    reg.conn.execute(
        "UPDATE outcomes SET token_yes='token-changed' WHERE event_id=? AND outcome_id='m1'",
        (EVENT_KEY,),
    )
    reg.conn.commit()
    payload = _decide(reg, tmp_path)
    assert payload["status"] == "NO_TRADE"
    assert "TOKEN_CHANGED" in payload["reasons"]
    assert payload["order"] is None
    reg.close()


def test_t09_book_gap_blocks(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path, snapshot_outcomes=("m1",))
    payload = _decide(reg, tmp_path)
    assert payload["status"] == "NO_TRADE"
    assert "BOOK_GAP" in payload["reasons"]
    reg.close()


def test_t09_rules_review_and_verified_required(tmp_path: Path):
    reg, meta = _seed_registry(tmp_path)
    reg.conn.execute("UPDATE resolution_profiles SET status='RULES_PARSED'")
    payload = _decide(reg, tmp_path)
    assert payload["status"] == "NO_TRADE"
    assert "RULES_NOT_VERIFIED" in payload["reasons"]
    reg.conn.execute(
        "UPDATE resolution_profiles SET status='REVIEW_REQUIRED' WHERE profile_id=?",
        (meta["profile"].profile_id,),
    )
    reg.conn.commit()
    payload2 = _decide(reg, tmp_path, require_verified_rules=True,
                       decision_at="2026-12-23T17:10:00Z")
    assert payload2["status"] == "NO_TRADE"
    assert "RULES_REVIEW_REQUIRED" in payload2["reasons"]
    reg.close()


def test_t09_stale_snapshot_blocks(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path, fetched_at="2026-12-23T10:00:00Z")
    payload = _decide(reg, tmp_path)
    assert payload["status"] == "NO_TRADE"
    assert "DATA_STALE" in payload["reasons"]
    reg.close()


# --- T10: сбой после фиксации и повтор задания -----------------------------
def test_t10_repeat_after_crash_single_position(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path)
    kw = dict(event_id=EVENT_KEY, decision_at=DECISION_AT, size=10, bankroll=500,
              reports_dir=tmp_path / "reports", data_dir=tmp_path / "data", risk_config=RISK)
    p1 = run_decide(reg, **kw)
    assert p1["status"] == "PAPER_ORDER"
    balance = reg.ledger_balance()
    assert reg.counts()["paper_orders"] == 1
    assert reg.conn.execute("SELECT COUNT(*) c FROM ledger WHERE entry_type='BUY'").fetchone()["c"] == 1

    # повтор того же задания — возвращается прежнее решение
    p2 = run_decide(reg, **kw)
    assert p2.get("reused") is True
    assert p2["order"]["order_id"] == p1["order"]["order_id"]
    assert reg.counts()["paper_orders"] == 1
    assert reg.ledger_balance() == balance

    # сбой после списания BUY, но до фиксации решения: повтор не списывает дважды
    reg.conn.execute("DELETE FROM decisions WHERE decision_id=?", (p1["decision_id"],))
    reg.conn.commit()
    p3 = run_decide(reg, **kw)
    assert p3["status"] == "PAPER_ORDER"
    assert p3["order"]["order_id"] == p1["order"]["order_id"]
    assert reg.counts()["paper_orders"] == 1
    assert reg.conn.execute("SELECT COUNT(*) c FROM ledger WHERE entry_type='BUY'").fetchone()["c"] == 1
    assert reg.ledger_balance() == balance
    reg.close()


# --- T11: VOID, DISPUTED, MISSING и расхождение в сводке reconcile ----------
def _seed_settled_event(reg: Registry, profile, event_num: int, winner_id: str | None,
                        status: str) -> str:
    ev = summarize_event(_raw_event(event_id=str(event_num)))
    ev["series_id"] = "10005"
    key, _ = reg.upsert_event(
        ev, station_id="KLGA", profile_id=profile.profile_id, profile_version=profile.version,
    )
    reg.upsert_outcomes(key, ev["markets"])
    reg.conn.execute(
        "INSERT OR REPLACE INTO settlements(event_id, version, status, official_winner_outcome_id, "
        "received_at) VALUES (?, 1, ?, ?, ?)",
        (key, status, winner_id, DECISION_AT),
    )
    reg.conn.commit()
    return key


def _add_order(reg: Registry, order_id: str, event_key: str, outcome_id: str, side: str,
               filled: int, total_cost: str) -> None:
    reg.save_paper_order(
        {
            "order_id": order_id, "decision_id": f"dec-{order_id}", "event_id": event_key,
            "outcome_id": outcome_id, "side": side, "requested_size": filled, "limit_price": None,
            "status": "FILLED", "filled": filled, "cost": total_cost, "fee": "0",
            "total_cost": total_cost, "vwap": "0.2", "created_at": DECISION_AT,
        },
        [{"price": "0.2", "size": filled}],
    )
    reg.add_ledger_entry("BUY", -Decimal(total_cost), order_id=order_id, event_id=event_key,
                         note="buy")


def test_t11_void_disputed_missing_summary(tmp_path: Path):
    reg, meta = _seed_registry(tmp_path)
    profile = meta["profile"]
    reg.add_ledger_entry("DEPOSIT", Decimal("500"), note="initial")

    ev_a = _seed_settled_event(reg, profile, 701, "m2", "RESOLVED")
    ev_b = _seed_settled_event(reg, profile, 702, "m1", "RESOLVED")
    ev_c = _seed_settled_event(reg, profile, 703, None, "VOID")
    ev_d = _seed_settled_event(reg, profile, 704, None, "DISPUTED")
    ev_e = _seed_settled_event(reg, profile, 705, None, "MISSING")
    ev_f = _seed_settled_event(reg, profile, 706, None, "PENDING")

    _add_order(reg, "ord-A", ev_a, "m2", "YES", 10, "2")   # YES m2, победитель m2 → +10, pnl +8
    _add_order(reg, "ord-B", ev_b, "m2", "YES", 10, "2")   # YES m2, победитель m1 → 0, pnl -2
    _add_order(reg, "ord-G", ev_a, "m1", "NO", 10, "3")    # NO m1, победитель m2 → +10, pnl +7
    _add_order(reg, "ord-C", ev_c, "m1", "YES", 10, "1")   # VOID
    _add_order(reg, "ord-D", ev_d, "m1", "YES", 10, "1")   # DISPUTED
    _add_order(reg, "ord-E", ev_e, "m1", "YES", 10, "1")   # MISSING
    _add_order(reg, "ord-F", ev_f, "m1", "YES", 10, "1")   # PENDING

    balance_before = reg.ledger_balance()
    res = run_reconcile(reg, out_dir=tmp_path / "reports", data_dir=tmp_path / "data")
    c = res["counters"]
    assert c["orders"] == 7 and c["filled_orders"] == 7
    assert c["settled"] == 3 and c["won"] == 2 and c["lost"] == 1
    assert c["pending"] == 1 and c["void"] == 1 and c["disputed"] == 1 and c["missing"] == 1
    assert c["payout_total"] == "20"
    assert c["realized_pnl"] == "13"
    statuses = {it["order_id"]: it["settlement_status"] for it in res["items"]}
    assert statuses == {
        "ord-A": "RESOLVED", "ord-B": "RESOLVED", "ord-G": "RESOLVED", "ord-C": "VOID",
        "ord-D": "DISPUTED", "ord-E": "MISSING", "ord-F": "PENDING",
    }
    # только рассчитанные получили SETTLEMENT; VOID/DISPUTED/MISSING — без выплат и возвратов
    n_settle = reg.conn.execute(
        "SELECT COUNT(*) c FROM ledger WHERE entry_type='SETTLEMENT'"
    ).fetchone()["c"]
    assert n_settle == 3
    for oid in ("ord-C", "ord-D", "ord-E", "ord-F"):
        assert not reg.ledger_has_entry("SETTLEMENT", oid)
    for oid in ("ord-C", "ord-D", "ord-E"):
        assert row_payout_is_none(reg, oid)
    # PENDING не фиксируется в order_settlements — перепроверяется при каждом запуске
    assert reg.get_order_settlement("ord-F") is None
    assert reg.ledger_balance() == balance_before + Decimal("20")

    # повтор reconcile идемпотентен
    res2 = run_reconcile(reg, out_dir=tmp_path / "reports", data_dir=tmp_path / "data")
    assert res2["counters"]["settled"] == 3
    assert res2["counters"]["payout_total"] == "20"
    assert reg.conn.execute(
        "SELECT COUNT(*) c FROM ledger WHERE entry_type='SETTLEMENT'"
    ).fetchone()["c"] == 3
    assert reg.ledger_balance() == balance_before + Decimal("20")

    md = (tmp_path / "reports" / "reconcile.md").read_text(encoding="utf-8")
    for status in ("VOID", "DISPUTED", "MISSING", "PENDING", "RESOLVED"):
        assert status in md
    assert (tmp_path / "data" / "reconcile.json").exists()
    reg.close()


def row_payout_is_none(reg: Registry, order_id: str) -> bool:
    row = reg.get_order_settlement(order_id)
    return row is not None and row["payout"] is None and row["pnl"] is None


# --- T12: два повтора эталонного события с одинаковыми артефактами ---------
def test_t12_repeat_same_inputs_and_money(tmp_path: Path):
    results = []
    for name in ("a", "b"):
        reg, _ = _seed_registry(tmp_path / name)
        results.append(_decide(reg, tmp_path / name))
        reg.close()
    a, b = results
    assert a["status"] == b["status"] == "PAPER_ORDER"
    assert a["inputs_hash"] == b["inputs_hash"]
    assert a["chosen_outcome_id"] == b["chosen_outcome_id"]
    assert a["chosen_side"] == b["chosen_side"]
    assert a["order"]["order_id"] == b["order"]["order_id"]
    assert a["order"]["total_cost"] == b["order"]["total_cost"]
    assert a["order"]["vwap"] == b["order"]["vwap"]
    pa = a["probabilities"]["climatology"]
    pb = b["probabilities"]["climatology"]
    assert len(pa) == len(pb)
    assert all(abs(x - y) < 1e-12 for x, y in zip(pa, pb))

def test_future_book_is_not_available(tmp_path):
    reg, _ = _seed_registry(tmp_path, fetched_at="2026-12-23T17:00:01Z")
    result = _decide(reg, tmp_path)
    assert "BOOK_MISSING" in result["reasons"]
    assert result["status"] == "NO_TRADE"
    reg.close()


def test_celsius_event_day_and_available_run(tmp_path):
    from datetime import date, datetime, timezone
    from predix.execution.paper import event_model_probabilities
    from predix.models.mvp import station_point

    reg, _ = _seed_registry(tmp_path)
    reg.conn.execute("UPDATE events SET end_at='2026-12-24T12:00:00Z'")
    reg.conn.execute("UPDATE outcomes SET unit='C', lower=CASE outcome_id WHEN 'm2' THEN 15 WHEN 'm3' THEN 16 END, "
                     "upper=CASE outcome_id WHEN 'm1' THEN 14 WHEN 'm2' THEN 15 END")
    reg.conn.execute("UPDATE daily_actuals SET tmax_f=59")
    point = station_point(reg, "KLGA")
    values = [{"valid_time": f"2026-12-{23 + h//24:02d}T{h%24:02d}:00:00Z",
               "value": 59, "horizon_hours": h + 12} for h in range(11, 35)]
    reg.insert_forecast_values(source="open_meteo_single_runs", model="ecmwf_ifs",
                               run_time="2026-12-22T12:00:00Z", point=point,
                               variable="temperature_2m", unit="F", values=values, raw_sha256=None)
    reg.conn.execute("UPDATE forecast_values SET ingested_at='2026-12-22T22:00:00Z'")
    kw = dict(event_id=EVENT_KEY, station_id="KLGA", timezone_name="Pacific/Auckland",
              decision_at=datetime(2026, 12, 22, 23, tzinfo=timezone.utc))
    result = event_model_probabilities(reg, **kw)
    assert result["day"] == date(2026, 12, 24)
    assert result["T"] == 15
    assert result["probs"]["climatology"] == [0, 1, 0]
    reg.conn.execute("UPDATE forecast_values SET ingested_at='2026-12-22T23:00:01Z' "
                     "WHERE valid_time='2026-12-24T10:00:00Z'")
    assert event_model_probabilities(reg, **kw)["T"] is None
    reg.close()

def test_prices_reject_future_and_stale_points(tmp_path):
    from datetime import datetime
    from predix.models.mvp import market_comparison

    reg, _ = _seed_registry(tmp_path)
    ts = int(datetime.fromisoformat(DECISION_AT).timestamp())
    results = [dict(event_id=EVENT_KEY, outcome_ids=["m1", "m2"], winner_idx=0,
                    labels=["a", "b"], day="2026-12-24")]
    for idx, oid in enumerate(results[0]["outcome_ids"]):
        reg.conn.execute(
            "INSERT INTO market_price_points(token_id,event_id,outcome_id,as_of,ts,price,resolution_seconds,fetched_at) "
            "VALUES (?,?,?,?,?,?,?,?)", (str(idx), EVENT_KEY, oid, DECISION_AT, ts, "0.5", 0, DECISION_AT)
        )
    for lag, expected in ((900, 1), (901, 0), (-1, 0)):
        reg.conn.execute("UPDATE market_price_points SET ts=? WHERE outcome_id='m1'", (ts-lag,))
        assert market_comparison(reg, results, timezone_name="America/New_York")["n_events"] == expected
    reg.close()
