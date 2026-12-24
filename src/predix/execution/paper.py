from __future__ import annotations

import hashlib
import json
import statistics
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from ..audit.timeutil import iso_utc, parse_utc
from ..models.mvp import (
    _f_to_c,
    archive_run,
    climatology_sample,
    forecast_daily_max,
    load_outcomes,
    outcome_probabilities_from_values,
    station_point,
)
from ..storage.registry import Registry
from .costs import validate_probabilities
from .valuation import evaluate_buy_no, evaluate_buy_yes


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


def _rules_reasons(registry: Registry, ev_row, require_verified_rules: bool) -> list[str]:
    """Проверка статуса профиля правил события (T09: противоречивые/непроверенные правила)."""
    row = registry.conn.execute(
        "SELECT status FROM resolution_profiles WHERE profile_id=? AND version=?",
        (ev_row["profile_id"], ev_row["profile_version"]),
    ).fetchone()
    if row is None:
        return ["RULES_NOT_FOUND"]
    if row["status"] == "REVIEW_REQUIRED":
        return ["RULES_REVIEW_REQUIRED"]
    if require_verified_rules and row["status"] != "RULES_VERIFIED":
        return ["RULES_NOT_VERIFIED"]
    return []


_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RISK_CONFIG = _REPO_ROOT / "configs" / "go_no_go.yaml"


def _resolve_risk_config(risk_config: str | Path | None) -> Path | None:
    """Путь к go_no_go.yaml.

    None и относительный путь разрешаются от корня репозитория (а не от cwd),
    чтобы риск-лимиты не отключались молча при запуске из другого каталога.
    """
    if risk_config is None:
        return DEFAULT_RISK_CONFIG
    path = Path(risk_config)
    if not path.is_absolute():
        path = _REPO_ROOT / path
    return path


def _risk_pct(risk_config, key: str) -> Decimal | None:
    """Процент из секции risk go_no_go.yaml (None при отсутствии файла/ключа)."""
    path = _resolve_risk_config(risk_config)
    if path is None or not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        pct = (data.get("risk") or {}).get(key)
        return None if pct is None else Decimal(str(pct))
    except Exception:  # noqa: BLE001 - при сбое конфига не блокируем решение
        return None


def _max_event_cost(risk_config, bankroll_d: Decimal) -> Decimal | None:
    """Лимит полной стоимости заявки на событие из configs/go_no_go.yaml (% банка)."""
    pct = _risk_pct(risk_config, "max_loss_per_event_pct_of_bankroll")
    if pct is None:
        return None
    return (bankroll_d * pct / Decimal(100)).quantize(Decimal("0.01"))


def _max_drawdown_limit(risk_config, bankroll_d: Decimal) -> Decimal | None:
    """Лимит просадки банка: max_drawdown_pct_of_bankroll (% от банка)."""
    pct = _risk_pct(risk_config, "max_drawdown_pct_of_bankroll")
    if pct is None:
        return None
    return (bankroll_d * pct / Decimal(100)).quantize(Decimal("0.01"))


def _ledger_peak_and_current(registry: Registry, bankroll_d: Decimal) -> tuple[Decimal, Decimal]:
    """Пиковый и текущий баланс виртуального банка по ledger (до учёта новой заявки)."""
    balances = [
        _dec(row["balance_after"])
        for row in registry.conn.execute("SELECT balance_after FROM ledger ORDER BY id").fetchall()
    ]
    balances = [b for b in balances if b is not None]
    if not balances:
        return bankroll_d, bankroll_d
    return max(balances), balances[-1]


def _latest_forecast_max(
    registry: Registry, *, model: str, day: date, tz_name: str, run_hour: int,
    available_by: datetime, max_back_days: int = 3, point: str | None = None,
) -> tuple[str | None, float | None]:
    """Последний доступный выпуск с run_hour UTC (D-1, затем D-2, D-3)."""
    latest = archive_run(day, tz_name, run_hour)
    for back in range(max_back_days):
        run = latest - timedelta(days=back)
        if run > available_by:
            continue
        run_iso = iso_utc(run)
        val = forecast_daily_max(
            registry, model=model, run_time=run_iso, day=day, tz_name=tz_name, point=point, available_by=available_by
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
    decision_at: datetime,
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
    day = end_dt.date()
    outcomes = load_outcomes(registry, event_id)
    units = {o["unit"] for o in outcomes}
    if len(units) > 1 or units - {"F", "C"}:
        raise ValueError("Inconsistent outcome units")
    unit = next(iter(units), "F")
    cutoff = min(day - timedelta(days=1), decision_at.astimezone(tz).date())
    actuals = {
        date.fromisoformat(r["date"]): float(r["tmax_f"])
        for r in registry.conn.execute(
            "SELECT date,tmax_f FROM daily_actuals WHERE station_id=? AND date<? AND first_seen_at<=?",
            (station_id, cutoff.isoformat(), iso_utc(decision_at)),
        )
    }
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
        d_i = parse_utc(te["end_at"]).date()
        y_i = actuals.get(d_i)
        if y_i is None:
            continue
        _, t1 = _latest_forecast_max(
            registry, model=model, day=d_i, tz_name=timezone_name, run_hour=run_hour, point=point,
            available_by=decision_at,
        )
        _, t2 = (
            _latest_forecast_max(
                registry, model=second_model, day=d_i, tz_name=timezone_name, run_hour=run_hour,
                point=point, available_by=decision_at,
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
        registry, model=model, day=day, tz_name=timezone_name, run_hour=run_hour, point=point,
        available_by=decision_at,
    )
    run_second, T2 = (
        _latest_forecast_max(
            registry, model=second_model, day=day, tz_name=timezone_name, run_hour=run_hour,
            point=point, available_by=decision_at,
        )
        if second_model
        else (None, None)
    )

    def probabilities(values):
        converted = [_f_to_c(v) for v in values] if unit == "C" else values
        return outcome_probabilities_from_values(converted, outcomes)

    probs: dict[str, list[float]] = {}
    sample = climatology_sample(actuals, day, clim_half_window)
    if len(sample) >= 20:
        probs["climatology"] = probabilities(sample)
    if T1 is not None and len(errs1) >= min_train:
        probs["nwp"] = probabilities([T1 + e for e in errs1])
    if T1 is not None and T2 is not None and len(errs_ens) >= min_train:
        probs["ensemble"] = probabilities(
            [(T1 + T2) / 2 + e for e in errs_ens]
        )

    return {
        "day": day,
        "run_time": run_live,
        "outcomes": outcomes,
        "probs": probs,
        "unit": unit,
        "second_run_time": run_second,
        "T": _f_to_c(T1) if unit == "C" and T1 is not None else T1,
        "T2": _f_to_c(T2) if unit == "C" and T2 is not None else T2,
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
    side: str = "auto",
    require_verified_rules: bool = True,
    risk_config: str | Path | None = None,
    model: str = "ecmwf_ifs",
    second_model: str | None = "gfs_global",
    reports_dir: Path = Path("reports/decisions"),
    data_dir: Path = Path("data/decisions"),
) -> dict:
    """Решение по событию (раздел 8.2 ТЗ): вероятности модели, стакан YES/NO, EV, лимиты.

    side: 'auto' — выбирать лучший EV среди покупок YES и NO; 'YES'/'NO' — только эта сторона.
    Решение неизменяемо и идемпотентно: повтор с тем же ключом возвращает прежнее.
    """
    side_mode = str(side).upper()
    if side_mode not in ("AUTO", "YES", "NO"):
        raise ValueError(f"invalid side: {side!r} (expected auto|YES|NO)")
    dt = parse_utc(decision_at) if decision_at else datetime.now(timezone.utc)
    if dt is None:
        raise ValueError(f"invalid decision_at: {decision_at!r}")
    decision_at_iso = iso_utc(dt)
    decision_id = f"{event_id}|{strategy_id}|{decision_at_iso}"

    if not require_verified_rules:
        decision_id += "|research"
    existing = registry.get_decision(decision_id)
    if existing:
        payload = json.loads(existing["payload_json"] or "{}")
        if require_verified_rules and not (payload.get("forecast") or {}).get("verified_rules_required"):
            raise ValueError("Legacy decision lacks verified rules. Use a new strategy version.")
        payload["reused"] = True
        return payload

    size_d = Decimal(str(size))
    bankroll_d = Decimal(str(bankroll))
    min_edge_d = Decimal(str(min_edge))
    min_ev_d = Decimal(str(min_ev))

    ev_row = registry.conn.execute(
        "SELECT event_id, slug, end_at, station_id, profile_id, profile_version "
        "FROM events WHERE event_id=?",
        (event_id,),
    ).fetchone()
    if ev_row is None:
        raise ValueError(f"event not found: {event_id}")
    station_id = ev_row["station_id"]
    tz_name = _station_timezone(registry, station_id)
    slug = ev_row["slug"]

    yes_snaps = registry.latest_market_snapshots(event_id, "YES", as_of=decision_at_iso)
    no_snaps = registry.latest_market_snapshots(event_id, "NO", as_of=decision_at_iso)
    reasons: list[str] = list(_rules_reasons(registry, ev_row, require_verified_rules))
    rows: list[dict] = []
    probs_info = None
    prob_source = None
    probs: list[float] | None = None
    chosen = None
    status = "NO_TRADE"
    max_event_cost = _max_event_cost(risk_config, bankroll_d)
    max_drawdown_limit = _max_drawdown_limit(risk_config, bankroll_d)

    tok_rows = registry.conn.execute(
        "SELECT outcome_id, token_yes, token_no FROM outcomes WHERE event_id=?", (event_id,)
    ).fetchall()
    cur_tokens = {r["outcome_id"]: (r["token_yes"], r["token_no"]) for r in tok_rows}
    yes_by_outcome = {s["outcome_id"]: s for s in yes_snaps}
    no_by_outcome = {s["outcome_id"]: s for s in no_snaps}

    if not yes_snaps:
        reasons.append("BOOK_MISSING")
    elif side_mode == "NO" and not no_snaps:
        reasons.append("BOOK_MISSING")
    else:
        fetched = parse_utc(yes_snaps[0]["fetched_at"])
        age_h = (dt - fetched).total_seconds() / 3600 if fetched else None
        if age_h is None or age_h > max_snapshot_age_hours:
            reasons.append("DATA_STALE")
        # T09: смена токена или неполный набор книг → NO_TRADE до повторной синхронизации
        for oid, (ty, tn) in cur_tokens.items():
            sy = yes_by_outcome.get(oid)
            if sy is not None and ty and sy.get("token_id") != ty:
                reasons.append("TOKEN_CHANGED")
            sn = no_by_outcome.get(oid)
            if sn is not None and tn and sn.get("token_id") != tn:
                reasons.append("TOKEN_CHANGED")
        expected_yes = sum(1 for oid, (ty, _) in cur_tokens.items() if ty)
        if expected_yes and len(yes_snaps) < expected_yes:
            reasons.append("BOOK_GAP")
    reasons = list(dict.fromkeys(reasons))

    if not reasons:
        probs_info = event_model_probabilities(
            registry, event_id=event_id, station_id=station_id, timezone_name=tz_name,
            model=model, second_model=second_model, decision_at=dt,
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
                effective_fee = fee_rate
                if effective_fee is None:
                    fee_row = registry.conn.execute(
                        "SELECT fee_rate FROM outcomes WHERE event_id=? AND fee_rate IS NOT NULL LIMIT 1",
                        (event_id,),
                    ).fetchone()
                    effective_fee = Decimal(fee_row["fee_rate"]) if fee_row and fee_row["fee_rate"] else Decimal("0")

                for idx, outcome in enumerate(outcomes):
                    oid = outcome["outcome_id"]
                    p_yes = Decimal(str(probs[idx]))
                    p_no = Decimal(1) - p_yes
                    options = []
                    for side_name, snap, prob_side in (
                        ("YES", yes_by_outcome.get(oid), p_yes),
                        ("NO", no_by_outcome.get(oid), p_no),
                    ):
                        if side_name == "YES" and side_mode == "NO":
                            continue
                        if side_name == "NO" and side_mode == "YES":
                            continue
                        if not snap or not snap.get("asks"):
                            continue
                        asks = [
                            {"price": Decimal(str(lv["price"])), "size": Decimal(str(lv["size"]))}
                            for lv in snap["asks"]
                        ]
                        asks.sort(key=lambda x: x["price"])
                        best_ask = asks[0]["price"]
                        if side_name == "YES":
                            val = evaluate_buy_yes(
                                size_d, p_yes, asks, fee_rate=effective_fee,
                                limit_price=_dec(limit_price), allow_partial=allow_partial,
                            )
                        else:
                            val = evaluate_buy_no(
                                size_d, p_no, asks, fee_rate=effective_fee,
                                limit_price=_dec(limit_price), allow_partial=allow_partial,
                            )
                        options.append(
                            {
                                "side": side_name,
                                "edge_vs_ask": float(prob_side - best_ask),
                                "valuation": val,
                                "market": {
                                    "fetched_at": snap["fetched_at"],
                                    "best_bid": snap.get("best_bid"),
                                    "best_ask": str(best_ask),
                                    "n_ask_levels": len(asks),
                                },
                            }
                        )
                    row = {
                        "outcome_id": oid,
                        "label": outcome["label"],
                        "prob": probs[idx],
                        "prob_no": float(p_no),
                        "side": None,
                        "market": None,
                        "valuation": None,
                        "edge_vs_ask": None,
                        "options": options,
                    }
                    if options:
                        best_opt = max(options, key=lambda o: o["valuation"]["ev"])
                        row.update(
                            {
                                "side": best_opt["side"],
                                "market": best_opt["market"],
                                "valuation": best_opt["valuation"],
                                "edge_vs_ask": best_opt["edge_vs_ask"],
                            }
                        )
                    rows.append(row)

                if not any(o["valuation"]["filled"] > 0 for r in rows for o in r["options"]):
                    reasons.append("INSUFFICIENT_DEPTH")
                else:
                    eligible = []
                    for r in rows:
                        for opt in r["options"]:
                            val = opt["valuation"]
                            if val["filled"] <= 0 or opt["edge_vs_ask"] is None:
                                continue
                            if Decimal(str(opt["edge_vs_ask"])) < min_edge_d:
                                continue
                            if val["ev"] < min_ev_d:
                                continue
                            if val["total_cost"] > bankroll_d:
                                continue
                            eligible.append(
                                {
                                    "row": r,
                                    "side": opt["side"],
                                    "edge_vs_ask": opt["edge_vs_ask"],
                                    "market": opt["market"],
                                    "valuation": val,
                                }
                            )
                    if eligible and max_event_cost is not None:
                        risk_ok = [
                            c for c in eligible if c["valuation"]["total_cost"] <= max_event_cost
                        ]
                        if not risk_ok:
                            reasons.append("RISK_LIMIT_EXCEEDED")
                        eligible = risk_ok
                    if eligible and max_drawdown_limit is not None:
                        # max_drawdown_pct_of_bankroll: текущая просадка от пика банка
                        # плюс худший убыток новой заявки не должны превышать лимит
                        peak_balance, current_balance = _ledger_peak_and_current(registry, bankroll_d)
                        current_drawdown = peak_balance - current_balance
                        dd_ok = [
                            c for c in eligible
                            if current_drawdown + c["valuation"]["total_cost"] <= max_drawdown_limit
                        ]
                        if not dd_ok:
                            reasons.append("MAX_DRAWDOWN_EXCEEDED")
                        eligible = dd_ok
                    if not eligible:
                        if not reasons:
                            reasons.append("NO_EDGE")
                    else:
                        chosen = max(eligible, key=lambda c: c["valuation"]["ev"])

    order_record = None
    ledger_balance = None
    chosen_outcome_id = chosen["row"]["outcome_id"] if chosen else None
    chosen_label = chosen["row"]["label"] if chosen else None
    chosen_side = chosen["side"] if chosen else None
    if chosen is not None:
        val = chosen["valuation"]
        status = "PAPER_ORDER"
        order_id = "ord-" + hashlib.sha256(
            f"{decision_id}|{chosen_outcome_id}|{chosen_side}".encode("utf-8")
        ).hexdigest()[:12]
        order_status = "FILLED" if val["full_fill"] else "PARTIAL"
        order_record = {
            "order_id": order_id,
            "decision_id": decision_id,
            "event_id": event_id,
            "outcome_id": chosen_outcome_id,
            "side": chosen_side,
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
        if registry.ledger_has_entry("BUY", order_id):
            # T10: повтор после сбоя между списанием и фиксацией не списывает дважды
            ledger_balance = registry.ledger_balance()
        else:
            ledger_balance = registry.add_ledger_entry(
                "BUY", -val["total_cost"], order_id=order_id, event_id=event_id,
                note=f"buy {val['filled']} {chosen_side} {chosen_label} @ {val['vwap']}",
            )
        registry.save_paper_order(order_record, order_record["fills"])

    forecast_payload = {
        "verified_rules_required": require_verified_rules,
        "unit": probs_info["unit"] if probs_info else None,
        "second_run_time": probs_info["second_run_time"] if probs_info else None,
        "day": probs_info["day"].isoformat() if probs_info else None,
        "run_time": probs_info["run_time"] if probs_info else None,
        "T": probs_info["T"] if probs_info else None,
        "T2": probs_info["T2"] if probs_info else None,
        "errors_n": probs_info["errors_n"] if probs_info else None,
    }
    # T12: хеш входов (вероятности, выпуск, книги) — для проверки воспроизводимости
    snap_signature = sorted(
        (s["outcome_id"], s["token_id"], s["fetched_at"], len(s.get("asks") or []))
        for s in (yes_snaps + no_snaps)
    )
    canon_inputs = {
        "event_id": event_id,
        "decision_at": decision_at_iso,
        "strategy_id": strategy_id,
        "size": str(size_d),
        "bankroll": str(bankroll_d),
        "min_edge": str(min_edge_d),
        "min_ev": str(min_ev_d),
        "side_mode": side_mode,
        "prob_source": prob_source,
        "probs": [round(float(p), 12) for p in probs] if probs is not None else None,
        "forecast": forecast_payload,
        "snapshots": snap_signature,
    }
    inputs_hash = hashlib.sha256(
        json.dumps(canon_inputs, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()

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
        "side": side_mode,
        "prob_source": prob_source,
        "probabilities": {
            "outcomes": [o["outcome_id"] for o in (probs_info["outcomes"] if probs_info else [])],
            "labels": [o["label"] for o in (probs_info["outcomes"] if probs_info else [])],
            **{k: v for k, v in (probs_info["probs"].items() if probs_info else [])},
        },
        "forecast": forecast_payload,
        "rows": rows,
        "inputs_hash": inputs_hash,
        "chosen_outcome_id": chosen_outcome_id,
        "chosen_side": chosen_side,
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
        "best_outcome_id": chosen_outcome_id,
        "edge": str(chosen["edge_vs_ask"]) if chosen else None,
        "ev": str(chosen["valuation"]["ev"]) if chosen else None,
        "worst_loss": str(chosen["valuation"]["worst_loss"]) if chosen else None,
        "inputs_json": json.dumps(
            {"snapshot": yes_snaps[0]["fetched_at"] if yes_snaps else None,
             "prob_source": prob_source, "forecast": forecast_payload,
             "inputs_hash": inputs_hash},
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
    add(f"- Запрошено: {payload['size']} шт; сторона: {payload.get('side', 'auto')}; банк: ${payload['bankroll']}; "
        f"порог edge ≥ {payload['min_edge']}, EV ≥ ${payload['min_ev']}")
    anc = payload.get("forecast") or {}
    if anc.get("verified_rules_required") is False:
        add("- Исследовательский режим. Проверка RULES_VERIFIED отключена.")
    add(f"- Прогноз: день {anc.get('day')}, выпуск {anc.get('run_time')}; "
        f"ECMWF max {_fmt(anc.get('T'), 1)}°{anc.get('unit')}, GFS max {_fmt(anc.get('T2'), 1)}°{anc.get('unit')}; "
        f"ошибок в обучении: {anc.get('errors_n')}")
    add(f"- Источник вероятностей: {payload.get('prob_source')}")
    add(f"- **Статус: {payload['status']}**" + (f"; причины: {', '.join(payload['reasons'])}" if payload['reasons'] else ""))
    add("")
    probs = payload.get("probabilities") or {}
    labels = probs.get("labels", [])
    source = payload.get("prob_source")
    add("## Диапазоны")
    add("")
    add("| Диапазон | сторона | p модели | bid | ask | edge | заполнено | стоимость $ | комиссия $ | полная $ | EV $ |")
    add("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for row in payload.get("rows", []):
        idx = next((i for i, oid in enumerate(probs.get("outcomes", [])) if oid == row["outcome_id"]), None)
        prob = row["prob"] if row["prob"] is not None else (probs.get(source, [])[idx] if idx is not None else None)
        mkt = row.get("market") or {}
        val = row.get("valuation") or {}
        add(
            f"| {row['label']} | {row.get('side') or '—'} | {_fmt(prob)} | {mkt.get('best_bid', '—')} | "
            f"{mkt.get('best_ask', '—')} | {_fmt(row.get('edge_vs_ask'))} | {val.get('filled', '—')} | "
            f"{_fmt(val.get('cost'), 4)} | {_fmt(val.get('fee'), 4)} | {_fmt(val.get('total_cost'), 4)} | "
            f"{_fmt(val.get('ev'), 4)} |"
        )
    add("")
    if payload.get("order"):
        o = payload["order"]
        add("## Виртуальная заявка")
        add("")
        add(f"- order_id: `{o['order_id']}`; сторона: {o.get('side', 'YES')}; статус: {o['status']}; "
            f"исполнено {o['filled']} из {o['requested_size']} шт")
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
