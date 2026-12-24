"""Ядро аудита бумажного журнала (08 «Paper»).

Читает decisions → paper_orders → paper_fills → ledger → order_settlements
и конфигурацию риска, пересчитывает деньги через Decimal и честно помечает
всё, чего не хватает. Сама база не модифицируется: соединение открывается
URI'ем с mode=ro.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import yaml

from ...execution.costs import taker_fee

# ---------------------------------------------------------------------------
# Параметры CLI по умолчанию (источник: src/predix/cli.py, команда `decide`).
# Зафиксированы здесь, чтобы аудит не зависел от импорта CLI.
# ---------------------------------------------------------------------------

CLI_DEFAULTS = {
    "size": 100,
    "bankroll": 500.0,
    "min_edge": 0.05,
    # с 2026-12-24: --min-ev по умолчанию 5.0 (edge.min_ev_usd_per_order)
    "min_ev": 5.0,
    "limit_price": None,
    "allow_partial": True,
    "side": "auto",
    "require_verified_rules": True,
    # --risk-config по умолчанию: configs/go_no_go.yaml от корня репозитория (не от cwd)
    "risk_config_path": "configs/go_no_go.yaml",
}

MONEY_TOL = Decimal("0.005")
EDGE_TOL = Decimal("0.0000001")
SNAPSHOT_AGE_LIMIT_H = 2.0
DEFAULT_RISK_CONFIG = "configs/go_no_go.yaml"


def open_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Открыть SQLite только для чтения (mode=ro)."""
    p = Path(db_path)
    if not p.exists():
        raise FileNotFoundError(f"database not found: {p}")
    uri = "file:" + str(p.resolve()).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_risk_config(path: str | Path | None = None) -> dict:
    """Прочитать configs/go_no_go.yaml; при сбое — пустые значения."""
    if path is None:
        return {}
    p = Path(path)
    if not p.exists():
        return {"path": str(p)}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return {"path": str(p)}
    risk = data.get("risk") or {}
    edge = data.get("edge") or {}
    return {
        "path": str(p),
        "max_loss_per_event_pct_of_bankroll": risk.get("max_loss_per_event_pct_of_bankroll"),
        "max_drawdown_pct_of_bankroll": risk.get("max_drawdown_pct_of_bankroll"),
        "min_ev_usd_per_order": edge.get("min_ev_usd_per_order"),
        "min_brier_improvement_vs_market": edge.get("min_brier_improvement_vs_market"),
        "cost_haircut_per_share": edge.get("cost_haircut_per_share"),
        "version": data.get("version"),
        "fixed_at": data.get("fixed_at"),
    }


def cli_default_parameters() -> dict:
    """Параметры CLI по умолчанию (источник: src/predix/cli.py)."""
    return dict(CLI_DEFAULTS)


def _dec(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def _fmt_num(value):
    if value is None:
        return "—"
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def _event_short(ev: dict | None) -> dict | None:
    if not ev:
        return None
    return {
        "event_id": ev.get("event_id"),
        "slug": ev.get("slug"),
        "station_id": ev.get("station_id"),
        "end_at": ev.get("end_at"),
        "closed": ev.get("closed"),
        "outcomes_count": ev.get("outcomes_count"),
    }


def build_chain(conn: sqlite3.Connection) -> dict:
    """Собрать цепочку решение → заявка → проводки → расчёт."""
    decisions = [dict(r) for r in conn.execute(
        "SELECT * FROM decisions ORDER BY created_at DESC, decision_id DESC"
    )]
    orders = [dict(r) for r in conn.execute(
        "SELECT * FROM paper_orders ORDER BY created_at, order_id"
    )]
    ledger = [dict(r) for r in conn.execute("SELECT * FROM ledger ORDER BY id")]
    fills: dict[str, list[dict]] = {}
    settlements: dict[str, dict | None] = {}
    order_settlements: dict[str, dict | None] = {}

    for o in orders:
        oid = o["order_id"]
        fills[oid] = [dict(r) for r in conn.execute(
            "SELECT * FROM paper_fills WHERE order_id=? ORDER BY level", (oid,)
        )]
        st = conn.execute(
            "SELECT status, official_winner_outcome_id FROM settlements WHERE event_id=? AND version=1",
            (o["event_id"],),
        ).fetchone()
        settlements[oid] = dict(st) if st else None
        os_row = conn.execute(
            "SELECT * FROM order_settlements WHERE order_id=?", (oid,)
        ).fetchone()
        order_settlements[oid] = dict(os_row) if os_row else None

    event_id = decisions[0]["event_id"] if decisions else (orders[0]["event_id"] if orders else None)
    event = None
    profile_id = None
    profile_version = None
    profile_status = None
    if event_id:
        ev = conn.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        event = dict(ev) if ev else None
        if event:
            profile_id = event.get("profile_id")
            profile_version = event.get("profile_version")
            p = conn.execute(
                "SELECT status FROM resolution_profiles WHERE profile_id=? AND version=?",
                (profile_id, profile_version),
            ).fetchone()
            profile_status = p["status"] if p else None

    return {
        "decisions": decisions,
        "orders": orders,
        "ledger": ledger,
        "fills": fills,
        "settlements": settlements,
        "order_settlements": order_settlements,
        "event_id": event_id,
        "event": event,
        "profile_id": profile_id,
        "profile_version": profile_version,
        "profile_status": profile_status,
        "counts": {
            "decisions": len(decisions),
            "orders": len(orders),
            "fills": sum(len(f) for f in fills.values()),
            "ledger": len(ledger),
        },
    }


def _latest_snapshot(conn, event_id, side, decision_at):
    """Снимок самой последней книги для стороны на момент решения."""
    row = conn.execute(
        "SELECT MAX(fetched_at) AS ts FROM market_snapshots WHERE event_id=? AND side=? "
        "AND (? IS NULL OR fetched_at<=?)",
        (event_id, side, decision_at, decision_at),
    ).fetchone()
    if not row or not row["ts"]:
        return None
    rows = conn.execute(
        "SELECT outcome_id, token_id, fetched_at, best_bid, best_ask, asks_json "
        "FROM market_snapshots WHERE event_id=? AND side=? AND fetched_at=?",
        (event_id, side, row["ts"]),
    ).fetchall()
    snaps = []
    for r in rows:
        asks = []
        try:
            for lv in (json.loads(r["asks_json"] or "[]") or []):
                price = _dec(lv.get("price"))
                size = _dec(lv.get("size"))
                if price is not None:
                    asks.append({"price": price, "size": size})
        except Exception:  # noqa: BLE001
            asks = []
        asks.sort(key=lambda a: a["price"])
        total = sum((a["size"] or Decimal(0)) for a in asks)
        snaps.append({
            "outcome_id": r["outcome_id"],
            "token_id": r["token_id"],
            "best_bid": r["best_bid"],
            "best_ask": r["best_ask"],
            "ask_price": asks[0]["price"] if asks else _dec(r["best_ask"]),
            "n_ask_levels": len(asks),
            "ask_size": total,
        })
    return {"fetched_at": row["ts"], "snaps": snaps}


def _age_hours(fetched_at, decision_at):
    from ...audit.timeutil import parse_utc
    f = parse_utc(fetched_at)
    d = parse_utc(decision_at)
    if f is None or d is None:
        return None
    return (d - f).total_seconds() / 3600.0


def _payout_of(settle, side, filled, winner, outcome_id):
    if not settle or settle.get("status") != "RESOLVED" or not winner:
        return None
    if side == "YES":
        won = winner == outcome_id
    else:
        won = winner != outcome_id
    return Decimal(filled) if won else Decimal(0)


def _risk_config_assessment(risk, bankroll):
    pct = _dec(risk.get("max_loss_per_event_pct_of_bankroll"))
    limit = None
    if pct is not None and bankroll is not None:
        limit = (bankroll * pct / Decimal(100)).quantize(Decimal("0.01"))
    dd_pct = _dec(risk.get("max_drawdown_pct_of_bankroll"))
    dd_limit = None
    if dd_pct is not None and bankroll is not None:
        dd_limit = (bankroll * dd_pct / Decimal(100)).quantize(Decimal("0.01"))
    return {
        "max_loss_per_event_pct_of_bankroll": risk.get("max_loss_per_event_pct_of_bankroll"),
        "max_loss_limit_usd": str(limit) if limit is not None else None,
        "max_drawdown_pct_of_bankroll": risk.get("max_drawdown_pct_of_bankroll"),
        "max_drawdown_limit_usd": str(dd_limit) if dd_limit is not None else None,
        "min_ev_usd_per_order": risk.get("min_ev_usd_per_order"),
        "min_brier_improvement_vs_market": risk.get("min_brier_improvement_vs_market"),
        "cost_haircut_per_share": risk.get("cost_haircut_per_share"),
        "version": risk.get("version"),
        "fixed_at": risk.get("fixed_at"),
        "path": risk.get("path"),
        "file_exists": bool(risk.get("path") and Path(risk["path"]).exists()),
    }


def _event_short_safe(ev: dict | None) -> dict | None:
    if not ev:
        return None
    return {
        "event_id": ev.get("event_id"),
        "slug": ev.get("slug"),
        "station_id": ev.get("station_id"),
        "end_at": ev.get("end_at"),
        "closed": ev.get("closed"),
        "outcomes_count": ev.get("outcomes_count"),
    }


def audit_journal(
    conn: sqlite3.Connection,
    *,
    risk_config_path: str | Path | None = None,
    cli_params: dict | None = None,
    risk: dict | None = None,
    is_demo: bool = False,
    source_db: str | None = None,
) -> dict:
    """Полный аудит журнала. Не модифицирует базу."""
    chain = build_chain(conn)
    cli = cli_params or cli_default_parameters()
    risk = risk if risk is not None else load_risk_config(risk_config_path)
    checks: list[dict] = []
    unknowns: list[str] = []
    ledger = chain["ledger"]

    def add(check_id, name, status, expected, actual, detail=""):
        checks.append({
            "id": check_id,
            "name": name,
            "status": status,
            "expected": _fmt_num(expected),
            "actual": _fmt_num(actual),
            "detail": detail,
        })

    decisions = chain["decisions"]
    orders = chain["orders"]
    order_by_id = {o["order_id"]: o for o in orders}

    if not decisions:
        add("chain.decision", "Решение существует", "fail",
            ">= 1 решения", "0", "Нет строк в decisions")
        return _final(chain, checks, unknowns, risk, cli,
                      is_demo=is_demo, source_db=source_db, selection=None, settlement=None)

    decision = decisions[0]
    event_id = decision["event_id"]
    payload = json.loads(decision.get("payload_json") or "{}")
    payload_order = payload.get("order") or {}
    order = order_by_id.get(payload_order.get("order_id"))

    add("chain.decision", "Решение существует", "pass", decision["decision_id"], decision["decision_id"])

    if order is None:
        add("chain.order", "Заявка существует", "fail",
            f"order_id {payload_order.get('order_id')}", "отсутствует",
            "нет строки paper_orders для order_id из решения")
        return _final(chain, checks, unknowns, risk, cli,
                      is_demo=is_demo, source_db=source_db, selection=None, settlement=None)

    add("chain.order", "Заявка существует и связана с решением", "pass",
        order["order_id"], order["order_id"])

    oid = order["order_id"]
    event = chain.get("event")
    outcome_id = order.get("outcome_id")
    side = (order.get("side") or "YES").upper()
    filled = int(order.get("filled") or 0)
    requested = int(order.get("requested_size") or 0)
    cost = _dec(order.get("cost"))
    fee = _dec(order.get("fee"))
    total_cost = _dec(order.get("total_cost"))
    vwap = _dec(order.get("vwap"))
    db_fills = chain["fills"].get(oid, [])
    event_closed = bool(event and event.get("closed"))

    if not db_fills:
        add("fills.present", "Заполненные уровни", "fail",
            ">= 1 уровня", "0", "paper_fills пуст")
        return _final(chain, checks, unknowns, risk, cli,
                      is_demo=is_demo, source_db=source_db, selection=None, settlement=None)

    add("fills.present", "Заполненные уровни", "pass",
        f"{len(db_fills)} уровней", f"{len(db_fills)} уровней")

    sum_sizes = sum((_dec(f["size"]) or Decimal(0)) for f in db_fills)
    add("fills.sum", "Сумма уровней = filled",
        "pass" if abs(sum_sizes - Decimal(filled)) <= MONEY_TOL else "fail",
        Decimal(filled), sum_sizes)

    fill_prices = [_dec(f["price"]) or Decimal(0) for f in db_fills]
    price_order_ok = all(b >= a for a, b in zip(fill_prices, fill_prices[1:]))
    add("fills.price_order", "Цены уровней неубывающи (от лучшей ask)",
        "pass" if price_order_ok else "warn", "неубывание",
        ", ".join(str(p) for p in fill_prices))

    cost_levels = sum((_dec(f["price"]) or Decimal(0)) * (_dec(f["size"]) or Decimal(0)) for f in db_fills)
    add("recompute.cost", "Стоимость = Σ price×size",
        "pass" if cost is not None and abs(cost_levels - cost) <= MONEY_TOL else "fail",
        cost, cost_levels)

    outcome_row = conn.execute(
        "SELECT fee_rate FROM outcomes WHERE event_id=? AND outcome_id=?",
        (event_id, outcome_id),
    ).fetchone()
    fee_rate = _dec(outcome_row["fee_rate"] if outcome_row else None)
    if fee_rate is None:
        fee_rate = _dec(payload.get("fee_rate"))
    if fee_rate is None:
        add("recompute.fee", "Комиссия = Σ taker_fee(size, price)", "unknown",
            "ставка известна", "неизвестна", "fee_rate не найден")
        unknowns.append("fee_rate: не восстанавливается из базы")
        fee_levels = None
    else:
        fee_levels = sum(
            (taker_fee(_dec(f["size"]) or Decimal(0), _dec(f["price"]) or Decimal(0), fee_rate)
             for f in db_fills),
            Decimal(0),
        )
        add("recompute.fee", "Комиссия = Σ taker_fee(size, price, rate)",
            "pass" if fee is not None and abs(fee_levels - fee) <= MONEY_TOL else "fail",
            fee, fee_levels, f"ставка {fee_rate}")

    total_recompute = (cost_levels + fee_levels) if fee_levels is not None else None
    if total_recompute is not None:
        add("recompute.total", "Полная стоимость = стоимость + комиссия",
            "pass" if total_cost is not None and abs(total_recompute - total_cost) <= MONEY_TOL else "fail",
            total_cost, total_recompute)
    else:
        add("recompute.total", "Полная стоимость = стоимость + комиссия", "unknown",
            total_cost, "—", "комиссия не пересчитана")

    vwap_recompute = (cost_levels / Decimal(filled)) if filled > 0 else None
    add("recompute.vwap", "VWAP = стоимость / filled",
        "pass" if vwap_recompute is not None and vwap is not None
        and abs(vwap_recompute - vwap) <= Decimal("0.000001") else "fail",
        vwap, vwap_recompute)

    payload_cost = _dec(payload_order.get("cost"))
    payload_total = _dec(payload_order.get("total_cost"))
    payload_vwap = _dec(payload_order.get("vwap"))
    payload_filled = _dec(payload_order.get("filled"))
    consistent = (
        payload_cost is not None and cost is not None and abs(payload_cost - cost) <= MONEY_TOL
        and payload_total is not None and total_cost is not None
        and abs(payload_total - total_cost) <= MONEY_TOL
        and payload_vwap is not None and vwap is not None
        and abs(payload_vwap - vwap) <= Decimal("0.000001")
        and payload_filled is not None and abs(payload_filled - Decimal(filled)) <= MONEY_TOL
    )
    add("order.payload_consistency", "Заявка в payload совпадает с БД",
        "pass" if consistent else "fail", str(cost), str(payload_cost))

    probs = payload.get("probabilities") or {}
    prob_source = payload.get("prob_source")
    prob_values = probs.get(prob_source) if prob_source else None
    chosen_idx = None
    if prob_values and probs.get("outcomes") and outcome_id:
        try:
            chosen_idx = probs["outcomes"].index(outcome_id)
        except ValueError:
            chosen_idx = None
    prob = _dec(prob_values[chosen_idx]) if (prob_values and chosen_idx is not None) else None

    decision_ev = _dec(decision.get("ev"))
    decision_edge = _dec(decision.get("edge"))
    decision_worst = _dec(decision.get("worst_loss"))

    if prob is not None and total_cost is not None:
        ev_recompute = Decimal(filled) * prob - total_cost
        add("recompute.ev", "EV = filled × prob − полная стоимость",
            "pass" if decision_ev is not None and abs(ev_recompute - decision_ev) <= Decimal("0.005") else "fail",
            decision_ev, ev_recompute, f"prob={prob}")
        add("recompute.worst_loss", "Худший убыток = полная стоимость",
            "pass" if decision_worst is not None and abs(decision_worst - total_cost) <= MONEY_TOL else "warn",
            decision_worst, total_cost)
        snap = _latest_snapshot(conn, event_id, "YES" if side == "YES" else "NO", decision["decision_at"])
        snap_pick = None
        if snap:
            for s in snap["snaps"]:
                if s["outcome_id"] == outcome_id:
                    snap_pick = s
                    break
        if snap_pick and snap_pick.get("ask_price") is not None:
            edge_recompute = prob - snap_pick["ask_price"]
            add("recompute.edge", "Edge = prob − лучшая ask",
                "pass" if decision_edge is not None and abs(edge_recompute - decision_edge) <= EDGE_TOL else "fail",
                decision_edge, edge_recompute, f"best_ask={snap_pick['ask_price']}")
        else:
            add("recompute.edge", "Edge = prob − лучшая ask", "unknown",
                decision_edge, "—", "снимок книги на момент решения недоступен")
            unknowns.append("edge: снимок книги на момент решения недоступен")
    else:
        add("recompute.ev", "EV = filled × prob − полная стоимость", "unknown",
            decision_ev, "—", "вероятность выбранного диапазона неизвестна")
        unknowns.append("ev: вероятность выбранного диапазона не восстановлена")
        add("recompute.edge", "Edge = prob − лучшая ask", "unknown",
            decision_edge, "—", "вероятность или снимок недоступны")

    if prob_values:
        issues = []
        total_p = sum((_dec(p) or Decimal(0)) for p in prob_values)
        if abs(total_p - Decimal(1)) > Decimal("0.000001"):
            issues.append(f"сумма {total_p} ≠ 1")
        for i, p in enumerate(prob_values):
            d = _dec(p)
            if d is None or d < 0 or d > 1:
                issues.append(f"p[{i}] вне [0,1]")
        add("probabilities.valid", "Вероятности в [0,1], сумма ≈ 1",
            "pass" if not issues else "fail", "sum=1.0", total_p, "; ".join(issues))
    else:
        add("probabilities.valid", "Вероятности в [0,1], сумма ≈ 1", "unknown",
            "—", "—", "probabilities не найдены в payload")
        unknowns.append("probabilities: распределение не найдено в payload решения")

    deposit_rows = [l for l in ledger if l["entry_type"] == "DEPOSIT"]
    buy_rows = [l for l in ledger if l["entry_type"] == "BUY" and l["order_id"] == oid]
    if deposit_rows:
        first_dep = deposit_rows[0]
        add("ledger.deposit", "Виртуальный депозит",
            "pass" if abs((_dec(first_dep["amount"]) or Decimal(0))
                          - (_dec(first_dep["balance_after"]) or Decimal(0))) <= MONEY_TOL else "fail",
            first_dep["amount"], first_dep["balance_after"], f"DEPOSIT: {len(deposit_rows)}")
    else:
        add("ledger.deposit", "Виртуальный депозит", "fail",
            ">= 1 DEPOSIT", "0", "начальный виртуальный депозит не найден")

    chain_ok = True
    prev_balance = Decimal(0)
    for l in ledger:
        amt = _dec(l["amount"]) or Decimal(0)
        expected_balance = prev_balance + amt
        actual_balance = _dec(l["balance_after"])
        if actual_balance is None or abs(actual_balance - expected_balance) > MONEY_TOL:
            chain_ok = False
            break
        prev_balance = actual_balance
    final_balance = _dec(ledger[-1]["balance_after"]) if ledger else None
    add("ledger.chain", "Каждый баланс = предыдущий + сумма",
        "pass" if chain_ok else "fail", final_balance, final_balance)

    add("ledger.duplicates", "Один BUY на заявку (нет двойных списаний)",
        "pass" if len(buy_rows) == 1 else "fail", "1 BUY", len(buy_rows))

    sum_amounts = sum((_dec(l["amount"]) or Decimal(0)) for l in ledger)
    add("ledger.sum_equals_balance", "Сумма проводок = баланс",
        "pass" if final_balance is not None and abs(final_balance - sum_amounts) <= MONEY_TOL else "fail",
        sum_amounts, final_balance)

    add("order.fill_status", "Статус FILLED ⇔ filled == requested",
        "pass" if (order["status"] == "FILLED") == (filled == requested) else "fail",
        order["status"], f"filled={filled}, requested={requested}")

    payload_fills = payload_order.get("fills") or []
    payload_fill_sizes = [_dec(f.get("size")) for f in payload_fills]
    db_fill_sizes = [_dec(f["size"]) for f in db_fills]
    payload_fills_ok = (len(payload_fills) == len(db_fills)
                        and all(a is not None and b is not None and abs(a - b) <= MONEY_TOL
                                for a, b in zip(db_fill_sizes, payload_fill_sizes)))
    add("fills.payload_match", "Уровни в БД совпадают с payload",
        "pass" if payload_fills_ok else "fail",
        f"{len(db_fills)} уровней", f"{len(payload_fills)} уровней")

    bankroll = _dec(payload.get("bankroll"))
    risk_cfg = _risk_config_assessment(risk, bankroll)
    max_event_limit = _dec(risk_cfg.get("max_loss_limit_usd"))
    if max_event_limit is not None and total_cost is not None:
        add("risk.event_limit", "Полная стоимость ≤ лимита события",
            "pass" if total_cost <= max_event_limit else "fail",
            max_event_limit, total_cost,
            f"{risk_cfg.get('max_loss_per_event_pct_of_bankroll')}% от банка {bankroll}")
    else:
        add("risk.event_limit", "Полная стоимость ≤ лимита события", "unknown",
            "—", "—", "лимит не смог быть вычислен")
        unknowns.append("risk: лимит события не вычислен (лимиты конфига недоступны)")

    settle = chain["settlements"].get(oid)
    os_row = chain["order_settlements"].get(oid)

    if settle is None:
        add("settlement.state", "Состояние расчёта", "pass", "PENDING", "PENDING",
            f"событие не закрыто (end_at {event.get('end_at') if event else '—'}); строка settlements отсутствует")
        unknowns.append("settlement: событие не рассчитано — выплата неизвестна (PENDING)")
    else:
        st_status = settle.get("status") or "PENDING"
        winner = settle.get("official_winner_outcome_id")
        add("settlement.state", "Состояние расчёта",
            "pass" if st_status == "RESOLVED" else "warn", st_status, st_status,
            f"winner={winner or '—'}")
        if st_status == "RESOLVED":
            payout = _payout_of(settle, side, filled, winner, outcome_id)
            ledger_settle = next(
                (l for l in ledger if l["entry_type"] == "SETTLEMENT" and l["order_id"] == oid), None
            )
            settle_payout = _dec(ledger_settle["amount"]) if ledger_settle else None
            add("settlement.payout", "Выплата = SETTLEMENT в ledger",
                "pass" if payout is not None and settle_payout is not None
                and abs(settle_payout - payout) <= MONEY_TOL else "warn",
                payout, settle_payout)
            if os_row is None:
                add("settlement.order_row", "Запись order_settlements", "warn",
                    "строка order_settlements", "отсутствует",
                    "расчёт есть, но строка order_settlements отсутствует")
        elif st_status in ("VOID", "DISPUTED", "MISSING", "AMBIGUOUS"):
            has_settlement_entry = any(
                l["entry_type"] == "SETTLEMENT" and l["order_id"] == oid for l in ledger
            )
            add("settlement.payout", "VOID/DISPUTED — без автоматической выплаты",
                "pass" if not has_settlement_entry else "fail",
                "без SETTLEMENT", "есть" if has_settlement_entry else "нет",
                "требуется ручной разбор")
            unknowns.append(f"settlement: статус {st_status} — выплата не начислялась")
        else:
            add("settlement.payout", "Выплата по расчёту", "unknown",
                "—", "—", f"статус {st_status}")

    if settle is None or settle.get("status") == "PENDING":
        open_risk = total_cost or Decimal(0)
    else:
        open_risk = Decimal(0)
    add("risk.open_exposure", "Открытый риск (без расчёта)",
        "pass" if filled > 0 else "unknown",
        "worst_loss", open_risk,
        "событие не закрыто" if not event_closed else "")

    config_min_ev = _dec(risk.get("min_ev_usd_per_order"))
    cli_min_ev = _dec(cli.get("min_ev"))
    if config_min_ev is not None:
        add("config.min_ev", "min_ev CLI vs config go_no_go",
            "pass" if cli_min_ev is not None and cli_min_ev >= config_min_ev else "warn",
            config_min_ev, cli_min_ev,
            "CLI-дефолт ниже порога из конфига"
            if cli_min_ev is not None and cli_min_ev < config_min_ev else "")
    else:
        add("config.min_ev", "min_ev CLI vs config go_no_go", "unknown",
            "—", "—", "min_ev_usd_per_order отсутствует в конфиге")

    drawdown_config = _dec(risk.get("max_drawdown_pct_of_bankroll"))
    balances = [_dec(l.get("balance_after")) for l in ledger]
    balances = [b for b in balances if b is not None]
    if drawdown_config is not None and bankroll is not None:
        dd_limit = (bankroll * drawdown_config / Decimal(100)).quantize(Decimal("0.01"))
        peak_balance = max(balances) if balances else bankroll
        current_balance = balances[-1] if balances else bankroll
        drawdown = peak_balance - current_balance
        add("risk.max_drawdown", "max_drawdown (лимит просадки банка) применяется и соблюдается",
            "pass" if drawdown <= dd_limit else "fail",
            f"≤ ${dd_limit}", f"${drawdown}",
            f"{drawdown_config}% от банка {bankroll}; пик ${peak_balance} − остаток ${current_balance}; "
            "в paper.py при превышении — MAX_DRAWDOWN_EXCEEDED")
    else:
        add("risk.max_drawdown", "max_drawdown применяется", "unknown", "—", "—",
            "max_drawdown_pct_of_bankroll отсутствует в конфиге")
        unknowns.append("drawdown: лимит просадки не вычислен (нет max_drawdown_pct_of_bankroll)")

    risk_path = risk.get("path") or DEFAULT_RISK_CONFIG
    path_exists = Path(risk_path).exists()
    add("config.risk_path", "risk_config по умолчанию",
        "pass" if path_exists else "warn", DEFAULT_RISK_CONFIG, risk_path)

    brier = _dec(risk.get("min_brier_improvement_vs_market"))
    haircut = _dec(risk.get("cost_haircut_per_share"))
    if brier is not None or haircut is not None:
        add("config.eval_gates", "Критерии качества/издержки не действуют на одну заявку",
            "unknown", "не применяются", "—",
            f"min_brier_improvement={brier}, haircut=${haircut} — гейты только для итоговой оценки")
        unknowns.append("eval gates (brier/haircut): применяются только к итоговой оценке, не к одной заявке")

    profile_status = chain.get("profile_status")
    forecast = payload.get("forecast")
    verified_in_payload = forecast.get("verified_rules_required") if isinstance(forecast, dict) else None
    if profile_status == "RULES_VERIFIED":
        add("rules.verification", "Правила верифицированы", "pass",
            "RULES_VERIFIED", profile_status)
    elif verified_in_payload is True:
        add("rules.verification", "Правила верифицированы", "fail",
            "RULES_VERIFIED", profile_status or "—",
            "профиль не RULES_VERIFIED, но заявка записана в режиме обычного контроля")
    else:
        detail = "профиль не RULES_VERIFIED"
        if verified_in_payload is False:
            detail = "заявка зафиксирована в исследовательском режиме (проверка RULES_VERIFIED отключена)"
        add("rules.verification", "Правила верифицированы", "warn",
            "RULES_VERIFIED", profile_status or "—", detail)
        if verified_in_payload is not False:
            unknowns.append("rules: режим проверки правил не сохранён в payload решения (режим неизвестен)")

    snap = _latest_snapshot(conn, event_id, "YES" if side == "YES" else "NO", decision["decision_at"])
    snap_pick = None
    if snap:
        for s in snap["snaps"]:
            if s["outcome_id"] == outcome_id:
                snap_pick = s
                break
    if snap and snap_pick:
        age = _age_hours(snap["fetched_at"], decision["decision_at"])
        if age is not None:
            add("freshness.snapshot", "Свежесть снимка стакана",
                "pass" if age <= SNAPSHOT_AGE_LIMIT_H else "fail",
                f"<= {SNAPSHOT_AGE_LIMIT_H} ч", f"{age:.2f} ч", f"fetched_at {snap['fetched_at']}")
        else:
            add("freshness.snapshot", "Свежесть снимка стакана", "unknown",
                "—", "—", "не удалось распарсить время")
    else:
        add("freshness.snapshot", "Свежесть снимка стакана", "unknown",
            "—", "—", "снимок для стороны на момент решения не найден")
        unknowns.append("snapshot: нет снимков на момент решения")

    add("decisions.unique", "Уникальность решений",
        "pass" if len({d["decision_id"] for d in decisions}) == len(decisions) else "fail",
        "без дублей", len(decisions))
    add("order_ids.unique", "Уникальность order_id",
        "pass" if len({o["order_id"] for o in orders}) == len(orders) else "fail",
        "без дублей", len(orders))

    outcome_label = None
    for r in conn.execute(
        "SELECT label FROM outcomes WHERE event_id=? AND outcome_id=?", (event_id, outcome_id)
    ):
        outcome_label = r["label"]

    settlement = {
        "status": settle.get("status") if settle else "PENDING",
        "winner": settle.get("official_winner_outcome_id") if settle else None,
        "payout": None,
        "pnl": None,
        "has_row": os_row is not None,
    }
    if settle and settle.get("status") == "RESOLVED":
        payout = _payout_of(settle, side, filled, settle.get("official_winner_outcome_id"), outcome_id)
        settlement["payout"] = payout
        if payout is not None and total_cost is not None:
            settlement["pnl"] = payout - total_cost

    selection = {
        "order_id": oid,
        "decision_id": decision["decision_id"],
        "event_id": event_id,
        "outcome_id": outcome_id,
        "outcome_label": outcome_label,
        "side": side,
        "filled": filled,
        "requested": requested,
        "status": order.get("status"),
        "cost": cost,
        "fee": fee,
        "total_cost": total_cost,
        "vwap": vwap,
        "ev": decision_ev,
        "edge": decision_edge,
        "worst_loss": decision_worst,
        "balance_after": final_balance,
        "open_risk": open_risk,
    }

    return _final(chain, checks, unknowns, risk, cli,
                  is_demo=is_demo, source_db=source_db,
                  selection=selection, settlement=settlement)


def _final(chain, checks, unknowns, risk, cli, limit=False, is_demo=False, source_db=None,
           selection=None, settlement=None) -> dict:
    ok = sum(1 for c in checks if c["status"] == "pass")
    fail = sum(1 for c in checks if c["status"] == "fail")
    warn = sum(1 for c in checks if c["status"] == "warn")
    unknown = sum(1 for c in checks if c["status"] == "unknown")
    verdict = "FAIL" if fail else ("REVIEW" if (warn or unknown) else "PASS")

    bankroll = None
    if chain["decisions"]:
        payload = json.loads(chain["decisions"][0].get("payload_json") or "{}")
        bankroll = _dec(payload.get("bankroll"))

    return {
        "tool": "predix.research.paper_audit",
        "mode": "read-only",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "is_demo": is_demo,
        "source_db": source_db,
        "verdict": verdict,
        "counts": {"pass": ok, "fail": fail, "warn": warn, "unknown": unknown},
        "checks": checks,
        "unknowns": sorted(set(unknowns)),
        "chain": {
            "event_id": chain.get("event_id"),
            "event_closed": bool(chain.get("event") and chain["event"].get("closed")),
            "profile_id": chain.get("profile_id"),
            "profile_version": chain.get("profile_version"),
            "profile_status": chain.get("profile_status"),
            "counts": chain.get("counts"),
            "event": _event_short_safe(chain.get("event")),
        },
        "config": _risk_config_assessment(risk, bankroll),
        "cli_defaults": dict(cli),
        "summary": {
            "n_decisions": chain["counts"]["decisions"],
            "n_orders": chain["counts"]["orders"],
            "n_fills": chain["counts"]["fills"],
            "n_ledger": chain["counts"]["ledger"],
        },
        "selection": selection,
        "settlement": settlement,
    }


def render_markdown(report: dict) -> str:
    lines: list[str] = []
    add = lines.append
    title = "Аудит бумажного журнала" + (" (демо-данные)" if report.get("is_demo") else "")
    add(f"# {title}")
    add("")
    add(f"- Источник: `{report.get('source_db') or 'demo'}`")
    add(f"- Режим: {report.get('mode')}")
    add(f"- Время: {report.get('generated_at')}")
    add(f"- Вердикт: **{report.get('verdict')}**")
    ch = report.get("counts") or {}
    add(f"- Проверок: {ch.get('pass', 0)} пройдено, {ch.get('fail', 0)} сбоев, "
        f"{ch.get('warn', 0)} предупреждений, {ch.get('unknown', 0)} неизвестных")
    add("")

    chain = report.get("chain") or {}
    ev = chain.get("event") or {}
    add("## Цепочка")
    add("")
    add(f"- Событие: `{ev.get('event_id')}` — {ev.get('slug') or '—'}")
    add(f"- Станция: {ev.get('station_id')}; закрыто: {ev.get('closed')}; исходов: {ev.get('outcomes_count')}")
    add(f"- Профиль правил: `{chain.get('profile_id')}` v{chain.get('profile_version')} — **{chain.get('profile_status')}**")
    add(f"- Решений: {report['summary']['n_decisions']}; заявок: {report['summary']['n_orders']}; "
        f"уровней заполнения: {report['summary']['n_fills']}; проводок: {report['summary']['n_ledger']}")
    add("")

    sel = report.get("selection")
    if sel:
        add("## Выбранная заявка")
        add("")
        add(f"- order_id: `{sel.get('order_id')}`; decision_id: `{sel.get('decision_id')}`")
        add(f"- диапазон: `{sel.get('outcome_id')}` ({sel.get('outcome_label')}), сторона: {sel.get('side')}")
        add(f"- исполненный/запрошенный: {sel.get('filled')}/{sel.get('requested')} ({sel.get('status')})")
        add(f"- стоимость: ${sel.get('cost')}; комиссия: ${sel.get('fee')}; полная: ${sel.get('total_cost')}; VWAP: ${sel.get('vwap')}")
        add(f"- EV: ${sel.get('ev')}; edge: {sel.get('edge')}; худший убыток: ${sel.get('worst_loss')}")
        add(f"- баланс ledger после: ${sel.get('balance_after')}; открытый риск: ${sel.get('open_risk')}")
        add("")

    add("## Проверки")
    add("")
    add("| ID | Проверка | Статус | Ожидание | Факт |")
    add("|---|---|---|---|---|")
    for c in report["checks"]:
        mark = {"pass": "✅", "fail": "❌", "warn": "⚠️", "unknown": "❔"}.get(c["status"], "?")
        add(f"| `{c['id']}` | {c['name']} | {mark} {c['status']} | {c['expected']} | {c['actual']} |")
    add("")

    if report.get("unknowns"):
        add("## Неизвестные значения и пробелы")
        add("")
        for u in report["unknowns"]:
            add(f"- {u}")
        add("")

    add("## go_no_go vs CLI по умолчанию")
    add("")
    cfg = report.get("config") or {}
    cli = report.get("cli_defaults") or {}
    add(f"- min_ev_usd_per_order (конфиг): **{cfg.get('min_ev_usd_per_order')}**; CLI default: **{cli.get('min_ev')}**")
    add(f"- max_loss_per_event: **{cfg.get('max_loss_per_event_pct_of_bankroll')}%** банка → лимит **${cfg.get('max_loss_limit_usd')}**")
    add(f"- max_drawdown_pct_of_bankroll: **{cfg.get('max_drawdown_pct_of_bankroll')}%** → лимит **${cfg.get('max_drawdown_limit_usd')}** (применяется в paper.py)")
    add(f"- min_brier_improvement_vs_market: **{cfg.get('min_brier_improvement_vs_market')}** (гейт оценки)")
    add(f"- cost_haircut_per_share: **{cfg.get('cost_haircut_per_share')}** (не применяется в коде)")
    add(f"- version/fixed_at: {cfg.get('version')} / {cfg.get('fixed_at')}")
    add("")

    st = report.get("settlement") or {}
    add("## Расчёт и выплаты")
    add("")
    add(f"- Статус расчёта: **{st.get('status') or 'PENDING'}**; winner: {st.get('winner') or '—'}")
    add(f"- Выплата: ${st.get('payout') or '—'}; PnL: ${st.get('pnl') or '—'}")
    add(f"- order_settlements: {'есть строка' if st.get('has_row') else 'нет строки'}")
    add("")
    add("Ключевые факты: БД открывается только для чтения; числовые значения пересчитаны независимо; "
        "лимиты risk-конфига применяются как наблюдение — аудит не меняет данные.")
    return "\n".join(lines) + "\n"


def render_summary(report: dict) -> str:
    ch = report.get("counts") or {}
    sel = report.get("selection") or {}
    lines = [
        f"Вердикт аудита: {report.get('verdict')}",
        f"Проверок: {ch.get('pass', 0)} pass / {ch.get('fail', 0)} fail / {ch.get('warn', 0)} warn / {ch.get('unknown', 0)} unknown",
        f"Цепочка: {report['summary']['n_decisions']} решений, {report['summary']['n_orders']} заявок, "
        f"{report['summary']['n_fills']} уровней, {report['summary']['n_ledger']} проводок",
    ]
    if sel:
        lines.append(f"Заявка {sel.get('order_id')}: filled {sel.get('filled')}/{sel.get('requested')} ({sel.get('status')}), "
                     f"полная стоимость ${sel.get('total_cost')}, VWAP ${sel.get('vwap')}, EV ${sel.get('ev')}")
    if report.get("unknowns"):
        lines.append("Неизвестные значения:")
        for u in report["unknowns"]:
            lines.append(f"  - {u}")
    return "\n".join(lines) + "\n"
