"""Сканер стоимости полного набора исходов (06 «Arbitrage»).

Локальный инструмент: показывает стоимость одинакового количества YES
каждого исхода по доступным уровням ask по событию, проверяет полноту
диапазонов, токены, синхронность снимков, тип снимка, комиссии и минимальные
размеры заказов. Выплату сопоставляет со стоимостью только при подтверждённой
матрице исходов — иначе оставляет исследовательскую оценку с причиной блокировки.

Все вычисления — Decimal. Данные только читаются; база открывается через
SQLite URI с mode=ro.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from ...rules.partition import check_partition
from ...audit.polymarket import buy_cost
from ...execution.costs import taker_fee
from ...domain.models import Outcome as DomainOutcome
from ...domain.units import normalize_unit


# --------------------------------------------------------------------------- вход

@dataclass(frozen=True)
class AskLevel:
    """Один уровень ask: цена и объём в лотах."""
    price: Decimal
    size: Decimal


@dataclass(frozen=True)
class BidLevel:
    """Один уровень bid (нужен для оценки выхода из частично заполненной позиции)."""
    price: Decimal
    size: Decimal


@dataclass(frozen=True)
class LevelFill:
    """Исполнение части заявки на конкретном уровне ask."""
    price: Decimal
    size: Decimal
    cost: Decimal
    fee: Decimal


@dataclass(frozen=True)
class OutcomeSpec:
    """Ожидаемый исход события (диапазон, токен, лимиты)."""
    outcome_id: str
    label: str
    lower: Decimal | None = None
    upper: Decimal | None = None
    lower_inclusive: bool = False
    upper_inclusive: bool = False
    unit: str = "F"
    sort_order: int = 0
    token_yes: str | None = None
    min_order_size: Decimal | None = None
    tick_size: Decimal | None = None
    fee_rate: Decimal | None = None
    fees_enabled: bool | None = None
    closed: bool | None = None
    accepting_orders: bool | None = None

    def to_domain_outcome(self) -> DomainOutcome:
        return DomainOutcome(
            outcome_id=self.outcome_id,
            label=self.label,
            lower=self.lower,
            upper=self.upper,
            lower_inclusive=self.lower_inclusive,
            upper_inclusive=self.upper_inclusive,
            unit=self.unit,
            sort_order=self.sort_order,
        )


@dataclass
class OutcomeBook:
    """Снимок YES-книги одного исхода на определённый момент времени."""
    outcome_id: str
    token_id: str | None
    asks: list[AskLevel]
    best_ask: Decimal | None
    fetched_at: datetime | None
    source_ts: str | None
    book_hash: str | None
    snapshot_kind: str | None
    best_bid: Decimal | None = None
    closed: bool | None = None
    accepting_orders: bool | None = None
    bids: list[BidLevel] = field(default_factory=list)


# --------------------------------------------------------------------------- проверки

@dataclass
class Validation:
    """Результат проверок матрицы исходов."""
    partition_ok: bool = False
    partition_issues: list[str] = field(default_factory=list)
    tokens_ok: bool = False
    token_missing: list[str] = field(default_factory=list)
    snapshots_sync: bool = False
    sync_spread_seconds: float | None = None
    snapshot_kinds_ok: bool = False
    snapshot_kinds_issue: list[str] = field(default_factory=list)
    fees_known: bool = False
    fees_unknown: list[str] = field(default_factory=list)
    snapshot_present: bool = False
    snapshot_missing: list[str] = field(default_factory=list)
    closed_outcomes: list[str] = field(default_factory=list)
    accepting_orders_off: list[str] = field(default_factory=list)
    missing_expected: list[str] = field(default_factory=list)
    profile_is_rules_verified: bool = False
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def confirmed(self) -> bool:
        """Матрица подтверждена: правила верифицированы и нет блокировок."""
        return self.profile_is_rules_verified and not self.blockers


def _parse_fetched_at(value) -> datetime | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_set(
    specs: list[OutcomeSpec],
    books: dict[str, OutcomeBook],
    *,
    precision: int = 0,
    rules_status: str | None = None,
    tolerance_seconds: float = 1.0,
) -> Validation:
    """Проверяет полноту диапазонов, токены, синхронность, тип снимка, комиссии.

    Возвращает Validation. Блокирующие причины перечислены в ``blockers``;
    предупреждения — в ``warnings``.
    """
    v = Validation()
    spec_ids = [s.outcome_id for s in specs]
    book_ids = set(books)

    # Неполное разбиение.
    v.partition_issues = check_partition([s.to_domain_outcome() for s in specs], precision)
    v.partition_ok = not v.partition_issues
    if v.partition_issues:
        v.blockers.append("partition: " + "; ".join(v.partition_issues))

    # Токены.
    book_missing = [s.outcome_id for s in specs if s.outcome_id not in book_ids]
    v.snapshot_missing = list(book_missing)
    v.missing_expected = list(book_missing)

    # Токены у ожидаемых исходов.
    token_missing = [s.outcome_id for s in specs if not s.token_yes]
    v.token_missing = token_missing
    v.tokens_ok = not token_missing
    if token_missing:
        v.blockers.append("missing YES tokens: " + ", ".join(token_missing))

    # Синхронность снимков (одинаковое fetched_at / разброс <= tolerance).
    times = [_parse_fetched_at(b.fetched_at) for b in books.values()]
    times = [t for t in times if t is not None]
    if len(times) < len(specs):
        v.snapshots_sync = False
        v.sync_spread_seconds = None
        v.blockers.append("snapshots: not all outcomes have a fetched_at timestamp")
    else:
        spread = (max(times) - min(times)).total_seconds()
        v.sync_spread_seconds = spread
        v.snapshots_sync = spread <= tolerance_seconds
        if not v.snapshots_sync:
            v.blockers.append(
                f"snapshots not synchronized: spread {spread:.1f}s > tolerance {tolerance_seconds:.1f}s"
            )

    # Тип снимка: для стоимости по глубине нужен полный стакан.
    wrong_kinds = [f"{b.outcome_id}={b.snapshot_kind}" for b in books.values() if b.snapshot_kind != "full"]
    v.snapshot_kinds_issue = wrong_kinds
    v.snapshot_kinds_ok = not wrong_kinds
    if wrong_kinds:
        v.blockers.append("snapshots are not full books: " + ", ".join(wrong_kinds))

    # Комиссии.
    unknown_fee = [s.outcome_id for s in specs if s.fee_rate is None]
    v.fees_unknown = unknown_fee
    v.fees_known = not unknown_fee
    if unknown_fee:
        v.blockers.append("unknown fee rates for: " + ", ".join(unknown_fee))

    # Закрытые / не принимающие заявки исходы (проверяем по спеке и по снимку).
    for s in specs:
        b = books.get(s.outcome_id)
        if (b.closed if b else None) or s.closed:
            v.closed_outcomes.append(s.outcome_id)
        boo_ao = b.accepting_orders if b else None
        spec_ao = s.accepting_orders
        if boo_ao is False or spec_ao is False:
            v.accepting_orders_off.append(s.outcome_id)

    if v.closed_outcomes:
        v.blockers.append("closed outcomes: " + ", ".join(v.closed_outcomes))
    if v.accepting_orders_off:
        v.blockers.append("outcomes not accepting orders: " + ", ".join(v.accepting_orders_off))

    # Правила верифицированы?
    v.profile_is_rules_verified = (rules_status or "").upper() == "RULES_VERIFIED"
    if not v.profile_is_rules_verified:
        v.blockers.append(
            f"rules not verified (status={rules_status or 'unknown'})"
        )

    # Пропущенные ожидаемые исходы — матрица неполная (блокировка).
    if v.missing_expected:
        v.blockers.append("missing outcomes: " + ", ".join(v.missing_expected))

    # Пустой стакан у ожидаемого исхода — предупреждение, не блокировка.
    for s in specs:
        b = books.get(s.outcome_id)
        if b is not None and not b.asks:
            v.warnings.append(f"{s.outcome_id}: empty ask book")

    return v


# --------------------------------------------------------------------------- расчёт

@dataclass
class OutcomeSizeScan:
    """Результат покупки q исходов по одному исходу."""
    outcome_id: str
    label: str
    token_id: str | None
    best_ask: Decimal | None
    size_target: Decimal
    min_order_size: Decimal | None
    filled: Decimal
    unfilled: Decimal
    cost_pre_fee: Decimal
    fee: Decimal
    total_cost: Decimal
    vwap: Decimal | None
    best_ask_cost: Decimal
    below_min_size: bool
    skipped_reason: str | None
    levels_used: int = 0
    level_fills: list[LevelFill] = field(default_factory=list)
    # Выход из заполненной части по bid (если биды есть в снимке).
    exit_filled: Decimal = Decimal(0)
    exit_proceeds_pre_fee: Decimal = Decimal(0)
    exit_fee: Decimal = Decimal(0)
    exit_complete: bool = True


@dataclass
class SizeResult:
    """Результат покупки q YES по всем исходам."""
    size: Decimal
    per_outcome: list[OutcomeSizeScan]
    total_cost: Decimal
    total_cost_pre_fee: Decimal
    total_fee: Decimal
    best_sum_pre_fee: Decimal
    best_sum_net: Decimal
    gap_vs_best_pre_fee: Decimal
    filled_total: Decimal
    unfilled_total: Decimal
    min_filled: Decimal
    fully_filled: bool
    any_below_min: bool
    # Сценарии
    void_loss: Decimal            # event void → payout 0
    partial_payout_worst: Decimal # worst-case payout = min(filled_i)
    confirmed_payout: Decimal     # q if confirmed matrix
    # Частичное заполнение и выход из позиции.
    partial_payout_best: Decimal = Decimal(0)
    worst_profit_if_partial: Decimal = Decimal(0)
    best_profit_if_partial: Decimal = Decimal(0)
    exit_proceeds_total: Decimal | None = None
    exit_loss: Decimal | None = None
    exit_complete: bool = False
    sequential_execution: dict | None = None


def _sell_to_bids(bids: list[BidLevel], size: Decimal, fee_rate: Decimal | None):
    """Продажа size по bid (от высокой цены к низкой) с комиссией тейкера.

    Возвращает (filled, proceeds_pre_fee, fee)."""
    filled = Decimal(0)
    proceeds = Decimal(0)
    fee = Decimal(0)
    for lv in bids:
        if filled >= size:
            break
        take = min(lv.size, size - filled)
        if take <= 0:
            continue
        filled += take
        proceeds += take * lv.price
        if fee_rate is not None:
            fee += taker_fee(take, lv.price, fee_rate)
    return filled, proceeds, fee


def _leg_scan(s: OutcomeSpec, b: OutcomeBook | None, q: Decimal) -> OutcomeSizeScan:
    """Покупка q YES одного исхода: уровни ask, комиссии, выход по bid."""
    if b is None:
        return OutcomeSizeScan(
            outcome_id=s.outcome_id, label=s.label, token_id=s.token_yes,
            best_ask=None, size_target=q, min_order_size=s.min_order_size,
            filled=Decimal(0), unfilled=q, cost_pre_fee=Decimal(0), fee=Decimal(0),
            total_cost=Decimal(0), vwap=None, best_ask_cost=Decimal(0),
            below_min_size=False, skipped_reason="no snapshot",
        )

    best = b.best_ask
    if best is None and b.asks:
        best = min(lv.price for lv in b.asks)
    best_ask_cost = (best or Decimal(0)) * q

    min_size = s.min_order_size
    below_min = min_size is not None and q < min_size
    if below_min:
        return OutcomeSizeScan(
            outcome_id=s.outcome_id, label=s.label, token_id=s.token_yes,
            best_ask=best, size_target=q, min_order_size=min_size,
            filled=Decimal(0), unfilled=q, cost_pre_fee=Decimal(0), fee=Decimal(0),
            total_cost=Decimal(0), vwap=None, best_ask_cost=best_ask_cost,
            below_min_size=True, skipped_reason=f"q={q} below minimum order {min_size}",
        )

    asks = [{"price": lv.price, "size": lv.size} for lv in b.asks]
    res = buy_cost(asks, q)
    filled = res["filled"]
    cost = res["cost"]
    unfilled = res["unfilled"]
    fee = Decimal(0)
    level_fills: list[LevelFill] = []
    for price, take in res["levels"]:
        level_fee = taker_fee(take, price, s.fee_rate) if s.fee_rate is not None else Decimal(0)
        fee += level_fee
        level_fills.append(LevelFill(
            price=price, size=take, cost=price * take, fee=level_fee,
        ))

    total = cost + fee
    vwap = (cost / filled) if filled else None

    exit_filled = Decimal(0)
    exit_proceeds_pre = Decimal(0)
    exit_fee = Decimal(0)
    exit_complete = True
    if filled > 0:
        if b.bids:
            exit_filled, exit_proceeds_pre, exit_fee = _sell_to_bids(b.bids, filled, s.fee_rate)
            exit_complete = exit_filled == filled
        else:
            # Без бидов стоимость выхода из позиции по снимку неизвестна.
            exit_complete = False

    return OutcomeSizeScan(
        outcome_id=s.outcome_id, label=s.label, token_id=s.token_yes,
        best_ask=best, size_target=q, min_order_size=min_size,
        filled=filled, unfilled=unfilled, cost_pre_fee=cost, fee=fee,
        total_cost=total, vwap=vwap, best_ask_cost=best_ask_cost,
        below_min_size=False, skipped_reason=None,
        levels_used=len(res["levels"]),
        level_fills=level_fills,
        exit_filled=exit_filled,
        exit_proceeds_pre_fee=exit_proceeds_pre,
        exit_fee=exit_fee,
        exit_complete=exit_complete,
    )


def _cost_for_size(specs, books, q):
    """Стоимость набора для конкретного размера q (без проверок матрицы)."""
    per_outcome: list[OutcomeSizeScan] = []
    total_cost = Decimal(0)
    total_pre = Decimal(0)
    total_fee = Decimal(0)
    best_sum = Decimal(0)
    best_sum_net = Decimal(0)
    filled_total = Decimal(0)
    unfilled_total = Decimal(0)
    min_filled = Decimal(q)
    any_below_min = False
    exit_proceeds_pre = Decimal(0)
    exit_fee_total = Decimal(0)
    exit_complete_all = True

    for s in specs:
        scan = _leg_scan(s, books.get(s.outcome_id), q)
        per_outcome.append(scan)
        any_below_min = any_below_min or scan.below_min_size
        total_cost += scan.total_cost
        total_pre += scan.cost_pre_fee
        total_fee += scan.fee
        if scan.skipped_reason is None:
            best_sum += scan.best_ask_cost
            best_ask_fee = (
                taker_fee(q, scan.best_ask, s.fee_rate)
                if scan.best_ask is not None and s.fee_rate is not None
                else Decimal(0)
            )
            best_sum_net += scan.best_ask_cost + best_ask_fee
        filled_total += scan.filled
        unfilled_total += scan.unfilled
        min_filled = min(min_filled, scan.filled)
        exit_proceeds_pre += scan.exit_proceeds_pre_fee
        exit_fee_total += scan.exit_fee
        if not scan.exit_complete:
            exit_complete_all = False

    filled_values = [p.filled for p in per_outcome]
    partial_payout_worst = min(filled_values, default=Decimal(0))
    partial_payout_best = max(filled_values, default=Decimal(0))
    fully_filled = unfilled_total == 0 and not any_below_min and len(per_outcome) == len(specs)
    exit_net = exit_proceeds_pre - exit_fee_total
    return {
        "size": q,
        "per_outcome": per_outcome,
        "total_cost": total_cost,
        "total_cost_pre_fee": total_pre,
        "total_fee": total_fee,
        "best_sum_pre_fee": best_sum,
        "best_sum_net": best_sum_net,
        "filled_total": filled_total,
        "unfilled_total": unfilled_total,
        "min_filled": min_filled,
        "fully_filled": fully_filled,
        "any_below_min": any_below_min,
        "void_loss": total_cost,
        "partial_payout_worst": partial_payout_worst,
        "partial_payout_best": partial_payout_best,
        "worst_profit_if_partial": partial_payout_worst - total_cost,
        "best_profit_if_partial": partial_payout_best - total_cost,
        "exit_proceeds_total": exit_net if exit_complete_all else None,
        "exit_loss": (total_cost - exit_net) if exit_complete_all else None,
        "exit_complete": exit_complete_all,
        "confirmed_payout": q,
    }


def _sequential_execution(specs, books, q, order=None):
    """Последовательное исполнение набора с остановкой на незаполненном шаге.

    Показывает роль порядка: если ранний исход не имеет глубины (или ниже
    минимального размера), оставшиеся исходы не покупаются — выплата не
    гарантируется, а потраченная часть остаётся направленной позицией.
    """
    by_id = {s.outcome_id: s for s in specs}
    ordered_ids = list(order) if order else [s.outcome_id for s in specs]
    for s in specs:
        if s.outcome_id not in ordered_ids:
            ordered_ids.append(s.outcome_id)

    scans: list[OutcomeSizeScan] = []
    total_cost = Decimal(0)
    total_fee = Decimal(0)
    completed_legs = 0
    aborted_at = None
    abort_reason = None

    for oid in ordered_ids:
        s = by_id.get(oid)
        if s is None:
            continue
        scan = _leg_scan(s, books.get(oid), q)
        scans.append(scan)
        total_cost += scan.total_cost
        total_fee += scan.fee
        if scan.skipped_reason is not None or scan.unfilled > 0:
            aborted_at = oid
            abort_reason = scan.skipped_reason or f"unfilled {scan.unfilled}"
            break
        completed_legs += 1

    all_filled = aborted_at is None and completed_legs == len(specs)
    guaranteed = q if all_filled else Decimal(0)
    return {
        "order": ordered_ids,
        "executed": [s.outcome_id for s in scans],
        "completed_legs": completed_legs,
        "aborted_at": aborted_at,
        "abort_reason": abort_reason,
        "all_filled": all_filled,
        "total_cost": total_cost,
        "total_fee": total_fee,
        "guaranteed_payout": guaranteed,
        "worst_case_net": guaranteed - total_cost,
        "best_case_payout": max((s.filled for s in scans), default=Decimal(0)),
    }


def scan_set(
    specs: list[OutcomeSpec],
    books: dict[str, OutcomeBook],
    sizes,
    *,
    rules_status: str | None = None,
    precision: int = 0,
    tolerance_seconds: float = 1.0,
    execution_order: list[str] | None = None,
) -> dict:
    """Проверяет матрицу и считает стоимость набора для нескольких размеров.

    Возвращает словарь с validation, sizes, confirmed-флажком и сценариями.
    ``execution_order`` задаёт порядок исполнения шагов набора для сценария
    последовательного исполнения (по умолчанию — порядок исходов события).
    """
    validation = validate_set(
        specs, books, precision=precision, rules_status=rules_status,
        tolerance_seconds=tolerance_seconds,
    )

    if sizes is None:
        sizes = [Decimal("10")]
    if isinstance(sizes, (str, int, Decimal)):
        sizes = [sizes]
    size_list = [Decimal(str(s)) for s in sizes]

    per_size: list[SizeResult] = []
    for q in size_list:
        c = _cost_for_size(specs, books, q)
        per_size.append(SizeResult(
            size=q,
            per_outcome=c["per_outcome"],
            total_cost=c["total_cost"],
            total_cost_pre_fee=c["total_cost_pre_fee"],
            total_fee=c["total_fee"],
            best_sum_pre_fee=c["best_sum_pre_fee"],
            best_sum_net=c["best_sum_net"],
            gap_vs_best_pre_fee=c["total_cost"] - c["best_sum_pre_fee"],
            filled_total=c["filled_total"],
            unfilled_total=c["unfilled_total"],
            min_filled=c["min_filled"],
            fully_filled=c["fully_filled"],
            any_below_min=c["any_below_min"],
            void_loss=c["void_loss"],
            partial_payout_worst=c["partial_payout_worst"],
            confirmed_payout=c["confirmed_payout"],
            partial_payout_best=c["partial_payout_best"],
            worst_profit_if_partial=c["worst_profit_if_partial"],
            best_profit_if_partial=c["best_profit_if_partial"],
            exit_proceeds_total=c["exit_proceeds_total"],
            exit_loss=c["exit_loss"],
            exit_complete=c["exit_complete"],
            sequential_execution=_sequential_execution(specs, books, q, execution_order),
        ))

    return {
        "validation": validation,
        "sizes": per_size,
        "rules_status": rules_status,
        "confirmed": validation.confirmed,
        "precision": precision,
    }


def load_books_at(conn, event_id, outcome_ids, fetched_at):
    """Загружает полные снимки всех исходов с указанным fetched_at."""
    books: dict[str, OutcomeBook] = {}
    for oid in outcome_ids:
        row = conn.execute(
            "SELECT * FROM market_snapshots WHERE event_id=? AND outcome_id=? AND side='YES' "
            "AND snapshot_kind='full' AND fetched_at=?",
            (event_id, oid, fetched_at),
        ).fetchone()
        if row is None:
            return None
        books[oid] = book_from_snapshot(dict(row), outcome_id=oid)
    return books


def synchronized_full_snapshots(conn, event_id, outcome_ids):
    """Список моментов, когда все исходы имеют полный снимок (синхронно)."""
    placeholders = ",".join("?" * len(outcome_ids))
    q = (
        "SELECT fetched_at FROM market_snapshots "
        "WHERE event_id=? AND side='YES' AND snapshot_kind='full' "
        "AND outcome_id IN (" + placeholders + ") "
        "GROUP BY fetched_at HAVING COUNT(DISTINCT outcome_id)=" + str(len(outcome_ids)) + " "
        "ORDER BY fetched_at"
    )
    rows = conn.execute(q, (event_id, *outcome_ids)).fetchall()
    return [r["fetched_at"] for r in rows]


def latency_scenarios_for_snapshots(specs, sizes, snapshots, *, limit=3):
    """Стоимость набора на соседних моментах (задержка решения → исполнение)."""
    scenarios = []
    if not snapshots or len(snapshots) < 2:
        return scenarios
    size_list = [Decimal(str(s)) for s in sizes]
    for i in range(len(snapshots) - 1):
        t0, books0 = snapshots[i]
        t1, books1 = snapshots[i + 1]
        d0 = _parse_fetched_at(t0)
        d1 = _parse_fetched_at(t1)
        delay = (d1 - d0).total_seconds() if d0 and d1 else None
        per_size = []
        for q in size_list:
            c0 = _cost_for_size(specs, books0, q)
            c1 = _cost_for_size(specs, books1, q)
            per_size.append({
                "size": q,
                "cost_decision": c0["total_cost"],
                "cost_execution": c1["total_cost"],
                "delta": c1["total_cost"] - c0["total_cost"],
                "relative_pct": (
                    (c1["total_cost"] - c0["total_cost"]) / c0["total_cost"] * 100
                    if c0["total_cost"] else None
                ),
                "unfilled_decision": c0["unfilled_total"],
                "unfilled_execution": c1["unfilled_total"],
                "filled_decision": c0["filled_total"],
                "filled_execution": c1["filled_total"],
                "worst_profit_execution": c1["worst_profit_if_partial"],
            })
        scenarios.append({
            "decision_at": t0,
            "execution_at": t1,
            "delay_seconds": delay,
            "per_size": per_size,
        })
        if len(scenarios) >= limit:
            break
    return scenarios


def latency_scenarios(conn, event_id, specs, sizes, *, limit=3):
    """Сценарий задержки на синхронных снимках события."""
    outcome_ids = [s.outcome_id for s in specs]
    snapshots = []
    for t in synchronized_full_snapshots(conn, event_id, outcome_ids):
        books = load_books_at(conn, event_id, outcome_ids, t)
        if books:
            snapshots.append((t, books))
    return latency_scenarios_for_snapshots(specs, sizes, snapshots, limit=limit)


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _book_at_or_before(conn, event_id: str, outcome_id: str, as_of: datetime):
    """Последний полный YES-снимок исхода с fetched_at <= as_of."""
    rows = conn.execute(
        "SELECT * FROM market_snapshots WHERE event_id=? AND outcome_id=? AND side='YES' "
        "AND snapshot_kind='full' ORDER BY fetched_at DESC",
        (event_id, outcome_id),
    ).fetchall()
    for row in rows:
        ts = _parse_fetched_at(row["fetched_at"])
        if ts is not None and ts <= as_of:
            return row, ts
    return None, None


def books_as_of(
    conn,
    event_id: str,
    outcome_ids: list[str],
    as_of,
    *,
    decision_at: datetime | None = None,
    leg_times: dict[str, datetime] | None = None,
) -> tuple[dict[str, OutcomeBook], dict[str, dict]]:
    """Книги исходов на момент исполнения каждого шага (as-of по снимкам).

    Для каждого исхода берётся последний полный снимок YES с fetched_at <=
    времени исполнения этого шага (``leg_times[oid]``, иначе ``as_of``).
    Честно отмечает, что снимков между записанными моментами нет.
    """
    as_of_dt = as_of if isinstance(as_of, datetime) else _parse_fetched_at(as_of)
    if as_of_dt is None:
        return {}, {}
    if as_of_dt.tzinfo is None:
        as_of_dt = as_of_dt.replace(tzinfo=timezone.utc)
    if decision_at is not None and decision_at.tzinfo is None:
        decision_at = decision_at.replace(tzinfo=timezone.utc)

    books: dict[str, OutcomeBook] = {}
    meta: dict[str, dict] = {}
    for oid in outcome_ids:
        exec_at = (leg_times or {}).get(oid, as_of_dt)
        if exec_at.tzinfo is None:
            exec_at = exec_at.replace(tzinfo=timezone.utc)
        row, ts = _book_at_or_before(conn, event_id, oid, exec_at)
        if row is None:
            meta[oid] = {
                "snapshot_at": None,
                "age_seconds": None,
                "newer_than_decision": False,
                "missing": True,
            }
            continue
        books[oid] = book_from_snapshot(dict(row), outcome_id=oid)
        meta[oid] = {
            "snapshot_at": row["fetched_at"],
            "age_seconds": (exec_at - ts).total_seconds(),
            "newer_than_decision": bool(decision_at and ts > decision_at),
            "missing": False,
        }
    return books, meta


def latency_profile(
    conn,
    event_id: str,
    specs: list[OutcomeSpec],
    sizes,
    *,
    decision_at=None,
    delays=(60, 300, 1800, 3600),
    order: list[str] | None = None,
    leg_delay_seconds: float = 0,
):
    """Профиль задержки: исполнение набора через ``delays`` после решения.

    Решение принимается на первом синхронном полном снимке (или на
    ``decision_at``), чтобы видеть переходы между записанными снимками.
    Каждый шаг исполняется на последнем записанном полном снимке не позже
    своего момента (``delay + i * leg_delay_seconds``). Это приближение:
    движения цен между записанными снимками не видны; если к моменту
    исполнения более свежего снимка нет, цена принимается неизменной.
    """
    from datetime import timedelta

    outcome_ids = [s.outcome_id for s in specs]
    if decision_at is None:
        times = synchronized_full_snapshots(conn, event_id, outcome_ids)
        if not times:
            return []
        decision_dt = _parse_fetched_at(times[0])
    elif isinstance(decision_at, datetime):
        decision_dt = decision_at if decision_at.tzinfo else decision_at.replace(tzinfo=timezone.utc)
    else:
        decision_dt = _parse_fetched_at(decision_at)
    if decision_dt is None:
        return []

    size_list = [Decimal(str(s)) for s in sizes] if not isinstance(sizes, (str, int, Decimal)) else [Decimal(str(sizes))]
    ordered_ids = list(order) if order else outcome_ids
    for oid in outcome_ids:
        if oid not in ordered_ids:
            ordered_ids.append(oid)

    base_books, _ = books_as_of(conn, event_id, outcome_ids, decision_dt, decision_at=decision_dt)
    base_cost = {q: _cost_for_size(specs, base_books, q) for q in size_list}

    profile = []
    for delay in delays:
        exec_dt = decision_dt + timedelta(seconds=float(delay))
        leg_times = {
            oid: decision_dt + timedelta(seconds=float(delay) + i * float(leg_delay_seconds))
            for i, oid in enumerate(ordered_ids)
        }
        last_leg = max(leg_times.values(), default=exec_dt)
        books, meta = books_as_of(
            conn, event_id, outcome_ids, exec_dt,
            decision_at=decision_dt, leg_times=leg_times,
        )
        per_size = []
        for q in size_list:
            c = _cost_for_size(specs, books, q)
            base = base_cost[q]
            per_size.append({
                "size": q,
                "cost": c["total_cost"],
                "delta": c["total_cost"] - base["total_cost"],
                "relative_pct": (
                    (c["total_cost"] - base["total_cost"]) / base["total_cost"] * 100
                    if base["total_cost"] else None
                ),
                "filled_total": c["filled_total"],
                "unfilled_total": c["unfilled_total"],
                "partial_payout_worst": c["partial_payout_worst"],
                "worst_profit_if_partial": c["worst_profit_if_partial"],
            })
        profile.append({
            "decision_at": _iso_z(decision_dt),
            "execution_at": _iso_z(exec_dt),
            "last_leg_at": _iso_z(last_leg),
            "delay_seconds": float(delay),
            "leg_delay_seconds": float(leg_delay_seconds),
            "legs": meta,
            "missing_outcomes": [oid for oid, m in meta.items() if m.get("missing")],
            "newer_snapshots_used": [
                oid for oid, m in meta.items()
                if m.get("newer_than_decision")
            ],
            "per_size": per_size,
        })
    return profile


# --------------------------------------------------------------------------- чтение

def open_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Открыть базу только для чтения через SQLite URI с mode=ro."""
    p = Path(db_path)
    if not p.exists():
        raise FileNotFoundError(f"database not found: {p}")
    uri = "file:" + str(p.resolve()).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_event(conn: sqlite3.Connection, event_id: str) -> dict | None:
    """Сводка события из реальной базы (только чтение)."""
    ev = conn.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
    if not ev:
        return None
    outcomes = conn.execute(
        "SELECT * FROM outcomes WHERE event_id=? ORDER BY sort_order", (event_id,)
    ).fetchall()
    return {
        "event_id": ev["event_id"],
        "title": ev["title"],
        "station_id": ev["station_id"],
        "profile_id": ev["profile_id"],
        "profile_version": ev["profile_version"],
        "closed": bool(ev["closed"]),
        "end_at": ev["end_at"],
        "outcomes": [dict(o) for o in outcomes],
    }


def load_profile(conn: sqlite3.Connection, profile_id: str, version: int) -> dict | None:
    """Версия профиля расчёта (правило, статус проверки)."""
    row = conn.execute(
        "SELECT * FROM resolution_profiles WHERE profile_id=? AND version=?",
        (profile_id, version),
    ).fetchone()
    if not row:
        return None
    return dict(row)


def spec_from_row(row: dict) -> OutcomeSpec:
    """Построение ожидаемого исхода из строки outcomes."""
    def _dec(v):
        if v is None or v == "":
            return None
        return Decimal(str(v))

    return OutcomeSpec(
        outcome_id=str(row["outcome_id"]),
        label=str(row.get("label") or row["outcome_id"]),
        lower=_dec(row.get("lower")),
        upper=_dec(row.get("upper")),
        lower_inclusive=bool(row.get("lower_inclusive") or 0),
        upper_inclusive=bool(row.get("upper_inclusive") or 0),
        unit=str(row.get("unit") or "F"),
        sort_order=int(row.get("sort_order") or 0),
        token_yes=row.get("token_yes") or None,
        min_order_size=_dec(row.get("min_order_size")),
        tick_size=_dec(row.get("tick_size")),
        fee_rate=_dec(row.get("fee_rate")),
        fees_enabled=bool(row["fees_enabled"]) if row.get("fees_enabled") is not None else None,
        closed=bool(row["closed"]) if row.get("closed") is not None else None,
        accepting_orders=bool(row["accepting_orders"]) if row.get("accepting_orders") is not None else None,
    )


def book_from_snapshot(row: dict, *, outcome_id=None) -> OutcomeBook:
    """Построение снимка книги из строки market_snapshots."""
    asks_raw = row.get("asks_json") or "[]"
    try:
        asks_list = json.loads(asks_raw) if isinstance(asks_raw, str) else asks_raw
    except json.JSONDecodeError:
        asks_list = []
    asks: list[AskLevel] = []
    for lv in asks_list:
        try:
            price = Decimal(str(lv.get("price")))
            size = Decimal(str(lv.get("size")))
        except Exception:
            continue
        if price > 0 and size > 0:
            asks.append(AskLevel(price=price, size=size))
    asks.sort(key=lambda lv: lv.price)

    bids_raw = row.get("bids_json") or "[]"
    try:
        bids_list = json.loads(bids_raw) if isinstance(bids_raw, str) else bids_raw
    except json.JSONDecodeError:
        bids_list = []
    bids: list[BidLevel] = []
    for lv in bids_list or []:
        try:
            price = Decimal(str(lv.get("price")))
            size = Decimal(str(lv.get("size")))
        except Exception:
            continue
        if price > 0 and size > 0:
            bids.append(BidLevel(price=price, size=size))
    bids.sort(key=lambda lv: lv.price, reverse=True)

    best_ask = asks[0].price if asks else _dec(row.get("best_ask"))
    best_bid_raw = row.get("best_bid")
    try:
        best_bid = Decimal(str(best_bid_raw)) if best_bid_raw not in (None, "") else None
    except Exception:
        best_bid = None
    if best_bid is None and bids:
        best_bid = bids[0].price

    return OutcomeBook(
        outcome_id=str(outcome_id or row.get("outcome_id")),
        token_id=row.get("token_id") or None,
        asks=asks,
        best_ask=best_ask,
        fetched_at=_parse_fetched_at(row.get("fetched_at")),
        source_ts=str(row.get("source_ts")) if row.get("source_ts") else None,
        book_hash=row.get("book_hash") or None,
        snapshot_kind=row.get("snapshot_kind") or None,
        best_bid=best_bid,
        bids=bids,
    )


def find_synchronized_full_snapshots(
    conn: sqlite3.Connection,
    outcome_ids: list[str],
    *,
    event_id: str,
) -> dict | None:
    """Ищет последний момент, когда все исходы имеют полный снимок (kind='full').

    Возвращает dict с keys fetched_at, books (outcome_id -> OutcomeBook),
    oppure None, если общий момент не найден.
    """
    q = (
        "SELECT fetched_at, outcome_id FROM market_snapshots "
        "WHERE event_id=? AND side='YES' AND snapshot_kind='full' "
        "AND outcome_id IN ({placeholders}) "
        "GROUP BY fetched_at HAVING COUNT(DISTINCT outcome_id)={n} "
        "ORDER BY fetched_at DESC LIMIT 1"
    ).format(placeholders=",".join("?" * len(outcome_ids)), n=len(outcome_ids))
    row = conn.execute(q, (event_id, *outcome_ids)).fetchone()
    if not row:
        return None
    fetched_at = row["fetched_at"]
    books: dict[str, OutcomeBook] = {}
    for oid in outcome_ids:
        snap = conn.execute(
            "SELECT * FROM market_snapshots WHERE event_id=? AND outcome_id=? AND side='YES' "
            "AND snapshot_kind='full' AND fetched_at=?",
            (event_id, oid, fetched_at),
        ).fetchone()
        if snap is None:
            return None
        books[oid] = book_from_snapshot(dict(snap), outcome_id=oid)
    return {"fetched_at": fetched_at, "books": books}


def load_real_scan(
    conn: sqlite3.Connection,
    event_id: str,
    *,
    sizes=(5, 10, 100),
) -> dict:
    """Загружает событие из реальной базы и возвращает скан.

    Все правила/снимки — только чтение. Сканирование — честное: если
    синхронного полного снимка нет, возвращается None с причиной.
    """
    ev = load_event(conn, event_id)
    if ev is None:
        return {"error": f"event not found: {event_id}"}

    profile = load_profile(conn, ev["profile_id"], ev["profile_version"]) if ev["profile_id"] else None
    rules_status = (profile or {}).get("status")

    specs = [spec_from_row(o) for o in ev["outcomes"]]
    specs.sort(key=lambda s: s.sort_order)
    outcome_ids = [s.outcome_id for s in specs]

    sync = find_synchronized_full_snapshots(conn, outcome_ids, event_id=event_id)
    synchronized = bool(sync)
    if synchronized:
        books = sync["books"]
        fetched_at = sync["fetched_at"]
    else:
        # Нет синхронного полного снимка: ищем последний полный снимок каждого
        # исхода отдельно, честно отмечая несинхронность.
        books = {}
        per_outcome_latest = {}
        for oid in outcome_ids:
            row = conn.execute(
                "SELECT * FROM market_snapshots WHERE event_id=? AND outcome_id=? AND side='YES' "
                "AND snapshot_kind='full' ORDER BY fetched_at DESC LIMIT 1",
                (event_id, oid),
            ).fetchone()
            if row is None:
                continue
            books[oid] = book_from_snapshot(dict(row), outcome_id=oid)
            per_outcome_latest[oid] = row["fetched_at"]
        fetched_at = None

    precision = int(profile.get("precision") or 0) if profile else 0

    result = scan_set(
        specs, books, sizes,
        rules_status=rules_status,
        precision=precision,
    )
    result["event"] = ev
    result["profile"] = profile
    result["fetched_at"] = fetched_at
    result["synchronized"] = synchronized
    result["rules_status"] = rules_status

    # Информативно: расхождения профиля и события (профиль устарел, его исходы и
    # события не совпадают — матрица проверяется по исходам самого события).
    warnings = list(result["validation"].warnings)
    if profile:
        try:
            prof_json = json.loads(profile.get("profile_json") or "{}")
            prof_ids = [o.get("outcome_id") for o in prof_json.get("outcomes", [])]
            ev_ids = [s.outcome_id for s in specs]
            if set(prof_ids) != set(ev_ids):
                warnings.append(
                    f"profile outcomes {prof_ids} differ from event outcomes {ev_ids} "
                    "(stale profile)"
                )
        except Exception:
            pass
    result["validation"].warnings = warnings

    # Сценарий задержки: стоимость на соседних синхронных снимках.
    try:
        result["latency"] = latency_scenarios(conn, event_id, specs, sizes)
    except Exception:
        result["latency"] = []

    # Профиль задержки: исполнение шагов через заданные интервалы после решения.
    try:
        result["latency_profile"] = latency_profile(conn, event_id, specs, sizes)
    except Exception:
        result["latency_profile"] = []

    return result
