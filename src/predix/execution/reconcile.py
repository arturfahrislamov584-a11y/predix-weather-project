"""Сверка бумажных заявок с расчётами событий (раздел 8–9 ТЗ, симулятор v2).

RESOLVED → выплата по позиции (YES платит $1/шт, если выиграл его диапазон; NO — если не выиграл),
запись SETTLEMENT в ledger (идемпотентно по order_id) и запись в order_settlements.
VOID / DISPUTED / MISSING / AMBIGUOUS → фиксируются в order_settlements и сводке без выплаты
и без «выдуманного возврата»: ждут ручного разбора.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from ..audit.timeutil import iso_utc
from ..storage.registry import Registry


def _dec(value) -> Decimal | None:
    if value in (None, ""):
        return None
    return Decimal(str(value))


def _outcome_label(registry: Registry, event_id: str, outcome_id: str | None) -> str | None:
    if not outcome_id:
        return None
    row = registry.conn.execute(
        "SELECT label FROM outcomes WHERE event_id=? AND outcome_id=?", (event_id, outcome_id)
    ).fetchone()
    return row["label"] if row else outcome_id


def run_reconcile(
    registry: Registry,
    *,
    out_dir: Path = Path("reports/decisions"),
    data_dir: Path = Path("data/decisions"),
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    now_iso = iso_utc(datetime.now(timezone.utc))

    orders = [
        dict(r)
        for r in registry.conn.execute(
            """
            SELECT o.*, e.slug AS event_slug
            FROM paper_orders o LEFT JOIN events e ON e.event_id = o.event_id
            ORDER BY o.created_at, o.order_id
            """
        ).fetchall()
    ]
    counters = {
        "orders": len(orders), "filled_orders": 0, "settled": 0, "won": 0, "lost": 0,
        "pending": 0, "void": 0, "disputed": 0, "missing": 0, "ambiguous": 0,
    }
    payout_total = Decimal(0)
    realized_pnl = Decimal(0)
    items: list[dict] = []

    for o in orders:
        filled = int(o.get("filled") or 0)
        order_item = {
            "order_id": o["order_id"],
            "decision_id": o["decision_id"],
            "event_id": o["event_id"],
            "event_slug": o.get("event_slug"),
            "outcome_id": o["outcome_id"],
            "outcome_label": _outcome_label(registry, o["event_id"], o["outcome_id"]),
            "side": (o.get("side") or "YES").upper(),
            "filled": filled,
            "total_cost": o.get("total_cost"),
        }
        if filled <= 0:
            order_item.update(
                {"settlement_status": "NOT_FILLED", "payout": None, "pnl": None,
                 "note": "заявка не исполнена"}
            )
            items.append(order_item)
            continue
        counters["filled_orders"] += 1

        existing = registry.get_order_settlement(o["order_id"])
        st_row = registry.conn.execute(
            "SELECT status, official_winner_outcome_id FROM settlements "
            "WHERE event_id=? AND version=1",
            (o["event_id"],),
        ).fetchone()

        if existing and existing["status"] == "RESOLVED":
            payout = _dec(existing.get("payout")) or Decimal(0)
            pnl = _dec(existing.get("pnl")) or Decimal(0)
            won = payout > 0
            counters["settled"] += 1
            counters["won" if won else "lost"] += 1
            payout_total += payout
            realized_pnl += pnl
            order_item.update(
                {
                    "settlement_status": "RESOLVED",
                    "winner_outcome_id": existing.get("winner_outcome_id"),
                    "winner_label": _outcome_label(
                        registry, o["event_id"], existing.get("winner_outcome_id")
                    ),
                    "payout": str(payout),
                    "pnl": str(pnl),
                    "ledger_entry_id": existing.get("ledger_entry_id"),
                    "note": existing.get("note"),
                }
            )
            items.append(order_item)
            continue

        if st_row is None or st_row["status"] == "PENDING":
            counters["pending"] += 1
            order_item.update(
                {"settlement_status": "PENDING", "winner_outcome_id": None, "winner_label": None,
                 "payout": None, "pnl": None, "note": "ожидает расчёта события"}
            )
            items.append(order_item)
            continue

        st_status = st_row["status"]
        winner = st_row["official_winner_outcome_id"]
        if st_status == "RESOLVED" and winner:
            side = (o.get("side") or "YES").upper()
            won = (side == "YES" and winner == o["outcome_id"]) or (
                side == "NO" and winner != o["outcome_id"]
            )
            payout = Decimal(filled) if won else Decimal(0)
            pnl = payout - (_dec(o.get("total_cost")) or Decimal(0))
            if not registry.ledger_has_entry("SETTLEMENT", o["order_id"]):
                registry.add_ledger_entry(
                    "SETTLEMENT", payout, order_id=o["order_id"], event_id=o["event_id"],
                    note=f"settle {side} {o['outcome_id']}: payout {payout} "
                         f"({'won' if won else 'lost'})",
                )
            entry_id = registry.last_ledger_entry_id("SETTLEMENT", o["order_id"])
            note = "winner" if won else "loser"
            registry.upsert_order_settlement(
                {
                    "order_id": o["order_id"], "event_id": o["event_id"], "status": "RESOLVED",
                    "winner_outcome_id": winner, "payout": str(payout), "pnl": str(pnl),
                    "ledger_entry_id": entry_id, "note": note, "created_at": now_iso,
                }
            )
            counters["settled"] += 1
            counters["won" if won else "lost"] += 1
            payout_total += payout
            realized_pnl += pnl
            order_item.update(
                {
                    "settlement_status": "RESOLVED",
                    "winner_outcome_id": winner,
                    "winner_label": _outcome_label(registry, o["event_id"], winner),
                    "payout": str(payout), "pnl": str(pnl), "ledger_entry_id": entry_id,
                    "note": note,
                }
            )
            items.append(order_item)
            continue

        # VOID / DISPUTED / MISSING / AMBIGUOUS / RESOLVED без победителя:
        # без автоматической выплаты и без «выдуманного возврата» — ждёт ручного разбора
        status = st_status if st_status in ("VOID", "DISPUTED", "MISSING", "AMBIGUOUS") else "AMBIGUOUS"
        note = "требует ручного разбора; выплата не начислялась"
        registry.upsert_order_settlement(
            {
                "order_id": o["order_id"], "event_id": o["event_id"], "status": status,
                "winner_outcome_id": winner, "payout": None, "pnl": None,
                "ledger_entry_id": None, "note": note, "created_at": now_iso,
            }
        )
        counters[status.lower()] += 1
        order_item.update(
            {
                "settlement_status": status, "winner_outcome_id": winner,
                "winner_label": _outcome_label(registry, o["event_id"], winner),
                "payout": None, "pnl": None, "note": note,
            }
        )
        items.append(order_item)

    balance = registry.ledger_balance()
    result = {
        "created_at": now_iso,
        "counters": {
            **counters,
            "payout_total": str(payout_total),
            "realized_pnl": str(realized_pnl),
            "ledger_balance": str(balance),
        },
        "items": items,
    }
    (data_dir / "reconcile.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (out_dir / "reconcile.md").write_text(render_reconcile_report(result), encoding="utf-8")
    return result


def render_reconcile_report(result: dict) -> str:
    c = result["counters"]
    lines: list[str] = ["# Сверка бумажных заявок (reconcile)", ""]
    add = lines.append
    add(f"Момент сверки (UTC): {result['created_at']}")
    add("")
    add(f"- Заявок всего: {c['orders']} (исполненных: {c['filled_orders']})")
    add(f"- Рассчитано (RESOLVED): {c['settled']} — выиграли {c['won']}, проиграли {c['lost']}")
    add(f"- Ожидают расчёта (PENDING): {c['pending']}; VOID: {c['void']}; DISPUTED: {c['disputed']}; "
        f"MISSING: {c['missing']}; AMBIGUOUS: {c['ambiguous']}")
    add(f"- Выплаты по расчётам: ${c['payout_total']}; реализованный PnL: ${c['realized_pnl']}; "
        f"баланс ledger: ${c['ledger_balance']}")
    add("")
    add("| Заявка | Событие | Сторона | Диапазон | Кол-во | Полная стоимость $ | Статус | Победитель | Выплата $ | PnL $ |")
    add("|---|---|---|---|---:|---:|---|---|---:|---:|")
    for it in result["items"]:
        add(
            f"| `{it['order_id']}` | {it.get('event_slug') or it['event_id']} | {it['side']} | "
            f"{it.get('outcome_label') or it['outcome_id']} | {it['filled']} | {it.get('total_cost')} | "
            f"{it['settlement_status']} | {it.get('winner_label') or '—'} | {it.get('payout') or '—'} | "
            f"{it.get('pnl') or '—'} |"
        )
    add("")
    add("Правила: RESOLVED — YES платит $1 за шт, если выиграл его диапазон; NO платит $1 за шт, "
        "если диапазон не выиграл. VOID/DISPUTED/MISSING/AMBIGUOUS не получают автоматической "
        "выплаты или возврата и ждут ручного разбора. Повторный reconcile идемпотентен.")
    return "\n".join(lines) + "\n"
