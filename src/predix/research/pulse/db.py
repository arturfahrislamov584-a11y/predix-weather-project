"""Чтение исходных данных Market Pulse из реестра Vendix (только чтение, mode=ro).

Используется для реального прогона. Не создаёт и не меняет никаких файлов.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .core import SnapshotRow, ValidSnapshot, parse_utc, validate_snapshots, parse_price
from .execution import Trade


@dataclass(frozen=True)
class LoadedMarket:
    event_id: str
    outcome_id: str
    station_id: str | None
    event_end_at: datetime | None
    rows: list[SnapshotRow]
    outcomes: dict[str, list[ValidSnapshot]]  # все исходы события для контроля


def open_db(db_path: str | Path) -> sqlite3.Connection:
    """Открыть SQLite только для чтения через URI mode=ro."""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"БД не найдена: {path}")
    # Специальный URI, чтобы не создать пустую БД при ошибке пути
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def load_event(con: sqlite3.Connection, event_id: str) -> tuple[str | None, datetime | None]:
    cur = con.execute(
        "SELECT station_id, end_at FROM events WHERE event_id=?", (event_id,)
    ).fetchone()
    if cur is None:
        return None, None
    station_id = cur["station_id"] if isinstance(cur, sqlite3.Row) else cur[0]
    end_raw = cur["end_at"] if isinstance(cur, sqlite3.Row) else cur[1]
    return station_id, parse_utc(end_raw)


def list_events(con: sqlite3.Connection) -> list[tuple[str, int]]:
    """События с количеством YES-снимков, отсортированные по убыванию количества."""
    cur = con.execute(
        "SELECT m.event_id, COUNT(*) AS n FROM market_snapshots m "
        "WHERE m.side='YES' GROUP BY m.event_id ORDER BY n DESC"
    )
    return [(row["event_id"] if isinstance(row, sqlite3.Row) else row[0],
             row["n"] if isinstance(row, sqlite3.Row) else row[1]) for row in cur]


def list_outcomes(con: sqlite3.Connection, event_id: str) -> list[tuple[str, int]]:
    """Исходы события с количеством YES-снимков, отсортированные по убыванию."""
    cur = con.execute(
        "SELECT m.outcome_id, COUNT(*) AS n FROM market_snapshots m "
        "WHERE m.event_id=? AND m.side='YES' GROUP BY m.outcome_id ORDER BY n DESC",
        (event_id,),
    )
    return [(row["outcome_id"] if isinstance(row, sqlite3.Row) else row[0],
             row["n"] if isinstance(row, sqlite3.Row) else row[1]) for row in cur]


def pick_active_outcome(con: sqlite3.Connection, event_id: str, window_minutes: int = 15) -> str | None:
    """Выбор по умолчанию: исход с наибольшим максимальным |Δ| mid за окно.

    Эвристика «самый активный рынок события»: по числу снимков событие не
    судит о движениях, поэтому считаем максимальное абсолютное изменение середины
    спреда за окно между двумя соседними снимками каждого исхода. Документирована
    как дефолт выборки, а не как условие поиска эпизодов.
    """
    cur = con.execute(
        "SELECT m.outcome_id, m.fetched_at, m.best_bid, m.best_ask "
        "FROM market_snapshots m "
        "WHERE m.event_id=? AND m.side='YES' ORDER BY m.outcome_id, m.fetched_at",
        (event_id,),
    )
    by_outcome: dict[str, list] = {}
    for r in cur:
        d = dict(r) if isinstance(r, sqlite3.Row) else dict(zip(
            ["outcome_id", "fetched_at", "best_bid", "best_ask"], r
        ))
        bid = parse_price(d.get("best_bid"))
        ask = parse_price(d.get("best_ask"))
        ts = parse_utc(d.get("fetched_at"))
        if bid is None or ask is None or ts is None or bid > ask:
            continue
        by_outcome.setdefault(d["outcome_id"], []).append((ts, (bid + ask) / 2.0))
    best_oid = None
    best_move = -1.0
    for oid, series in by_outcome.items():
        for i in range(len(series)):
            for j in range(i):
                span = (series[i][0] - series[j][0]).total_seconds() / 60
                if 0 < span <= window_minutes:
                    move = abs(series[i][1] - series[j][1])
                    if move > best_move:
                        best_move = move
                        best_oid = oid
    return best_oid


def parse_book_levels(payload, side: str) -> tuple:
    """Разобрать bids_json/asks_json в кортеж уровней ((price, size), ...).

    side='bids' → по убыванию цены (лучшие первыми), side='asks' → по возрастанию.
    Некорректные/неположительные записи пропускаются; пустой ответ → ().
    """
    try:
        data = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
    except Exception:
        return ()
    if not isinstance(data, list):
        return ()
    levels: list[tuple[float, float]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        price = parse_price(item.get("price"))
        size = parse_price(item.get("size"))
        if price is None or size is None or price <= 0 or size <= 0:
            continue
        levels.append((price, size))
    if side == "bids":
        levels.sort(key=lambda x: -x[0])
    else:
        levels.sort(key=lambda x: x[0])
    return tuple(levels)


def _depth_from_json(payload) -> float:
    """Глубина уровня = сумма sizes. Неизвестный формат → 0 (честно: неизвестно)."""
    total = 0.0
    try:
        data = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
    except Exception:
        return 0.0
    if not isinstance(data, list):
        return 0.0
    for item in data:
        if isinstance(item, dict):
            size = parse_price(item.get("size"))
            if size is not None and size > 0:
                total += size
    return total


def load_outcome_fees(con: sqlite3.Connection, event_id: str, outcome_id: str) -> dict | None:
    """Параметры комиссии/шага цены исхода из таблицы outcomes (если записаны)."""
    cur = con.execute(
        "SELECT fees_enabled, fee_rate, fee_taker_only, min_order_size, tick_size "
        "FROM outcomes WHERE event_id=? AND outcome_id=?",
        (event_id, outcome_id),
    ).fetchone()
    if cur is None:
        return None
    d = dict(cur) if isinstance(cur, sqlite3.Row) else dict(zip(
        ["fees_enabled", "fee_rate", "fee_taker_only", "min_order_size", "tick_size"], cur
    ))
    enabled = bool(d.get("fees_enabled"))
    fee_rate = parse_price(d.get("fee_rate"))
    if fee_rate is not None and not (0.0 <= fee_rate <= 1.0):
        fee_rate = None
    return {
        "fees_enabled": enabled,
        "fee_rate": fee_rate if enabled else 0.0,
        "fee_taker_only": bool(d.get("fee_taker_only")),
        "min_order_size": parse_price(d.get("min_order_size")),
        "tick_size": parse_price(d.get("tick_size")),
    }


def load_trades(con: sqlite3.Connection, event_id: str, outcome_id: str, token_side: str = "YES") -> list[Trade]:
    """Сделки по токену исхода из market_trades (для модели лимитного ордера)."""
    cur = con.execute(
        "SELECT token_yes, token_no FROM outcomes WHERE event_id=? AND outcome_id=?",
        (event_id, outcome_id),
    ).fetchone()
    if cur is None:
        return []
    d = dict(cur) if isinstance(cur, sqlite3.Row) else {"token_yes": cur[0], "token_no": cur[1]}
    token = d.get("token_yes" if str(token_side).upper() == "YES" else "token_no")
    if not token:
        return []
    out: list[Trade] = []
    cur = con.execute(
        "SELECT traded_at_ts, side, price, size FROM market_trades "
        "WHERE event_id=? AND token_id=? ORDER BY traded_at_ts",
        (event_id, token),
    )
    for r in cur:
        d2 = dict(r) if isinstance(r, sqlite3.Row) else dict(zip(
            ["traded_at_ts", "side", "price", "size"], r
        ))
        try:
            ts = datetime.fromtimestamp(int(d2.get("traded_at_ts")), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        price = parse_price(d2.get("price"))
        size = parse_price(d2.get("size"))
        side = str(d2.get("side") or "").upper()
        if price is None or size is None or price <= 0 or size <= 0 or side not in ("BUY", "SELL"):
            continue
        out.append(Trade(ts=ts, side=side, price=price, size=size))
    return out


def load_outcome_rows(con: sqlite3.Connection, event_id: str, outcome_id: str) -> list[SnapshotRow]:
    """Сырые YES-снимки одного исхода (без остальных исходов события)."""
    cur = con.execute(
        "SELECT snapshot_id, fetched_at, best_bid, best_ask, bids_json, asks_json, snapshot_kind "
        "FROM market_snapshots "
        "WHERE event_id=? AND side='YES' AND outcome_id=? ORDER BY fetched_at, snapshot_id",
        (event_id, outcome_id),
    )
    rows: list[SnapshotRow] = []
    for r in cur:
        d = dict(r) if isinstance(r, sqlite3.Row) else dict(zip(
            ["snapshot_id", "fetched_at", "best_bid", "best_ask", "bids_json", "asks_json", "snapshot_kind"], r
        ))
        rows.append(SnapshotRow(
            snapshot_id=d.get("snapshot_id"),
            fetched_at=d.get("fetched_at"),
            best_bid=d.get("best_bid"),
            best_ask=d.get("best_ask"),
            bid_depth=_depth_from_json(d.get("bids_json")),
            ask_depth=_depth_from_json(d.get("asks_json")),
            kind=d.get("snapshot_kind"),
            bids=parse_book_levels(d.get("bids_json"), "bids"),
            asks=parse_book_levels(d.get("asks_json"), "asks"),
        ))
    return rows


def load_market(con: sqlite3.Connection, event_id: str, outcome_id: str) -> LoadedMarket:
    """Загрузить ряд снимков исхода + ряды всех исходов события для контроля."""
    station_id, event_end = load_event(con, event_id)
    rows: list[SnapshotRow] = []
    cur = con.execute(
        "SELECT snapshot_id, fetched_at, best_bid, best_ask, bids_json, asks_json, snapshot_kind "
        "FROM market_snapshots "
        "WHERE event_id=? AND side='YES' AND outcome_id=? ORDER BY fetched_at, snapshot_id",
        (event_id, outcome_id),
    )
    for r in cur:
        d = dict(r) if isinstance(r, sqlite3.Row) else dict(zip(
            ["snapshot_id", "fetched_at", "best_bid", "best_ask", "bids_json", "asks_json", "snapshot_kind"], r
        ))
        rows.append(SnapshotRow(
            snapshot_id=d.get("snapshot_id"),
            fetched_at=d.get("fetched_at"),
            best_bid=d.get("best_bid"),
            best_ask=d.get("best_ask"),
            bid_depth=_depth_from_json(d.get("bids_json")),
            ask_depth=_depth_from_json(d.get("asks_json")),
            kind=d.get("snapshot_kind"),
            bids=parse_book_levels(d.get("bids_json"), "bids"),
            asks=parse_book_levels(d.get("asks_json"), "asks"),
        ))

    outcomes: dict[str, list[ValidSnapshot]] = {}
    cur = con.execute(
        "SELECT outcome_id FROM market_snapshots WHERE event_id=? AND side='YES' GROUP BY outcome_id",
        (event_id,),
    )
    outcome_ids = [r[0] if not isinstance(r, sqlite3.Row) else r["outcome_id"] for r in cur]
    for oid in outcome_ids:
        cur2 = con.execute(
            "SELECT snapshot_id, fetched_at, best_bid, best_ask, bids_json, asks_json, snapshot_kind "
            "FROM market_snapshots "
            "WHERE event_id=? AND side='YES' AND outcome_id=? ORDER BY fetched_at, snapshot_id",
            (event_id, oid),
        )
        series: list[SnapshotRow] = []
        for r in cur2:
            d = dict(r) if isinstance(r, sqlite3.Row) else dict(zip(
                ["snapshot_id", "fetched_at", "best_bid", "best_ask", "bids_json", "asks_json", "snapshot_kind"], r
            ))
            series.append(SnapshotRow(
                snapshot_id=d.get("snapshot_id"),
                fetched_at=d.get("fetched_at"),
                best_bid=d.get("best_bid"),
                best_ask=d.get("best_ask"),
                bid_depth=_depth_from_json(d.get("bids_json")),
                ask_depth=_depth_from_json(d.get("asks_json")),
                kind=d.get("snapshot_kind"),
                bids=parse_book_levels(d.get("bids_json"), "bids"),
                asks=parse_book_levels(d.get("asks_json"), "asks"),
            ))
        valid, _ = validate_snapshots(series)
        outcomes[oid] = valid

    return LoadedMarket(
        event_id=event_id,
        outcome_id=outcome_id,
        station_id=station_id,
        event_end_at=event_end,
        rows=rows,
        outcomes=outcomes,
    )
