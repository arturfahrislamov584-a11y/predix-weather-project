"""Демонстрационная цепочка для аудита (синтетические данные).

Собирает в временной базе минимальную, но цельную цепочку
решение → заявка → fills → ledger без записи в data/predix.db:

- событие не закрыто, расчёт PENDING (открытый риск);
- профиль правил RULES_PARSED — не RULES_VERIFIED (предупреждение);
- частичное исполнение (7 из 10 запрошенных);
- лимит min_ev конфига (5.0) совпадает с новым CLI-дефолтом; записанный в payload
  min_ev 0.50 сохранён как исторический (как решение до исправления CLI);
- один BUY-провод в ledger, баланс объясняется суммой проводок.

Данные демонстрационные: не смешиваются с реальными наблюдениями.
"""
from __future__ import annotations

import json
import tempfile
from decimal import Decimal
from pathlib import Path

from ...execution.costs import taker_fee
from ...storage.registry import Registry

DEMO_DECISION_AT = "2026-12-23T17:45:00Z"
DEMO_FETCHED_AT = "2026-12-23T17:44:00Z"

_FILLS = [(Decimal("0.28"), Decimal("2")), (Decimal("0.31"), Decimal("5"))]
_PROB_YES = Decimal("0.5")
_LABELS = ["58°F to 59°F", "60°F to 61°F", "62°F to 63°F"]
_CHOSEN_ID = "demo-out-2"
_EVENT_ID = "polymarket:demo-1"
_ORDER_ID = "ord-demo-1"
_DECISION_ID = f"{_EVENT_ID}|demo_strategy_v1|{DEMO_DECISION_AT}"


def _computed():
    filled = sum((s for _, s in _FILLS), Decimal(0))
    cost = sum((p * s for p, s in _FILLS), Decimal(0))
    fee = sum((taker_fee(s, p, Decimal("0.01")) for p, s in _FILLS), Decimal(0))
    total = cost + fee
    vwap = cost / filled if filled > 0 else None
    ev = filled * _PROB_YES - total
    edge = _PROB_YES - min((p for p, _ in _FILLS), default=Decimal(0))
    return filled, cost, fee, total, vwap, ev, edge


def build_demo_db(tmp_dir: str | Path | None = None):
    """Собрать демо-базу. Возвращает (db_path, registry)."""
    work = Path(tmp_dir) if tmp_dir else Path(tempfile.mkdtemp(prefix="predix_paper_audit_demo_"))
    work.mkdir(parents=True, exist_ok=True)
    db_path = work / "demo.db"
    if db_path.exists():
        db_path.unlink()
    registry = Registry(db_path)
    conn = registry.conn
    try:
        conn.execute(
            "INSERT INTO stations(station_id, name, latitude, longitude, elevation_m, timezone, "
            "active_from, active_to, external_ids_json, created_at, updated_at) "
            "VALUES ('KLGA','LaGuardia Airport, New York',40.7769,-73.874,6.0,'America/New_York',"
            "'2026-12-01',NULL,'{}','2026-12-23T00:00:00Z','2026-12-23T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO resolution_profiles(profile_id, version, station_id, product, unit, precision, "
            "rounding, aggregation, day_boundary, status, label_validation, rules_url, rules_text, "
            "rules_text_sha256, verified_by, effective_from, effective_to, profile_json, created_at, "
            "updated_at) VALUES ('klga_daily_max',1,'KLGA','daily_max','F',0,'half_up','max',"
            "'local_midnight','RULES_PARSED','UNVALIDATED',NULL,'demo rules',NULL,NULL,'2026-12-01',"
            "NULL,'{}','2026-12-23T00:00:00Z','2026-12-23T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO events(event_id, venue, venue_event_id, series_id, series_slug, slug, title, "
            "station_id, profile_id, profile_version, start_at, end_at, closed, closed_time, "
            "rules_hash, description, outcomes_count, first_seen_at, updated_at, raw_sha256) "
            "VALUES (?, 'polymarket', 'demo-1', '10005', 'nyc-daily-weather', "
            "'demo-highest-temperature-in-nyc', 'Demo highest temperature in NYC', 'KLGA', "
            "'klga_daily_max', 1, '2026-12-22T07:00:00Z', '2026-12-24T12:00:00Z', 0, NULL, "
            "'demohash', 'demo rules text', 3, '2026-12-23T00:00:00Z', '2026-12-23T00:00:00Z', NULL)",
            (_EVENT_ID,),
        )
        for i, label in enumerate(_LABELS):
            token = f"yes-{i+1}"
            conn.execute(
                "INSERT INTO outcomes(event_id, outcome_id, label, question, lower, upper, "
                "lower_inclusive, upper_inclusive, unit, sort_order, market_id, condition_id, "
                "token_yes, token_no, tick_size, min_order_size, volume, neg_risk, fees_enabled, "
                "fee_rate, fee_taker_only, accepting_orders, closed, winner, resolution_source, "
                "updated_at) VALUES (?, ?, ?, 'demo', ?, ?, 1, 1, 'F', ?, ?, ?, ?, ?, '0.001', '5', "
                "'100', 1, 1, '0.01', 1, 1, 0, NULL, 'demo', '2026-12-23T00:00:00Z')",
                (_EVENT_ID, f"demo-out-{i+1}", label, str(55 + 2 * i), str(56 + 2 * i), i + 1,
                 f"demo-out-{i+1}", f"0x{i}", token, f"no-{i}"),
            )

        # книга YES для выбранного диапазона
        conn.execute(
            "INSERT INTO market_snapshots(event_id, outcome_id, token_id, side, fetched_at, "
            "source_ts, book_hash, best_bid, best_ask, bids_json, asks_json) "
            "VALUES (?, ?, ?, 'YES', ?, ?, 'h', ?, ?, '[]', ?)",
            (_EVENT_ID, _CHOSEN_ID, "yes-2", DEMO_FETCHED_AT, "1", "0.26", "0.28",
             json.dumps([{"price": "0.28", "size": "2"}, {"price": "0.31", "size": "999"}])),
        )

        filled, cost, fee, total, vwap, ev, edge = _computed()

        payload = {
            "decision_id": _DECISION_ID,
            "event_id": _EVENT_ID,
            "event_slug": "demo-highest-temperature-in-nyc",
            "decision_at": DEMO_DECISION_AT,
            "strategy_id": "demo_strategy_v1",
            "status": "PAPER_ORDER",
            "reasons": [],
            "size": 10,
            "bankroll": "1000",
            "fee_rate": None,
            "min_edge": "0.05",
            "min_ev": "0.50",
            "prob_source": "ensemble",
            "probabilities": {
                "outcomes": ["demo-out-1", "demo-out-2", "demo-out-3"],
                "labels": _LABELS,
                "ensemble": [0.2, 0.5, 0.3],
            },
            "forecast": {
                "verified_rules_required": False,
                "day": "2026-12-24",
                "run_time": "2026-12-22T12:00:00Z",
                "T": 59.0,
                "errors_n": {"nwp": 10, "ensemble": 10},
            },
            "chosen_outcome_id": _CHOSEN_ID,
            "order": {
                "order_id": _ORDER_ID,
                "decision_id": _DECISION_ID,
                "event_id": _EVENT_ID,
                "outcome_id": _CHOSEN_ID,
                "side": "YES",
                "requested_size": 10,
                "limit_price": None,
                "status": "PARTIAL",
                "filled": int(filled),
                "cost": str(cost),
                "fee": str(fee),
                "total_cost": str(total),
                "vwap": str(vwap),
                "created_at": DEMO_DECISION_AT,
                "fills": [{"price": str(p), "size": str(s)} for p, s in _FILLS],
            },
            "ledger_balance_after": str(Decimal("1000") - total),
            "created_at": DEMO_DECISION_AT,
        }

        registry.save_decision({
            "decision_id": _DECISION_ID,
            "event_id": _EVENT_ID,
            "decision_at": DEMO_DECISION_AT,
            "created_at": DEMO_DECISION_AT,
            "strategy_id": "demo_strategy_v1",
            "status": "PAPER_ORDER",
            "reasons_json": "[]",
            "requested_size": 10,
            "best_outcome_id": _CHOSEN_ID,
            "edge": str(edge),
            "ev": str(ev),
            "worst_loss": str(total),
            "inputs_json": json.dumps({"prob_source": "ensemble"}, ensure_ascii=False),
            "payload_json": json.dumps(payload, ensure_ascii=False, default=str),
        })

        registry.save_paper_order(
            {
                "order_id": _ORDER_ID,
                "decision_id": _DECISION_ID,
                "event_id": _EVENT_ID,
                "outcome_id": _CHOSEN_ID,
                "side": "YES",
                "requested_size": 10,
                "limit_price": None,
                "status": "PARTIAL",
                "filled": int(filled),
                "cost": str(cost),
                "fee": str(fee),
                "total_cost": str(total),
                "vwap": str(vwap),
                "created_at": DEMO_DECISION_AT,
            },
            [{"price": str(p), "size": str(s)} for p, s in _FILLS],
        )

        registry.add_ledger_entry("DEPOSIT", Decimal("1000"), note="initial virtual bankroll")
        registry.add_ledger_entry("BUY", -total, order_id=_ORDER_ID, event_id=_EVENT_ID,
                                  note=f"buy {filled} YES demo-out-2 @ {vwap}")

        return db_path, registry
    except Exception:
        registry.close()
        raise


def close_demo_db(registry, db_path: Path) -> None:
    try:
        registry.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        Path(db_path).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
