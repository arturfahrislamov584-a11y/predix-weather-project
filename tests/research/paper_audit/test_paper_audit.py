"""Тесты аудита бумажного журнала (направление 08 «Paper»).

Проверяют: независимый пересчёт денег, повтор после сбоя, двойную проводку,
непроверенные правила, спорный итог, частичное исполнение — всё на временных
базах; реальная data/predix.db открывается только для чтения.
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from predix.audit.polymarket import summarize_event
from predix.execution.reconcile import run_reconcile
from predix.execution.paper import run_decide
from predix.research.paper_audit import (
    audit_journal,
    cli_default_parameters,
    load_risk_config,
    open_readonly,
    render_markdown,
    render_summary,
)
from predix.rules.loader import load_profile, load_station
from predix.storage.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = REPO_ROOT / "migrations" / "sqlite"
STATION = REPO_ROOT / "configs" / "stations" / "klga.yaml"
PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"
RISK = REPO_ROOT / "configs" / "go_no_go.yaml"
REAL_DB = REPO_ROOT / "data" / "predix.db"

DECISION_AT = "2026-12-23T17:00:00Z"
EVENT_KEY = "polymarket:555"


# --- утилиты-хелперы (минимальный seed, как в тестах симулятора) -----------

def _market(mid: str, label: str, fee_rate: float = 0.01) -> dict:
    return {
        "id": mid, "slug": mid, "groupItemTitle": label, "question": "q",
        "conditionId": f"0x{mid}",
        "clobTokenIds": json.dumps([f"yes-{mid}", f"no-{mid}"]),
        "volumeNum": 100, "liquidityNum": 50, "spread": 0.02,
        "bestBid": 0.3, "bestAsk": 0.32,
        "orderPriceMinTickSize": 0.001, "orderMinSize": 5,
        "feesEnabled": True,
        "feeSchedule": {"rate": fee_rate, "takerOnly": True, "rebateRate": 0.25},
        "negRisk": True, "acceptingOrders": True, "closed": False,
        "outcomes": '["Yes", "No"]', "outcomePrices": '["0.5", "0.5"]',
        "resolutionSource": "https://example.test/rules",
    }


def _raw_event(event_id: str = "555", end_date: str = "2026-12-24T12:00:00Z") -> dict:
    return {
        "id": event_id,
        "slug": f"highest-temperature-in-nyc-on-december-24-2026-{event_id}",
        "title": "Will the highest temperature ...",
        "startDate": "2026-12-23T07:00:00Z",
        "endDate": end_date,
        "closed": False, "closedTime": None,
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
    return {"timestamp": "1700000000000", "hash": "h", "bids": bids, "asks": asks,
            "best_bid": bids[0]["price"], "best_ask": asks[0]["price"]}


def _seed_registry(
    base: Path,
    *,
    sides: tuple[str, ...] = ("YES", "NO"),
    snapshot_outcomes: tuple[str, ...] = ("m1", "m2", "m3"),
    yes_asks: dict[str, str] | None = None,
    no_asks: dict[str, str] | None = None,
    fetched_at: str = DECISION_AT,
    verified: bool = True,
) -> tuple[Registry, dict]:
    base.mkdir(parents=True, exist_ok=True)
    reg = Registry(base / "predix.db", migrations_dir=MIGRATIONS)
    station = load_station(STATION)
    profile = load_profile(PROFILE).profile
    reg.upsert_station(station)
    reg.upsert_profile(profile)

    for year in range(2016, 2026):
        for day in range(1, 32):
            tmax = 50 + (day % 13)
            reg.upsert_daily_actual(
                station_id="KLGA", date=f"{year}-12-{day:02d}", tmax_f=float(tmax),
                n_values=24, max_time_local=f"{year}-12-{day:02d} 14:00", source="iem_asos",
            )

    reg.conn.execute("UPDATE daily_actuals SET first_seen_at='2026-01-01T00:00:00Z'")
    status = "RULES_VERIFIED" if verified else "RULES_PARSED"
    reg.conn.execute("UPDATE resolution_profiles SET status=?", (status,))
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


def _check(report: dict, check_id: str) -> dict | None:
    return next((c for c in report["checks"] if c["id"] == check_id), None)


def _status(report: dict, check_id: str) -> str:
    c = _check(report, check_id)
    return c["status"] if c else "missing"


def _audit_readonly(reg: Registry, tmp_path: Path) -> dict:
    """Аудит по базе, открытой только для чтения (та же семантика, что в CLI)."""
    db_path = tmp_path / "predix.db"
    conn = open_readonly(db_path)
    try:
        risk = load_risk_config(RISK)
        return audit_journal(conn, risk=risk, risk_config_path=RISK)
    finally:
        conn.close()


# --- реальные данные (только чтение) --------------------------------------

def test_real_chain_audit_runs_read_only():
    if not REAL_DB.exists():
        import pytest
        pytest.skip("data/predix.db отсутствует")
    conn = open_readonly(REAL_DB)
    try:
        report = audit_journal(conn, risk_config_path=RISK)
    finally:
        conn.close()
    assert report["counts"]["fail"] == 0
    assert report["verdict"] in ("REVIEW", "PASS", "FAIL")
    assert _status(report, "chain.decision") == "pass"
    assert _status(report, "ledger.chain") == "pass"
    assert _status(report, "recompute.cost") == "pass"
    assert _status(report, "recompute.fee") == "pass"
    # неизвестные значения честно помечены, а не замаскированы
    assert report["unknowns"]
    # выборка заявки найдена
    assert report["selection"] is not None
    assert report["selection"]["order_id"]


# --- демо (синтетика) ------------------------------------------------------

def test_demo_chain_partial_fill():
    from predix.research.paper_audit.demo import build_demo_db, close_demo_db

    db_path, registry = build_demo_db()
    try:
        conn = registry.conn
        report = audit_journal(conn, risk=load_risk_config(RISK), risk_config_path=RISK, is_demo=True, source_db="demo")
        assert report["verdict"] in ("REVIEW", "PASS")
        assert _status(report, "order.fill_status") == "pass"
        assert report["selection"]["status"] == "PARTIAL"
        assert report["selection"]["filled"] == 7
        assert report["selection"]["requested"] == 10
        assert _status(report, "ledger.chain") == "pass"
        assert _status(report, "ledger.duplicates") == "pass"
        assert _status(report, "rules.verification") == "warn"
        assert any("PENDING" in u for u in report["unknowns"])
        text = render_markdown(report)
        assert "демо-данные" in text
        assert "PARTIAL" in text
        summary = render_summary(report)
        assert "PARTIAL" in summary
    finally:
        close_demo_db(registry, db_path)


# --- повтор после сбоя (временная база) ------------------------------------

def test_retry_after_crash_single_buy(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path / "a")
    try:
        kw = dict(event_id=EVENT_KEY, decision_at=DECISION_AT, size=10, bankroll=500,
                  reports_dir=tmp_path / "reports", data_dir=tmp_path / "data", risk_config=RISK)
        p1 = run_decide(reg, **kw)
        assert p1["status"] == "PAPER_ORDER"
        balance = reg.ledger_balance()
        assert reg.conn.execute(
            "SELECT COUNT(*) c FROM ledger WHERE entry_type='BUY'"
        ).fetchone()["c"] == 1

        # повтор того же задания — возвращается прежнее решение
        p2 = run_decide(reg, **kw)
        assert p2.get("reused") is True
        assert reg.conn.execute(
            "SELECT COUNT(*) c FROM ledger WHERE entry_type='BUY'"
        ).fetchone()["c"] == 1

        # сбой между списанием BUY и фиксацией решения: повтор не списывает дважды
        reg.conn.execute("DELETE FROM decisions WHERE decision_id=?", (p1["decision_id"],))
        reg.conn.commit()
        p3 = run_decide(reg, **kw)
        assert p3["order"]["order_id"] == p1["order"]["order_id"]
        assert reg.conn.execute(
            "SELECT COUNT(*) c FROM ledger WHERE entry_type='BUY'"
        ).fetchone()["c"] == 1
        assert reg.ledger_balance() == balance

        report = _audit_readonly(reg, tmp_path / "a")
        assert _status(report, "ledger.duplicates") == "pass"
        assert _status(report, "ledger.chain") == "pass"
        assert _status(report, "ledger.sum_equals_balance") == "pass"
    finally:
        reg.close()


# --- двойная проводка (временная база) -------------------------------------

def test_duplicate_buy_entry_flagged(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path / "b")
    try:
        p1 = _decide(reg, tmp_path / "b")
        assert p1["status"] == "PAPER_ORDER"
        order_id = p1["order"]["order_id"]

        # искусственная двойная проводка (как при сбое между фиксацией и фиксацией)
        reg.add_ledger_entry("BUY", Decimal("-1.00"), order_id=order_id,
                             event_id=EVENT_KEY, note="duplicate")
        report = _audit_readonly(reg, tmp_path / "b")
        assert _status(report, "ledger.duplicates") == "fail"
        assert report["verdict"] in ("FAIL", "REVIEW")
    finally:
        reg.close()


# --- частичное исполнение (временная база) ----------------------------------

def test_partial_fill_audit(tmp_path: Path):
    # узкий стакан: 5 шт по 0.30, запрошено 10 → PARTIAL
    reg, _ = _seed_registry(tmp_path / "c", yes_asks={"m1": "0.45", "m2": "0.30", "m3": "0.30"})
    try:
        # узкий стакан через меньшую глубину: перезапишем снимок m3 с малым объёмом
        reg.conn.execute(
            "UPDATE market_snapshots SET asks_json=? WHERE event_id=? AND outcome_id='m3' AND side='YES'",
            (json.dumps([{"price": "0.30", "size": "4"}]), EVENT_KEY),
        )
        reg.conn.commit()
        p1 = _decide(reg, tmp_path / "c", side="YES", decision_at="2026-12-23T18:00:00Z")
        assert p1["status"] == "PAPER_ORDER"
        # заявка создаётся только для лучшего варианта; проверяем статус через аудит
        report = _audit_readonly(reg, tmp_path / "c")
        assert report["selection"] is not None
        assert _status(report, "order.fill_status") == "pass"
        assert _status(report, "fills.sum") == "pass"
    finally:
        reg.close()


# --- непроверенные правила (временная база) ----------------------------------

def test_unverified_rules_research_mode_recorded_and_flagged(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path / "d", verified=False)
    try:
        p1 = _decide(reg, tmp_path / "d", require_verified_rules=False)
        assert p1["status"] == "PAPER_ORDER"
        report = _audit_readonly(reg, tmp_path / "d")
        assert _status(report, "rules.verification") == "warn"
        assert any("RULES_PARSED" in c["actual"] or "RULES_VERIFIED" in c["expected"]
                   for c in report["checks"] if c["id"] == "rules.verification")
    finally:
        reg.close()


def test_unverified_rules_block_normal_mode(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path / "e", verified=False)
    try:
        p1 = _decide(reg, tmp_path / "e", require_verified_rules=True)
        assert p1["status"] == "NO_TRADE"
        assert "RULES_NOT_VERIFIED" in p1["reasons"]
        report = _audit_readonly(reg, tmp_path / "e")
        # нет заявки — цепочка не проходит, но причина видна
        assert report["selection"] is None
        assert _status(report, "chain.order") == "fail"
    finally:
        reg.close()


# --- спорный итог (временная база) ------------------------------------------

def test_disputed_outcome_no_payout(tmp_path: Path):
    reg, meta = _seed_registry(tmp_path / "f")
    try:
        p1 = _decide(reg, tmp_path / "f")
        assert p1["status"] == "PAPER_ORDER"
        order_id = p1["order"]["order_id"]

        # спорный итог события
        reg.conn.execute(
            "INSERT INTO settlements(event_id, version, status, official_winner_outcome_id, received_at) "
            "VALUES (?, 1, 'DISPUTED', NULL, '2026-12-23T18:00:00Z')",
            (meta["event_key"],),
        )
        reg.conn.commit()
        res = run_reconcile(reg, out_dir=tmp_path / "reports", data_dir=tmp_path / "data")
        assert res["counters"]["disputed"] == 1

        # ledger не должен содержать SETTLEMENT для спорной заявки
        n_settle = reg.conn.execute(
            "SELECT COUNT(*) c FROM ledger WHERE entry_type='SETTLEMENT'"
        ).fetchone()["c"]
        assert n_settle == 0

        report = _audit_readonly(reg, tmp_path / "f")
        assert _status(report, "settlement.state") == "warn"
        assert _status(report, "settlement.payout") == "pass"  # без SETTLEMENT
        assert any("DISPUTED" in u for u in report["unknowns"])
        st = report["settlement"]
        assert st["status"] == "DISPUTED"
        assert st["payout"] is None
    finally:
        reg.close()


# --- рассчитанный итог (временная база) -------------------------------------

def test_resolved_outcome_records_payout(tmp_path: Path):
    reg, meta = _seed_registry(tmp_path / "g")
    try:
        p1 = _decide(reg, tmp_path / "g")
        assert p1["status"] == "PAPER_ORDER"
        order = p1["order"]
        order_id = order["order_id"]
        outcome_id = order["outcome_id"]
        side = order["side"]
        filled = int(order["filled"])
        assert filled > 0

        # побеждающий диапазон выбирается так, чтобы заявка выиграла
        if side == "YES":
            winner = outcome_id
        else:
            row = reg.conn.execute(
                "SELECT outcome_id FROM outcomes WHERE event_id=? AND outcome_id<>? "
                "ORDER BY outcome_id LIMIT 1",
                (meta["event_key"], outcome_id),
            ).fetchone()
            winner = row["outcome_id"]

        reg.conn.execute(
            "INSERT INTO settlements(event_id, version, status, official_winner_outcome_id, received_at) "
            "VALUES (?, 1, 'RESOLVED', ?, '2026-12-23T18:00:00Z')",
            (meta["event_key"], winner),
        )
        reg.conn.commit()

        res = run_reconcile(reg, out_dir=tmp_path / "reports", data_dir=tmp_path / "data")
        assert res["counters"]["settled"] == 1
        assert res["counters"]["won"] == 1
        assert Decimal(res["counters"]["payout_total"]) == Decimal(filled)

        # строка order_settlements
        os_row = reg.conn.execute(
            "SELECT * FROM order_settlements WHERE order_id=?", (order_id,)
        ).fetchone()
        assert os_row is not None
        assert os_row["status"] == "RESOLVED"
        assert Decimal(os_row["payout"]) == Decimal(filled)

        # ledger: SETTLEMENT = выплата
        settle_entry = reg.conn.execute(
            "SELECT amount FROM ledger WHERE entry_type='SETTLEMENT' AND order_id=?",
            (order_id,),
        ).fetchone()
        assert settle_entry is not None
        assert Decimal(settle_entry["amount"]) == Decimal(filled)

        # аудит read-only
        report = _audit_readonly(reg, tmp_path / "g")
        assert _status(report, "settlement.state") == "pass"
        assert _status(report, "settlement.payout") == "pass"
        assert _check(report, "settlement.order_row") is None
        assert report["settlement"]["status"] == "RESOLVED"
        assert report["settlement"]["payout"] == Decimal(filled)
        assert report["settlement"]["has_row"] is True
        assert report["settlement"]["winner"] == winner
        assert _status(report, "ledger.duplicates") == "pass"
        assert _status(report, "ledger.chain") == "pass"
    finally:
        reg.close()


# --- сверка денег в Decimal (без БД) ---------------------------------------

def test_decimal_arithmetic_independent():
    from predix.execution.costs import taker_fee

    fills = [(Decimal("0.072"), Decimal("5")), (Decimal("0.073"), Decimal("10.79")),
             (Decimal("0.075"), Decimal("40")), (Decimal("0.085"), Decimal("20.01")),
             (Decimal("0.086"), Decimal("9.97")), (Decimal("0.087"), Decimal("14.23"))]
    filled = sum((s for _, s in fills), Decimal(0))
    cost = sum((p * s for p, s in fills), Decimal(0))
    fee = sum((taker_fee(s, p, Decimal("0.01")) for p, s in fills), Decimal(0))
    total = cost + fee
    assert filled == Decimal("100.00")
    assert cost == Decimal("7.94395")
    assert fee == Decimal("0.073096")
    assert total == Decimal("8.017046")
    assert cost / filled == Decimal("0.0794395")
    ev = Decimal("100") * Decimal("0.39669421487603307") - total
    assert abs(ev - Decimal("31.65237548760330700")) <= Decimal("0.000001")


def test_cli_defaults_and_risk_config():
    cli = cli_default_parameters()
    assert cli["min_ev"] == 5.0
    assert cli["size"] == 100
    assert cli["bankroll"] == 500.0
    risk = load_risk_config(RISK)
    assert risk["min_ev_usd_per_order"] == 5.0
    assert risk["max_loss_per_event_pct_of_bankroll"] == 2
    # CLI-дефолт теперь не ниже порога из конфига
    assert cli["min_ev"] >= risk["min_ev_usd_per_order"]


def test_cli_decide_defaults_match_go_no_go():
    """CLI decide: --min-ev=5.0 и явный --risk-config от корня репозитория."""
    from predix.cli import main

    cmd = main.commands["decide"]
    params = {p.name: p for p in cmd.params}
    assert params["min_ev"].default == 5.0
    risk_default = params["risk_config"].default
    assert risk_default is not None
    assert risk_default.is_absolute()
    assert risk_default.exists()
    assert risk_default.name == "go_no_go.yaml"


def test_decide_drawdown_limit_blocks_order(tmp_path: Path):
    """15% от банка 500 = $75; текущая просадка (пик − остаток) + худший убыток
    новой заявки не должны превышать лимит."""
    reg, _ = _seed_registry(tmp_path / "dd_block")
    try:
        reg.add_ledger_entry("DEPOSIT", Decimal("500"), note="initial")
        reg.add_ledger_entry("BUY", Decimal("-80"), note="prior loss")
        payload = _decide(reg, tmp_path / "dd_block")
        assert payload["status"] == "NO_TRADE"
        assert "MAX_DRAWDOWN_EXCEEDED" in payload["reasons"]
        assert payload["order"] is None
    finally:
        reg.close()


def test_decide_drawdown_within_limit_allows_order(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path / "dd_allow")
    try:
        reg.add_ledger_entry("DEPOSIT", Decimal("500"), note="initial")
        reg.add_ledger_entry("BUY", Decimal("-10"), note="small loss")
        payload = _decide(reg, tmp_path / "dd_allow")
        assert payload["status"] == "PAPER_ORDER"
        assert "MAX_DRAWDOWN_EXCEEDED" not in payload["reasons"]
    finally:
        reg.close()


def test_decide_risk_config_resolves_from_repo_root(tmp_path: Path, monkeypatch):
    """Без явного --risk-config лимиты go_no_go работают и при другом cwd."""
    reg, _ = _seed_registry(tmp_path / "cwd")
    try:
        monkeypatch.chdir(tmp_path)
        kw = dict(event_id=EVENT_KEY, decision_at=DECISION_AT, size=40, bankroll=500,
                  reports_dir=tmp_path / "reports", data_dir=tmp_path / "data")
        # size=40 → полная стоимость всех кандидатов > 2% от банка ($10)
        payload = run_decide(reg, **kw)
        assert payload["status"] == "NO_TRADE"
        assert "RISK_LIMIT_EXCEEDED" in payload["reasons"]
        assert payload["order"] is None
    finally:
        reg.close()


def test_audit_max_drawdown_check(tmp_path: Path):
    reg, _ = _seed_registry(tmp_path / "audit_dd")
    try:
        p1 = _decide(reg, tmp_path / "audit_dd")
        assert p1["status"] == "PAPER_ORDER"
        report = _audit_readonly(reg, tmp_path / "audit_dd")
        assert _status(report, "risk.max_drawdown") == "pass"

        # большой убыток → лимит просадки нарушен
        reg.add_ledger_entry("BUY", Decimal("-80"), note="synthetic loss")
        report2 = _audit_readonly(reg, tmp_path / "audit_dd")
        assert _status(report2, "risk.max_drawdown") == "fail"
    finally:
        reg.close()
