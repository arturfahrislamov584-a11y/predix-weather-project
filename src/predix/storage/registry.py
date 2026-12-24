from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from ..audit.http import RawResponse
from ..audit.polymarket import outcome_winner
from ..audit.ranges import parse_range_label, parse_range_label_with_unit
from ..domain.models import ResolutionProfile, Station

TABLES = [
    "stations",
    "resolution_profiles",
    "events",
    "outcomes",
    "settlements",
    "raw_objects",
    "forecast_runs",
    "forecast_values",
    "observations",
    "experiments",
    "market_snapshots",
    "market_price_points",
    "market_trades",
    "daily_actuals",
    "job_runs",
    "decisions",
    "paper_orders",
    "paper_fills",
    "ledger",
    "weather_series",
    "job_alerts",
    "order_settlements",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Registry:
    """Локальный реестр этапа 1: станции, профили, события, итоги, сырые объекты,
    прогнозные выпуски, наблюдения и журнал экспериментов.

    Повторная запись с тем же ключом и содержимым не создаёт дубликат; исправление
    наблюдения создаёт новую ревизию; время первого получения не перезаписывается.
    """

    def __init__(
        self,
        db_path: str | Path = "data/predix.db",
        migrations_dir: str | Path = "migrations/sqlite",
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.migrations_dir = Path(migrations_dir)
        # timeout: несколько заданий теневого режима могут писать в один файл
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 30000")
        self._migrate()

    # --- lifecycle ---------------------------------------------------------
    def _migrate(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        applied = {row["version"] for row in self.conn.execute("SELECT version FROM schema_migrations")}
        if not self.migrations_dir.exists():
            raise FileNotFoundError(f"migrations directory not found: {self.migrations_dir}")
        for path in sorted(self.migrations_dir.glob("*.sql")):
            if path.name in applied:
                continue
            self.conn.executescript(path.read_text(encoding="utf-8"))
            self.conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (path.name, utc_now()),
            )
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Registry":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def counts(self) -> dict[str, int]:
        return {
            table: self.conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
            for table in TABLES
        }

    # --- reference data ----------------------------------------------------
    def upsert_station(self, station: Station) -> None:
        now = utc_now()
        self.conn.execute(
            """
            INSERT INTO stations(station_id, name, latitude, longitude, elevation_m, timezone,
                                 active_from, active_to, external_ids_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(station_id) DO UPDATE SET
                name=excluded.name, latitude=excluded.latitude, longitude=excluded.longitude,
                elevation_m=excluded.elevation_m, timezone=excluded.timezone,
                active_from=excluded.active_from, active_to=excluded.active_to,
                external_ids_json=excluded.external_ids_json, updated_at=excluded.updated_at
            """,
            (
                station.station_id,
                station.name,
                station.latitude,
                station.longitude,
                station.elevation_m,
                station.timezone,
                station.active_from.isoformat() if station.active_from else None,
                station.active_to.isoformat() if station.active_to else None,
                json.dumps(station.external_ids, ensure_ascii=False, sort_keys=True),
                now,
                now,
            ),
        )
        self.conn.commit()

    def upsert_profile(self, profile: ResolutionProfile) -> bool:
        """Вставляет новую версию профиля. Изменение существующей версии запрещено."""
        existing = self.conn.execute(
            "SELECT profile_json FROM resolution_profiles WHERE profile_id=? AND version=?",
            (profile.profile_id, profile.version),
        ).fetchone()
        payload = profile.model_dump_json()
        if existing:
            if existing["profile_json"] != payload:
                raise ValueError(
                    f"profile {profile.profile_id} v{profile.version} already exists with different "
                    "content: bump version instead of editing"
                )
            return False
        now = utc_now()
        self.conn.execute(
            """
            INSERT INTO resolution_profiles(profile_id, version, station_id, product, unit, precision,
                rounding, aggregation, day_boundary, status, label_validation, rules_url, rules_text,
                rules_text_sha256, verified_by, effective_from, effective_to, profile_json,
                created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile.profile_id,
                profile.version,
                profile.station_id,
                profile.product,
                profile.unit,
                profile.precision,
                profile.rounding,
                profile.aggregation,
                profile.day_boundary,
                profile.status.value,
                profile.label_validation.value,
                profile.rules_url,
                profile.rules_text,
                profile.rules_text_sha256,
                profile.verified_by,
                profile.effective_from.isoformat() if profile.effective_from else None,
                profile.effective_to.isoformat() if profile.effective_to else None,
                payload,
                now,
                now,
            ),
        )
        self.conn.commit()
        return True

    # --- raw objects -------------------------------------------------------
    def register_raw(self, resp: RawResponse, *, source: str, product: str) -> str:
        self.conn.execute(
            """
            INSERT INTO raw_objects(sha256, source, product, url, status, fetched_at, content_type,
                                    bytes, uri, registered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sha256) DO NOTHING
            """,
            (
                resp.sha256,
                source,
                product,
                resp.url,
                resp.status,
                resp.fetched_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                resp.content_type,
                len(resp.body),
                str(resp.path) if resp.path else None,
                utc_now(),
            ),
        )
        self.conn.commit()
        return resp.sha256

    # --- events / outcomes / settlements ------------------------------------
    def upsert_event(
        self,
        event: dict,
        *,
        station_id: str,
        profile_id: str,
        profile_version: int,
        raw_sha256: str | None = None,
    ) -> tuple[str, str]:
        """Возвращает (event_key, 'inserted'|'updated'|'unchanged')."""
        venue = "polymarket"
        venue_event_id = str(event["event_id"])
        event_key = f"{venue}:{venue_event_id}"
        description = event.get("description") or ""
        rules_hash = hashlib.sha256(description.encode("utf-8")).hexdigest()[:16]
        markets = event.get("markets", [])
        values = {
            "series_id": str(event.get("series_id") or "") or None,
            "series_slug": event.get("series_slug"),
            "slug": event.get("slug"),
            "title": event.get("title"),
            "start_at": event.get("start_date"),
            "end_at": event.get("end_date"),
            "closed": 1 if event.get("closed") else 0,
            "closed_time": event.get("closed_time"),
            "rules_hash": rules_hash,
            "description": description,
            "outcomes_count": len(markets),
            "raw_sha256": raw_sha256,
        }
        now = utc_now()
        existing = self.conn.execute(
            "SELECT * FROM events WHERE event_id=?", (event_key,)
        ).fetchone()
        if existing is None:
            self.conn.execute(
                """
                INSERT INTO events(event_id, venue, venue_event_id, series_id, series_slug, slug, title,
                    station_id, profile_id, profile_version, start_at, end_at, closed, closed_time,
                    rules_hash, description, outcomes_count, first_seen_at, updated_at, raw_sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_key, venue, venue_event_id, values["series_id"], values["series_slug"],
                    values["slug"], values["title"], station_id, profile_id, profile_version,
                    values["start_at"], values["end_at"], values["closed"], values["closed_time"],
                    rules_hash, description, len(markets), now, now, raw_sha256,
                ),
            )
            self.conn.commit()
            return event_key, "inserted"

        watched = ["series_slug", "slug", "title", "start_at", "end_at", "closed", "closed_time",
                   "rules_hash", "description", "outcomes_count", "raw_sha256"]
        changed = any(existing[col] != values[col] for col in watched)
        if not changed:
            return event_key, "unchanged"

        self.conn.execute(
            """
            UPDATE events SET series_id=?, series_slug=?, slug=?, title=?, start_at=?, end_at=?,
                closed=?, closed_time=?, rules_hash=?, description=?, outcomes_count=?,
                updated_at=?, raw_sha256=?
            WHERE event_id=?
            """,
            (
                values["series_id"], values["series_slug"], values["slug"], values["title"],
                values["start_at"], values["end_at"], values["closed"], values["closed_time"],
                rules_hash, description, len(markets), now, raw_sha256, event_key,
            ),
        )
        self.conn.commit()
        return event_key, "updated"

    def upsert_outcomes(self, event_key: str, markets: list[dict]) -> int:
        now = utc_now()
        count = 0
        for idx, m in enumerate(markets):
            parsed = parse_range_label_with_unit(m.get("label"))
            lower = parsed[0] if parsed else None
            upper = parsed[1] if parsed else None
            unit = parsed[2] if parsed else (m.get("unit") or "F")
            exact = parsed[3] if parsed else False
            self.conn.execute(
                """
                INSERT INTO outcomes(event_id, outcome_id, label, question, lower, upper,
                    lower_inclusive, upper_inclusive, unit, sort_order, market_id, condition_id,
                    token_yes, token_no, tick_size, min_order_size, volume, neg_risk, fees_enabled,
                    fee_rate, fee_taker_only, accepting_orders, closed, winner, resolution_source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id, outcome_id) DO UPDATE SET
                    label=excluded.label, question=excluded.question, lower=excluded.lower,
                    upper=excluded.upper, lower_inclusive=excluded.lower_inclusive,
                    upper_inclusive=excluded.upper_inclusive, unit=excluded.unit, sort_order=excluded.sort_order,
                    market_id=excluded.market_id, condition_id=excluded.condition_id,
                    token_yes=excluded.token_yes, token_no=excluded.token_no,
                    tick_size=excluded.tick_size, min_order_size=excluded.min_order_size,
                    volume=excluded.volume, neg_risk=excluded.neg_risk, fees_enabled=excluded.fees_enabled,
                    fee_rate=excluded.fee_rate, fee_taker_only=excluded.fee_taker_only,
                    accepting_orders=excluded.accepting_orders, closed=excluded.closed,
                    winner=excluded.winner, resolution_source=excluded.resolution_source,
                    updated_at=excluded.updated_at
                """,
                (
                    event_key,
                    str(m.get("market_id")),
                    m.get("label") or "",
                    m.get("question"),
                    str(lower) if lower is not None else None,
                    str(upper) if upper is not None else None,
                    1 if lower is not None else 0,
                    0 if (exact or upper is None) else 1,
                    unit,
                    idx + 1,
                    str(m.get("market_id")),
                    m.get("condition_id"),
                    m.get("token_yes"),
                    m.get("token_no"),
                    str(m["tick_size"]) if m.get("tick_size") is not None else None,
                    str(m["min_order_size"]) if m.get("min_order_size") is not None else None,
                    str(m["volume"]) if m.get("volume") is not None else None,
                    1 if m.get("neg_risk") else 0,
                    1 if m.get("fees_enabled") else 0,
                    str(m["fee_rate"]) if m.get("fee_rate") is not None else None,
                    (1 if m.get("fee_taker_only") else 0) if m.get("fee_taker_only") is not None else None,
                    1 if m.get("accepting_orders") else 0,
                    1 if m.get("closed") else 0,
                    m.get("winner"),
                    m.get("resolution_source"),
                    now,
                ),
            )
            count += 1
        self.conn.commit()
        return count

    def upsert_settlement(self, event_key: str, markets: list[dict], *, closed: bool) -> int:
        """Записать первый снимок итога события (не перезаписывает полученное ранее)."""
        winners = [m for m in markets if m.get("winner") == "YES"]
        if len(winners) == 1:
            status, winner_id, reason = "RESOLVED", str(winners[0].get("market_id")), None
        elif closed:
            status, winner_id = "AMBIGUOUS", None
            reason = f"winners={len(winners)} in outcomePrices"
        else:
            status, winner_id, reason = "PENDING", None, None
        cur = self.conn.execute(
            """
            INSERT INTO settlements(event_id, version, status, official_winner_outcome_id, source,
                                    received_at, discrepancy_reason)
            VALUES (?, 1, ?, ?, 'polymarket_outcomePrices', ?, ?)
            ON CONFLICT(event_id, version) DO NOTHING
            """,
            (event_key, status, winner_id, utc_now(), reason),
        )
        self.conn.commit()
        return cur.rowcount

    # --- forecasts ---------------------------------------------------------
    def upsert_forecast_run(
        self,
        *,
        source: str,
        model: str,
        run_time: str,
        product: str,
        latitude: float,
        longitude: float,
        raw_sha256: str | None,
        values_count: int,
        location_key: str | None = None,
    ) -> None:
        now = utc_now()
        loc = location_key or f"{latitude},{longitude}"
        self.conn.execute(
            """
            INSERT INTO forecast_runs(source, model, location_key, run_time, product, latitude, longitude,
                first_seen_at, ingested_at, raw_sha256, values_count, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'INGESTED')
            ON CONFLICT(source, model, location_key, run_time, product) DO UPDATE SET
                ingested_at=excluded.ingested_at, raw_sha256=excluded.raw_sha256,
                values_count=excluded.values_count
            """,
            (source, model, loc, run_time, product, latitude, longitude, now, now, raw_sha256, values_count),
        )
        self.conn.commit()

    def insert_forecast_values(
        self,
        *,
        source: str,
        model: str,
        run_time: str,
        point: str,
        variable: str,
        unit: str,
        values: list[dict],
        raw_sha256: str | None,
    ) -> int:
        """values: [{valid_time, value, horizon_hours}]. Возвращает число новых строк."""
        now = utc_now()
        new = 0
        for v in values:
            cur = self.conn.execute(
                """
                INSERT INTO forecast_values(source, model, run_time, valid_time, point, variable,
                    value, unit, horizon_hours, ingested_at, raw_sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, model, run_time, point, variable, valid_time) DO NOTHING
                """,
                (
                    source, model, run_time, v["valid_time"], point, variable,
                    str(v["value"]), unit, v.get("horizon_hours"), now, raw_sha256,
                ),
            )
            new += cur.rowcount
        self.conn.commit()
        return new

    # --- observations ------------------------------------------------------
    def upsert_observation(
        self,
        *,
        station_id: str,
        source: str,
        observed_at: str,
        variable: str,
        value: str,
        unit: str,
        raw_sha256: str | None = None,
        preliminary: bool = False,
    ) -> str:
        """Возвращает 'new' | 'unchanged' | 'revised'.

        Исправление значения создаёт новую ревизию; first_seen_at прежней ревизии
        сохраняется.
        """
        latest = self.conn.execute(
            """
            SELECT revision, value FROM observations
            WHERE station_id=? AND source=? AND observed_at=? AND variable=?
            ORDER BY revision DESC LIMIT 1
            """,
            (station_id, source, observed_at, variable),
        ).fetchone()
        now = utc_now()
        if latest is None:
            self.conn.execute(
                """
                INSERT INTO observations(station_id, source, observed_at, variable, revision,
                    value, unit, preliminary, first_seen_at, ingested_at, raw_sha256)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                """,
                (station_id, source, observed_at, variable, value, unit,
                 1 if preliminary else 0, now, now, raw_sha256),
            )
            self.conn.commit()
            return "new"
        if latest["value"] == value:
            return "unchanged"
        self.conn.execute(
            """
            INSERT INTO observations(station_id, source, observed_at, variable, revision,
                value, unit, preliminary, first_seen_at, ingested_at, raw_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (station_id, source, observed_at, variable, latest["revision"] + 1, value, unit,
             1 if preliminary else 0, now, now, raw_sha256),
        )
        self.conn.commit()
        return "revised"

    # --- experiments -------------------------------------------------------
    def add_experiment(self, record: dict) -> str:
        self.conn.execute(
            """
            INSERT INTO experiments(experiment_id, created_at, hypothesis, primary_metric,
                baseline_model, period, stations, horizons, data_versions, features, params_json,
                seed, success_criterion, viewed_periods, variants_viewed, metrics_json, errors,
                decision, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["experiment_id"],
                record.get("created_at") or utc_now(),
                record["hypothesis"],
                record.get("primary_metric"),
                record.get("baseline_model"),
                record.get("period"),
                record.get("stations"),
                record.get("horizons"),
                record.get("data_versions"),
                record.get("features"),
                record.get("params_json"),
                record.get("seed"),
                record.get("success_criterion"),
                record.get("viewed_periods"),
                record.get("variants_viewed"),
                record.get("metrics_json"),
                record.get("errors"),
                record.get("decision"),
                record.get("notes"),
            ),
        )
        self.conn.commit()
        return record["experiment_id"]

    def next_experiment_id(self) -> str:
        n = self.conn.execute("SELECT COUNT(*) AS c FROM experiments").fetchone()["c"] + 1
        return f"exp-{n:04d}"

    def list_experiments(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM experiments ORDER BY experiment_id").fetchall()
        return [dict(r) for r in rows]

    # --- market data -------------------------------------------------------
    def upsert_market_snapshot(
        self, *, event_id: str, outcome_id: str, token_id: str, side: str,
        book: dict, fetched_at: str, snapshot_kind: str = "full",
    ) -> int:
        bids = [{"price": str(lv["price"]), "size": str(lv["size"])} for lv in book.get("bids", [])]
        asks = [{"price": str(lv["price"]), "size": str(lv["size"])} for lv in book.get("asks", [])]
        cur = self.conn.execute(
            """
            INSERT INTO market_snapshots(event_id, outcome_id, token_id, side, fetched_at, source_ts,
                book_hash, best_bid, best_ask, bids_json, asks_json, snapshot_kind)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id, token_id, fetched_at) DO NOTHING
            """,
            (
                event_id, outcome_id, token_id, side, fetched_at,
                str(book["timestamp"]) if book.get("timestamp") else None,
                book.get("hash"),
                str(book["best_bid"]) if book.get("best_bid") is not None else None,
                str(book["best_ask"]) if book.get("best_ask") is not None else None,
                json.dumps(bids, ensure_ascii=False),
                json.dumps(asks, ensure_ascii=False),
                snapshot_kind,
            ),
        )
        self.conn.commit()
        return cur.rowcount

    def upsert_price_point(
        self, *, token_id: str, event_id: str | None, outcome_id: str | None, as_of: str,
        ts: int | None, price: str, resolution_seconds: int | None, fetched_at: str,
        raw_sha256: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO market_price_points(token_id, event_id, outcome_id, as_of, ts, price,
                resolution_seconds, fetched_at, raw_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(token_id, as_of) DO NOTHING
            """,
            (token_id, event_id, outcome_id, as_of, ts, str(price), resolution_seconds, fetched_at, raw_sha256),
        )
        self.conn.commit()
        return cur.rowcount

    def insert_trades(self, trades: list[dict], *, event_id: str | None = None) -> int:
        new = 0
        now = utc_now()
        for t in trades:
            key_src = "|".join(
                str(t.get(k, ""))
                for k in ("condition_id", "token_id", "timestamp", "proxy_wallet", "side", "size", "price")
            )
            trade_key = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:32]
            cur = self.conn.execute(
                """
                INSERT INTO market_trades(trade_key, event_id, condition_id, token_id, side, size,
                    price, traded_at_ts, wallet, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_key) DO NOTHING
                """,
                (
                    trade_key, event_id, t.get("condition_id"), t.get("token_id"), t.get("side"),
                    str(t.get("size")), str(t.get("price")), t.get("timestamp"),
                    t.get("proxy_wallet"), now,
                ),
            )
            new += cur.rowcount
        self.conn.commit()
        return new

    # --- daily actuals -----------------------------------------------------
    def upsert_daily_actual(
        self, *, station_id: str, date: str, tmax_f, n_values: int | None,
        max_time_local: str | None, source: str, raw_sha256: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO daily_actuals(station_id, date, tmax_f, n_values, max_time_local, source,
                first_seen_at, raw_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(station_id, date) DO NOTHING
            """,
            (station_id, date, str(tmax_f), n_values, max_time_local, source, utc_now(), raw_sha256),
        )
        self.conn.commit()
        return cur.rowcount

    # --- observations (batch) ----------------------------------------------
    def bulk_upsert_observations(self, rows: list[dict]) -> dict:
        """Пакетная запись наблюдений в одной транзакции; правила ревизий те же."""
        counts = {"new": 0, "unchanged": 0, "revised": 0}
        now = utc_now()
        with self.conn:
            for r in rows:
                latest = self.conn.execute(
                    """
                    SELECT revision, value FROM observations
                    WHERE station_id=? AND source=? AND observed_at=? AND variable=?
                    ORDER BY revision DESC LIMIT 1
                    """,
                    (r["station_id"], r["source"], r["observed_at"], r["variable"]),
                ).fetchone()
                if latest is None:
                    self.conn.execute(
                        """
                        INSERT INTO observations(station_id, source, observed_at, variable, revision,
                            value, unit, preliminary, first_seen_at, ingested_at, raw_sha256)
                        VALUES (?, ?, ?, ?, 1, ?, ?, 0, ?, ?, ?)
                        """,
                        (r["station_id"], r["source"], r["observed_at"], r["variable"],
                         str(r["value"]), r["unit"], now, now, r.get("raw_sha256")),
                    )
                    counts["new"] += 1
                elif latest["value"] == str(r["value"]):
                    counts["unchanged"] += 1
                else:
                    self.conn.execute(
                        """
                        INSERT INTO observations(station_id, source, observed_at, variable, revision,
                            value, unit, preliminary, first_seen_at, ingested_at, raw_sha256)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                        """,
                        (r["station_id"], r["source"], r["observed_at"], r["variable"],
                         latest["revision"] + 1, str(r["value"]), r["unit"], now, now, r.get("raw_sha256")),
                    )
                    counts["revised"] += 1
        return counts

    # --- forecast lookup ---------------------------------------------------
    def has_forecast_run(
        self, *, source: str, model: str, run_time: str, product: str,
        location_key: str | None = None,
    ) -> bool:
        if location_key is None:
            row = self.conn.execute(
                "SELECT 1 FROM forecast_runs WHERE source=? AND model=? AND run_time=? AND product=? LIMIT 1",
                (source, model, run_time, product),
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT 1 FROM forecast_runs WHERE source=? AND model=? AND run_time=? AND product=? "
                "AND location_key=? LIMIT 1",
                (source, model, run_time, product, location_key),
            ).fetchone()
        return row is not None

    # --- weather series registry -------------------------------------------
    def upsert_weather_series(self, rows: list[dict]) -> int:
        n = 0
        for r in rows:
            self.conn.execute(
                """
                INSERT INTO weather_series(series_id, slug, title, kind, city, station_id, profile_id,
                    active, recurrence, volume24hr_seen, checked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_id) DO UPDATE SET
                    slug=excluded.slug, title=excluded.title, kind=excluded.kind, city=excluded.city,
                    station_id=COALESCE(excluded.station_id, weather_series.station_id),
                    profile_id=COALESCE(excluded.profile_id, weather_series.profile_id),
                    active=excluded.active, recurrence=excluded.recurrence,
                    volume24hr_seen=excluded.volume24hr_seen, checked_at=excluded.checked_at
                """,
                (
                    str(r["series_id"]), r["slug"], r.get("title"), r["kind"], r.get("city"),
                    r.get("station_id"), r.get("profile_id"), r.get("active"),
                    r.get("recurrence"), r.get("volume24hr"), r.get("checked_at"),
                ),
            )
            n += 1
        self.conn.commit()
        return n

    def list_weather_series(self, kind: str | None = None) -> list[dict]:
        if kind:
            rows = self.conn.execute(
                "SELECT * FROM weather_series WHERE kind=? ORDER BY volume24hr_seen DESC", (kind,)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM weather_series ORDER BY kind, volume24hr_seen DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # --- job runs ----------------------------------------------------------
    def get_job_run(self, job_name: str, run_key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM job_runs WHERE job_name=? AND run_key=?", (job_name, run_key)
        ).fetchone()
        return dict(row) if row else None

    def start_job(self, job_name: str, run_key: str) -> None:
        self.conn.execute(
            """
            INSERT INTO job_runs(job_name, run_key, started_at, status)
            VALUES (?, ?, ?, 'RUNNING')
            ON CONFLICT(job_name, run_key) DO UPDATE SET
                started_at=excluded.started_at, finished_at=NULL, status='RUNNING',
                counters_json=NULL, error=NULL
            """,
            (job_name, run_key, utc_now()),
        )
        self.conn.commit()

    def finish_job(
        self, job_name: str, run_key: str, status: str,
        counters: dict | None = None, error: str | None = None,
    ) -> None:
        self.conn.execute(
            """
            UPDATE job_runs SET finished_at=?, status=?, counters_json=?, error=?
            WHERE job_name=? AND run_key=?
            """,
            (
                utc_now(), status,
                json.dumps(counters, ensure_ascii=False, default=str) if counters is not None else None,
                error, job_name, run_key,
            ),
        )
        self.conn.commit()

    # --- shadow mode: журналы и алерты -------------------------------------
    def list_job_runs(self, job_name: str | None = None, limit: int = 20) -> list[dict]:
        if job_name:
            rows = self.conn.execute(
                "SELECT * FROM job_runs WHERE job_name=? ORDER BY started_at DESC LIMIT ?",
                (job_name, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM job_runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def last_successful_job(self, job_name: str) -> dict | None:
        """Последний успешный запуск задания (по времени окончания)."""
        row = self.conn.execute(
            """
            SELECT * FROM job_runs WHERE job_name=? AND status='success'
            ORDER BY COALESCE(finished_at, started_at) DESC LIMIT 1
            """,
            (job_name,),
        ).fetchone()
        return dict(row) if row else None

    def record_job_alert(
        self, job_name: str, kind: str, message: str, details: dict | None = None
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO job_alerts(created_at, job_name, kind, message, details_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                utc_now(), job_name, kind, message,
                json.dumps(details, ensure_ascii=False, default=str) if details is not None else None,
            ),
        )
        self.conn.commit()
        return cur.lastrowid

    def list_job_alerts(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM job_alerts ORDER BY alert_id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def has_alert_since(self, job_name: str, kind: str, since: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM job_alerts WHERE job_name=? AND kind=? AND created_at>=? LIMIT 1",
            (job_name, kind, since),
        ).fetchone()
        return row is not None

    # --- decisions / paper trading -----------------------------------------
    def latest_market_snapshots(self, event_id: str, side: str = "YES", *, as_of: str | None = None) -> list[dict]:
        """Последние снимки книг всех диапазонов события для стороны YES или NO (один fetched_at)."""
        row = self.conn.execute(
            "SELECT MAX(fetched_at) AS ts FROM market_snapshots WHERE event_id=? AND side=? "
            "AND (? IS NULL OR fetched_at<=?)",
            (event_id, side, as_of, as_of),
        ).fetchone()
        if not row or not row["ts"]:
            return []
        rows = self.conn.execute(
            """
            SELECT outcome_id, token_id, fetched_at, source_ts, best_bid, best_ask,
                   bids_json, asks_json
            FROM market_snapshots
            WHERE event_id=? AND side=? AND fetched_at=?
            """,
            (event_id, side, row["ts"]),
        ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "outcome_id": r["outcome_id"],
                    "token_id": r["token_id"],
                    "fetched_at": r["fetched_at"],
                    "source_ts": r["source_ts"],
                    "best_bid": r["best_bid"],
                    "best_ask": r["best_ask"],
                    "bids": json.loads(r["bids_json"] or "[]"),
                    "asks": json.loads(r["asks_json"] or "[]"),
                }
            )
        return out

    def get_decision(self, decision_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM decisions WHERE decision_id=?", (decision_id,)
        ).fetchone()
        return dict(row) if row else None

    def save_decision(self, record: dict) -> bool:
        """Неизменяемое решение: повтор с тем же ключом не перезаписывает запись."""
        cur = self.conn.execute(
            """
            INSERT INTO decisions(decision_id, event_id, decision_at, created_at, strategy_id,
                status, reasons_json, requested_size, best_outcome_id, edge, ev, worst_loss,
                inputs_json, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(decision_id) DO NOTHING
            """,
            (
                record["decision_id"], record["event_id"], record["decision_at"],
                record.get("created_at") or utc_now(), record["strategy_id"], record["status"],
                record.get("reasons_json"), record.get("requested_size"),
                record.get("best_outcome_id"), record.get("edge"), record.get("ev"),
                record.get("worst_loss"), record.get("inputs_json"), record.get("payload_json"),
            ),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def save_paper_order(self, order: dict, fills: list[dict]) -> None:
        self.conn.execute(
            """
            INSERT INTO paper_orders(order_id, decision_id, event_id, outcome_id, side,
                requested_size, limit_price, status, filled, cost, fee, total_cost, vwap, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_id) DO NOTHING
            """,
            (
                order["order_id"], order["decision_id"], order["event_id"], order["outcome_id"],
                order.get("side", "YES"), int(order["requested_size"]), order.get("limit_price"),
                order["status"], int(order["filled"]), str(order.get("cost")),
                str(order.get("fee")), str(order.get("total_cost")), str(order.get("vwap")),
                order.get("created_at") or utc_now(),
            ),
        )
        for i, fill in enumerate(fills):
            self.conn.execute(
                """
                INSERT INTO paper_fills(order_id, level, price, size)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(order_id, level) DO NOTHING
                """,
                (order["order_id"], i, str(fill["price"]), str(fill["size"])),
            )
        self.conn.commit()

    def ledger_balance(self) -> Decimal:
        row = self.conn.execute(
            "SELECT balance_after FROM ledger ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return Decimal(row["balance_after"]) if row else Decimal(0)

    def add_ledger_entry(
        self, entry_type: str, amount, *, order_id: str | None = None,
        event_id: str | None = None, note: str | None = None,
    ) -> Decimal:
        amount_dec = Decimal(str(amount))
        balance = self.ledger_balance() + amount_dec
        self.conn.execute(
            """
            INSERT INTO ledger(ts, entry_type, order_id, event_id, amount, balance_after, note)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (utc_now(), entry_type, order_id, event_id, str(amount_dec), str(balance), note),
        )
        self.conn.commit()
        return balance

    def list_decisions(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM decisions ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # --- simulator v2: идемпотентность ledger и расчёты заявок -------------
    def ledger_has_entry(self, entry_type: str, order_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM ledger WHERE entry_type=? AND order_id=? LIMIT 1",
            (entry_type, order_id),
        ).fetchone()
        return row is not None

    def last_ledger_entry_id(self, entry_type: str, order_id: str) -> int | None:
        row = self.conn.execute(
            "SELECT id FROM ledger WHERE entry_type=? AND order_id=? ORDER BY id DESC LIMIT 1",
            (entry_type, order_id),
        ).fetchone()
        return int(row["id"]) if row else None

    def list_paper_orders(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM paper_orders ORDER BY created_at, order_id"
        ).fetchall()
        return [dict(r) for r in rows]

    def upsert_order_settlement(self, record: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO order_settlements(order_id, event_id, status, winner_outcome_id, payout,
                pnl, ledger_entry_id, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_id) DO UPDATE SET
                status=excluded.status, winner_outcome_id=excluded.winner_outcome_id,
                payout=excluded.payout, pnl=excluded.pnl,
                ledger_entry_id=excluded.ledger_entry_id, note=excluded.note
            """,
            (
                record["order_id"], record["event_id"], record["status"],
                record.get("winner_outcome_id"), record.get("payout"), record.get("pnl"),
                record.get("ledger_entry_id"), record.get("note"), record.get("created_at"),
            ),
        )
        self.conn.commit()

    def get_order_settlement(self, order_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM order_settlements WHERE order_id=?", (order_id,)
        ).fetchone()
        return dict(row) if row else None
