from __future__ import annotations

import hashlib
import json
import statistics
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from ..audit.timeutil import iso_utc, parse_utc
from ..models.mvp import (
    climatology_sample,
    forecast_daily_max,
    load_daily_actuals,
    load_outcomes,
    outcome_probabilities_from_values,
    station_point,
)
from ..storage.registry import Registry
from .costs import validate_probabilities
from .valuation import evaluate_buy_yes


def _dec(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def _station_timezone(registry: Registry, station_id: str) -> str:
    row = registry.conn.execute(
        "SELECT timezone FROM stations WHERE station_id=?", (station_id,)
    ).fetchone()
    return row["timezone"] if row else "America/New_York"


def _latest_forecast_max(
    registry: Registry, *, model: str, day: date, tz_name: str, run_hour: int,
    max_back_days: int = 3, point: str | None = None,
) -> tuple[str | None, float | None]:
    """Последний доступный выпуск с run_hour UTC (D-1, затем D-2, D-3)."""
    for back in range(1, max_back_days + 1):
        d_run = day - timedelta(days=back)
        run_iso = iso_utc(
            datetime(d_run.year, d_run.month, d_run.day, run_hour, tzinfo=timezone.utc)
        )
        val = forecast_daily_max(
            registry, model=model, run_time=run_iso, day=day, tz_name=tz_name, point=point
        )
        if val is not None:
            return run_iso, val
    return None, None


def event_model_probabilities(
    registry: Registry,
    *,
    event_id: str,
    station_id: str,
    timezone_name: str,
    model: str = "ecmwf_ifs",
    second_model: str | None = "gfs_global",
    run_hour: int = 12,
    train_start: date | None = None,
    min_train: int = 10,
    clim_half_window: int = 15,
) -> dict:
    """Вероятности диапазонов для события: климатология, NWP, ансамбль (walk-forward)."""
    tz = ZoneInfo(timezone_name)
    ev = registry.conn.execute(
        "SELECT event_id, slug, end_at FROM events WHERE event_id=?", (event_id,)
    ).fetchone()
    if ev is None:
        raise ValueError(f"event not found: {event_id}")
    end_dt = parse_utc(ev["end_at"])
    if end_dt is None:
        raise ValueError(f"event {event_id} has no end_at")
    day = end_dt.astimezone(tz).date()
    outcomes = load_outcomes(registry, event_id)
    actuals = load_daily_actuals(registry, station_id)
    point = station_point(registry, station_id)
    if train_start is None:
        train_start = day - timedelta(days=125)

    lower_iso = f"{train_start.isoformat()}T00:00:00Z"
    upper_iso = f"{day.isoformat()}T00:00:00Z"
    train_events = registry.conn.execute(
        """
        SELECT e.event_id, e.end_at FROM events e
        JOIN settlements s ON s.event_id = e.event_id AND s.version = 1
        WHERE e.station_id=? AND e.closed=1 AND s.status='RESOLVED'
          AND e.end_at >= ? AND e.end_at < ?
        ORDER BY e.end_at
        """,
        (station_id, lower_iso, upper_iso),
    ).fetchall()

    errs1: list[float] = []
    errs2: list[float] = []
    errs_ens: list[float] = []
    for te in train_events:
        d_i = parse_utc(te["end_at"]).astimezone(tz).date()
        y_i = actuals.get(d_i)
        if y_i is None:
            continue
        _, t1 = _latest_forecast_max(
            registry, model=model, day=d_i, tz_name=timezone_name, run_hour=run_hour, point=point
        )
        _, t2 = (
            _latest_forecast_max(
                registry, model=second_model, day=d_i, tz_name=timezone_name, run_hour=run_hour,
                point=point,
            )
            if second_model
            else (None, None)
        )
        if t1 is not None:
            errs1.append(y_i - t1)
        if t2 is not None:
            errs2.append(y_i - t2)
        if t1 is not None and t2 is not None:
            errs_ens.append(y_i - (t1 + t2) / 2)

    run_live, T1 = _latest_forecast_max(
        registry, model=model, day=day, tz_name=timezone_name, run_hour=run_hour, point=point
    )
    _, T2 = (
        _latest_forecast_max(
            registry, model=second_model, day=day, tz_name=timezone_name, run_hour=run_hour,
            point=point,
        )
        if second_model
        else (None, None)
    )

    probs: dict[str, list[float]] = {}
    sample = climatology_sample(actuals, day, clim_half_window)
    if len(sample) >= 20:
        probs["climatology"] = outcome_probabilities_from_values(sample, outcomes)
    if T1 is not None and len(errs1) >= min_train:
        probs["nwp"] = outcome_probabilities_from_values([T1 + e for e in errs1], outcomes)
    if T1 is not None and T2 is not None and len(errs_ens) >= min_train:
        probs["ensemble"] = outcome_probabilities_from_values(
            [(T1 + T2) / 2 + e for e in errs_ens], outcomes
        )

    return {
        "day": day,
        "run_time": run_live,
        "outcomes": outcomes,
        "probs": probs,
        "T": T1,
        "T2": T2,
        "errors_n": {"nwp": len(errs1), "second": len(errs2), "ensemble": len(errs_ens)},
    }


def _fmt(x, digits: int = 3) -> str:
    if x is None:
        return "—"
    try:
        return f"{float(x):.{digits}f}".replace(".", ",")
    except (TypeError, ValueError):
        return str(x)


def run_decide(
    registry: Registry,
    *,
    event_id: str,
    decision_at: str | None = None,
    strategy_id: str = "edge_ensemble_v1",
    size=100,
    bankroll=500,
    fee_rate=None,
    min_edge=Decimal("0.05"),
    min_ev=Decimal("0.50"),
    max_snapshot_age_hours: float = 2.0,
    allow_partial: bool = True,
    limit_price=None,
    model: str = "ecmwf_ifs",
    second_model: str | None = "gfs_global",
    reports_dir: Path = Path("reports/decisions"),
    data_dir: Path = Path("data/decisions"),
) -> dict:
    """Решение по событию (раздел 8.2 ТЗ): вероятности модели, стакан, EV, лимиты.

    Решение неизменяемо и идемпотентно: повтор с тем же ключом возвращает прежнее.
    """
    dt = parse_utc(decision_at) if decision_at else datetime.now(timezone.utc)
    if dt is None:
        raise ValueError(f"invalid decision_at: {decision_at!r}")
    decision_at_iso = iso_utc(dt)
    decision_id = f"{event_id}|{strategy_id}|{decision_at_iso}"

    existing = registry.get_decision(decision_id)
    if existing:
        payload = json.loads(existing["payload_json"] or "{}")
        payload["reused"] = True
        return payload

    size_d = Decimal(str(size))
    bankroll_d = Decimal(str(bankroll))
    min_edge_d = Decimal(str(min_edge))
    min_ev_d = Decimal(str(min_ev))

    ev_row = registry.conn.execute(
        "SELECT event_id, slug, end_at, station_id FROM events WHERE event_id=?", (event_id,)
    ).fetchone()
    if ev_row is None:
        raise ValueError(f"event not found: {event_id}")
    station_id = ev_row["station_id"]
    tz_name = _station_timezone(registry, station_id)
    slug = ev_row["slug"]

    snapshots = registry.latest_market_snapshots(event_id)
    reasons: list[str] = []
    rows: list[dict] = []
    probs_info = None
    prob_source = None
    chosen = None
    status = "NO_TRADE"

    if not snapshots:
        reasons.append("BOOK_MISSING")
    else:
        fetched = parse_utc(snapshots[0]["fetched_at"])
        age_h = (dt - fetched).total_seconds() / 3600 if fetched else None
        if age_h is None or age_h > max_snapshot_age_hours:
            reasons.append("DATA_STALE")
        if reasons:
            snapshots = []

    if not any(r in reasons for r in ("BOOK_MISSING", "DATA_STALE")):
        probs_info = event_model_probabilities(
            registry, event_id=event_id, station_id=station_id, timezone_name=tz_name,
            model=model, second_model=second_model,
        )
        outcomes = probs_info["outcomes"]
        if not outcomes:
            reasons.append("OUTCOMES_MISSING")
        else:
            for source in ("ensemble", "nwp", "climatology"):
                if source in probs_info["probs"]:
                    prob_source = source
                    break
            if prob_source is None:
                reasons.append("MODEL_DISTRIBUTION_INVALID")
            else:
                probs = probs_info["probs"][prob_source]
                issues = validate_probabilities(probs)
                if issues:
                    reasons.append("MODEL_DISTRIBUTION_INVALID")

            if not reasons:
                snap_by_outcome = {s["outcome_id"]: s for s in snapshots}
                effective_fee = fee_rate
                if effective_fee is None:
                    fee_row = registry.conn.execute(
                        "SELECT fee_rate FROM outcomes WHERE event_id=? AND fee_rate IS NOT NULL LIMIT 1",
                        (event_id,),
                    ).fetchone()
                    effective_fee = Decimal(fee_row["fee_rate"]) if fee_row and fee_row["fee_rate"] else Decimal("0")

                for idx, outcome in enumerate(outcomes):
                    snap = snap_by_outcome.get(outcome["outcome_id"])
                    prob = probs[idx]
                    row = {
                        "outcome_id": outcome["outcome_id"],
                        "label": outcome["label"],
                        "prob": prob,
                        "market": None,
                        "valuation": None,
                        "edge_vs_ask": None,
                    }
                    if snap is not None and snap.get("asks"):
                        asks = [
                            {"price": Decimal(str(lv["price"])), "size": Decimal(str(lv["size"]))}
                            for lv in snap["asks"]
                        ]
                        asks.sort(key=lambda x: x["price"])
                        best_ask = asks[0]["price"]
                        val = evaluate_buy_yes(
                            size_d, prob, asks, fee_rate=effective_fee,
                            limit_price=_dec(limit_price), allow_partial=allow_partial,
                        )
                        row["market"] = {
                            "fetched_at": snap["fetched_at"],
                            "best_bid": snap.get("best_bid"),
                            "best_ask": str(best_ask),
                            "n_ask_levels": len(asks),
                        }
                        row["edge_vs_ask"] = float(Decimal(str(prob)) - best_ask)
                        row["valuation"] = val
                    rows.append(row)

                if not any(r["valuation"] and r["valuation"]["filled"] > 0 for r in rows):
                    reasons.append("INSUFFICIENT_DEPTH")
                else:
                    eligible = [
                        r for r in rows
                        if r["valuation"]
                        and r["valuation"]["filled"] > 0
                        and r["edge_vs_ask"] is not None
                        and Decimal(str(r["edge_vs_ask"])) >= min_edge_d
                        and r["valuation"]["ev"] >= min_ev_d
                        and r["valuation"]["total_cost"] <= bankroll_d
                    ]
                    if not eligible:
                        reasons.append("NO_EDGE")
                    else:
                        chosen = max(eligible, key=lambda r: r["valuation"]["ev"])

    order_record = None
    ledger_balance = None
    if chosen is not None:
        val = chosen["valuation"]
        status = "PAPER_ORDER"
        order_id = "ord-" + hashlib.sha256(
            f"{decision_id}|{chosen['outcome_id']}".encode("utf-8")
        ).hexdigest()[:12]
        order_status = "FILLED" if val["full_fill"] else "PARTIAL"
        order_record = {
            "order_id": order_id,
            "decision_id": decision_id,
            "event_id": event_id,
            "outcome_id": chosen["outcome_id"],
            "side": "YES",
            "requested_size": int(size_d),
            "limit_price": str(limit_price) if limit_price is not None else None,
            "status": order_status,
            "filled": int(val["filled"]),
            "cost": val["cost"],
            "fee": val["fee"],
            "total_cost": val["total_cost"],
            "vwap": val["vwap"],
            "created_at": iso_utc(dt),
            "fills": [{"price": p, "size": s} for p, s in val["levels"]],
        }
        if registry.conn.execute("SELECT COUNT(*) AS c FROM ledger").fetchone()["c"] == 0:
            registry.add_ledger_entry("DEPOSIT", bankroll_d, note="initial virtual bankroll")
        ledger_balance = registry.add_ledger_entry(
            "BUY", -val["total_cost"], order_id=order_id, event_id=event_id,
            note=f"buy {val['filled']} YES {chosen['label']} @ {val['vwap']}",
        )
        registry.save_paper_order(order_record, order_record["fills"])

    payload = {
        "decision_id": decision_id,
        "event_id": event_id,
        "event_slug": slug,
        "decision_at": decision_at_iso,
        "strategy_id": strategy_id,
        "status": status,
        "reasons": reasons,
        "size": int(size_d),
        "bankroll": str(bankroll_d),
        "fee_rate": str(fee_rate) if fee_rate is not None else None,
        "min_edge": str(min_edge_d),
        "min_ev": str(min_ev_d),
        "prob_source": prob_source,
        "probabilities": {
            "outcomes": [o["outcome_id"] for o in (probs_info["outcomes"] if probs_info else [])],
            "labels": [o["label"] for o in (probs_info["outcomes"] if probs_info else [])],
            **{k: v for k, v in (probs_info["probs"].items() if probs_info else [])},
        },
        "forecast": {
            "day": probs_info["day"].isoformat() if probs_info else None,
            "run_time": probs_info["run_time"] if probs_info else None,
            "T": probs_info["T"] if probs_info else None,
            "T2": probs_info["T2"] if probs_info else None,
            "errors_n": probs_info["errors_n"] if probs_info else None,
        },
        "rows": rows,
        "chosen_outcome_id": chosen["outcome_id"] if chosen else None,
        "order": order_record,
        "ledger_balance_after": str(ledger_balance) if ledger_balance is not None else None,
        "created_at": iso_utc(datetime.now(timezone.utc)),
    }

    record = {
        "decision_id": decision_id,
        "event_id": event_id,
        "decision_at": decision_at_iso,
        "created_at": payload["created_at"],
        "strategy_id": strategy_id,
        "status": status,
        "reasons_json": json.dumps(reasons, ensure_ascii=False),
        "requested_size": int(size_d),
        "best_outcome_id": payload["chosen_outcome_id"],
        "edge": str(chosen["edge_vs_ask"]) if chosen else None,
        "ev": str(chosen["valuation"]["ev"]) if chosen else None,
        "worst_loss": str(chosen["valuation"]["worst_loss"]) if chosen else None,
        "inputs_json": json.dumps(
            {"snapshot": snapshots[0]["fetched_at"] if snapshots else None,
             "prob_source": prob_source, "forecast": payload["forecast"]},
            ensure_ascii=False, default=str,
        ),
        "payload_json": json.dumps(payload, ensure_ascii=False, default=str),
    }
    registry.save_decision(record)

    reports_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    suffix = decision_at_iso[:10]
    report_path = reports_dir / f"decision-{slug}-{suffix}.md"
    report_path.write_text(render_decision_report(payload), encoding="utf-8")
    (data_dir / f"decision-{slug}-{suffix}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    payload["report_path"] = str(report_path)
    return payload


def render_decision_report(payload: dict) -> str:
    lines: list[str] = []
    add = lines.append
    add("# Решение по событию (бумажная торговля, этап 3)")
    add("")
    add(f"- Событие: `{payload['event_slug']}` ({payload['event_id']})")
    add(f"- Момент решения (UTC): {payload['decision_at']}; стратегия: {payload['strategy_id']}")
    add(f"- Запрошено: {payload['size']} шт YES; банк: ${payload['bankroll']}; "
        f"порог edge ≥ {payload['min_edge']}, EV ≥ ${payload['min_ev']}")
    anc = payload.get("forecast") or {}
    add(f"- Прогноз: день {anc.get('day')}, выпуск {anc.get('run_time')}; "
        f"ECMWF max {_fmt(anc.get('T'), 1)}°F, GFS max {_fmt(anc.get('T2'), 1)}°F; "
        f"ошибок в обучении: {anc.get('errors_n')}")
    add(f"- Источник вероятностей: {payload.get('prob_source')}")
    add(f"- **Статус: {payload['status']}**" + (f"; причины: {', '.join(payload['reasons'])}" if payload['reasons'] else ""))
    add("")
    probs = payload.get("probabilities") or {}
    labels = probs.get("labels", [])
    source = payload.get("prob_source")
    add("## Диапазоны")
    add("")
    add("| Диапазон | p модели | bid | ask | edge | заполнено | стоимость $ | комиссия $ | полная $ | EV $ |")
    add("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for row in payload.get("rows", []):
        idx = next((i for i, oid in enumerate(probs.get("outcomes", [])) if oid == row["outcome_id"]), None)
        prob = row["prob"] if row["prob"] is not None else (probs.get(source, [])[idx] if idx is not None else None)
        mkt = row.get("market") or {}
        val = row.get("valuation") or {}
        add(
            f"| {row['label']} | {_fmt(prob)} | {mkt.get('best_bid', '—')} | {mkt.get('best_ask', '—')} | "
            f"{_fmt(row.get('edge_vs_ask'))} | {val.get('filled', '—')} | "
            f"{_fmt(val.get('cost'), 4)} | {_fmt(val.get('fee'), 4)} | {_fmt(val.get('total_cost'), 4)} | "
            f"{_fmt(val.get('ev'), 4)} |"
        )
    add("")
    if payload.get("order"):
        o = payload["order"]
        add("## Виртуальная заявка")
        add("")
        add(f"- order_id: `{o['order_id']}`; статус: {o['status']}; исполнено {o['filled']} из {o['requested_size']} шт")
        add(f"- VWAP: ${o['vwap']}; стоимость: ${o['cost']}; комиссия: ${o['fee']}; полная: ${o['total_cost']}")
        add(f"- Уровни: " + ", ".join(f"{f['size']}@{f['price']}" for f in o["fills"]))
        add(f"- Баланс после: ${payload.get('ledger_balance_after')}")
    else:
        add("Заявка не создана (NO_TRADE).")
    add("")
    add("Ограничения: вероятности модели предварительные (короткая выборка, один город); "
        "исполнение — виртуальное по снимку стакана без реальных заявок; "
        "комиссия тейкера по формуле C×rate×p×(1−p); проскальзывание по уровням учтено.")
    return "\n".join(lines) + "\n"
