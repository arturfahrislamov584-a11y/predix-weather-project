from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from predix.audit.http import RawResponse
from predix.audit.polymarket import summarize_event
from predix.rules.loader import load_profile, load_station
from predix.storage.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "migrations" / "sqlite"
STATION = REPO_ROOT / "configs" / "stations" / "klga.yaml"
PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"


def make_registry(tmp_path: Path) -> Registry:
    return Registry(tmp_path / "predix.db", migrations_dir=MIGRATIONS)


def fake_event(description: str = "rules v1") -> dict:
    market = {
        "id": "m1",
        "slug": "m1-slug",
        "groupItemTitle": "58°F to 59°F",
        "question": "q",
        "conditionId": "0xabc",
        "clobTokenIds": json.dumps(["yes-token", "no-token"]),
        "volumeNum": 100.5,
        "liquidityNum": 50.0,
        "spread": 0.02,
        "bestBid": 0.3,
        "bestAsk": 0.32,
        "orderPriceMinTickSize": 0.001,
        "orderMinSize": 5,
        "feesEnabled": True,
        "feeSchedule": {"rate": 0.01, "takerOnly": True, "rebateRate": 0.25},
        "negRisk": True,
        "acceptingOrders": False,
        "closed": True,
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["1", "0"]',
        "resolutionSource": "https://example.test/rules",
        "umaEndDate": "2026-12-22T00:00:00Z",
    }
    return summarize_event(
        {
            "id": "100",
            "slug": "event-test",
            "title": "Will the highest temperature...",
            "startDate": "2026-12-20T07:00:00Z",
            "endDate": "2026-12-21T12:00:00Z",
            "closed": True,
            "closedTime": "2026-12-22T06:00:00Z",
            "description": description,
            "seriesSlug": "nyc-daily-weather",
            "markets": [market],
        }
    )


def test_migrations_and_profile_immutability(tmp_path: Path):
    reg = make_registry(tmp_path)
    station = load_station(STATION)
    profile = load_profile(PROFILE).profile
    reg.upsert_station(station)
    assert reg.upsert_profile(profile) is True
    assert reg.upsert_profile(profile) is False

    changed = profile.model_copy(update={"product": "other product"})
    with pytest.raises(ValueError):
        reg.upsert_profile(changed)
    assert reg.counts()["resolution_profiles"] == 1
    reg.close()


def test_event_idempotent_and_updated(tmp_path: Path):
    reg = make_registry(tmp_path)
    reg.upsert_station(load_station(STATION))
    profile = load_profile(PROFILE).profile
    reg.upsert_profile(profile)

    ev = fake_event()
    ev["series_id"] = "10005"
    kw = dict(station_id="KLGA", profile_id=profile.profile_id, profile_version=profile.version)

    key, action = reg.upsert_event(ev, **kw)
    assert action == "inserted"
    assert key == "polymarket:100"
    assert reg.upsert_outcomes(key, ev["markets"]) == 1
    assert reg.upsert_settlement(key, ev["markets"], closed=True) == 1
    first_seen = reg.conn.execute(
        "SELECT first_seen_at FROM events WHERE event_id=?", (key,)
    ).fetchone()[0]

    # повтор с тем же содержимым — без дубликатов
    assert reg.upsert_event(ev, **kw)[1] == "unchanged"
    assert reg.upsert_settlement(key, ev["markets"], closed=True) == 0
    assert reg.upsert_outcomes(key, ev["markets"]) == 1  # upsert, не новая строка
    assert reg.conn.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0] == 1

    # изменился текст правил — запись обновляется, first_seen сохраняется
    ev2 = fake_event(description="rules v2")
    ev2["series_id"] = "10005"
    assert reg.upsert_event(ev2, **kw)[1] == "updated"
    row = reg.conn.execute(
        "SELECT first_seen_at, rules_hash FROM events WHERE event_id=?", (key,)
    ).fetchone()
    assert row["first_seen_at"] == first_seen
    assert reg.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1

    out = reg.conn.execute(
        "SELECT lower, upper, winner, unit, sort_order FROM outcomes WHERE event_id=?", (key,)
    ).fetchone()
    assert (out["lower"], out["upper"], out["winner"], out["unit"]) == ("58", "59", "YES", "F")
    st = reg.conn.execute(
        "SELECT status, official_winner_outcome_id FROM settlements WHERE event_id=?", (key,)
    ).fetchone()
    assert (st["status"], st["official_winner_outcome_id"]) == ("RESOLVED", "m1")
    reg.close()


def test_observation_revisions(tmp_path: Path):
    reg = make_registry(tmp_path)
    kw = dict(
        station_id="KLGA",
        source="iem_asos",
        observed_at="2026-12-21T18:51:00Z",
        variable="temperature_2m",
        unit="F",
    )
    assert reg.upsert_observation(value="53.0", **kw) == "new"
    assert reg.upsert_observation(value="53.0", **kw) == "unchanged"
    assert reg.upsert_observation(value="53.5", **kw) == "revised"
    rows = reg.conn.execute(
        "SELECT revision, value FROM observations ORDER BY revision"
    ).fetchall()
    assert [(r["revision"], r["value"]) for r in rows] == [(1, "53.0"), (2, "53.5")]
    reg.close()


def test_forecast_values_idempotent(tmp_path: Path):
    reg = make_registry(tmp_path)
    kw_run = dict(
        source="open_meteo_single_runs",
        model="ecmwf_ifs",
        run_time="2026-12-21T00:00:00Z",
        product="hourly temperature_2m",
        latitude=40.7769,
        longitude=-73.874,
        raw_sha256="abc",
        values_count=2,
    )
    reg.upsert_forecast_run(**kw_run)
    vals = [
        {"valid_time": "2026-12-21T05:00:00Z", "value": 40.1, "horizon_hours": 5.0},
        {"valid_time": "2026-12-21T06:00:00Z", "value": 41.3, "horizon_hours": 6.0},
    ]
    kw = dict(
        source="open_meteo_single_runs",
        model="ecmwf_ifs",
        run_time="2026-12-21T00:00:00Z",
        point="40.7769,-73.874",
        variable="temperature_2m",
        unit="F",
        raw_sha256="abc",
    )
    assert reg.insert_forecast_values(values=vals, **kw) == 2
    assert reg.insert_forecast_values(values=vals, **kw) == 0
    reg.upsert_forecast_run(**kw_run)
    assert reg.counts()["forecast_runs"] == 1
    reg.close()


def test_raw_objects_idempotent(tmp_path: Path):
    reg = make_registry(tmp_path)
    now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    resp = RawResponse(
        url="https://example.test/x",
        status=200,
        fetched_at=now,
        content_type="application/json",
        body=b'{"a":1}',
        sha256="a" * 64,
        path=None,
    )
    reg.register_raw(resp, source="test", product="p")
    reg.register_raw(resp, source="test", product="p")
    assert reg.counts()["raw_objects"] == 1
    reg.close()


def test_lab_experiment_journal(tmp_path: Path):
    reg = make_registry(tmp_path)
    from predix.lab.experiments import add_experiment

    eid = add_experiment(
        reg,
        hypothesis="H1 baseline",
        primary_metric="CRPS",
        baseline_model="climatology",
        decision="PENDING",
        params={"alpha": 0.1},
    )
    assert eid == "exp-0001"
    rows = reg.list_experiments()
    assert len(rows) == 1 and rows[0]["hypothesis"] == "H1 baseline"
    assert reg.next_experiment_id() == "exp-0002"
    reg.close()
