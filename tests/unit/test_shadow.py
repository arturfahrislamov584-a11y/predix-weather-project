from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from predix.audit.polymarket import summarize_event
from predix.ingestion import shadow
from predix.ingestion.shadow import (
    ShadowConfig,
    ShadowSeries,
    check_job_alerts,
    intraday_slot,
    load_shadow_config,
    moment_datetimes,
    parse_moment,
    run_intraday,
    run_prices_job,
)
from predix.rules.loader import load_profile, load_station
from predix.storage.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "migrations" / "sqlite"
STATION = REPO_ROOT / "configs" / "stations" / "klga.yaml"
PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"


def make_registry(tmp_path: Path) -> Registry:
    return Registry(tmp_path / "predix.db", migrations_dir=MIGRATIONS)


class FakeClient:
    def __init__(self) -> None:
        self.responses: list = []

    def drain_responses(self) -> list:
        out, self.responses = self.responses, []
        return out


def fake_market(mid: str, token_yes: str, token_no: str, condition: str) -> dict:
    return {
        "id": mid,
        "slug": mid,
        "groupItemTitle": "58°F to 59°F",
        "question": "q",
        "conditionId": condition,
        "clobTokenIds": json.dumps([token_yes, token_no]),
        "volumeNum": 10,
        "liquidityNum": 5,
        "spread": 0.02,
        "bestBid": 0.3,
        "bestAsk": 0.32,
        "orderPriceMinTickSize": 0.001,
        "orderMinSize": 5,
        "feesEnabled": False,
        "negRisk": True,
        "acceptingOrders": True,
        "closed": False,
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["0.5", "0.5"]',
        "resolutionSource": "https://example.test/rules",
    }


def fake_raw_event(event_id: str = "555", end_date: str = "2026-12-24T12:00:00Z") -> dict:
    return {
        "id": event_id,
        "slug": f"event-{event_id}",
        "title": "Will the highest temperature ...",
        "startDate": "2026-12-23T07:00:00Z",
        "endDate": end_date,
        "closed": False,
        "closedTime": None,
        "description": "rules text",
        "seriesSlug": "nyc-daily-weather",
        "markets": [
            fake_market("m1", "yes-1", "no-1", "0xtrade-1"),
            fake_market("m2", "yes-2", "no-2", "0xtrade-2"),
        ],
    }


def fake_book(levels: int = 8) -> dict:
    bids = [{"price": Decimal("0.40") - Decimal("0.01") * i, "size": Decimal("10") + i} for i in range(levels)]
    asks = [{"price": Decimal("0.41") + Decimal("0.01") * i, "size": Decimal("10") + i} for i in range(levels)]
    return {
        "timestamp": "1700000000000",
        "hash": "h",
        "bids": bids,
        "asks": asks,
        "best_bid": bids[0]["price"],
        "best_ask": asks[0]["price"],
    }


def test_parse_moment_and_slot():
    assert parse_moment("T-1 12:00") == (-1, 12, 0)
    assert parse_moment("T 08:00") == (0, 8, 0)
    with pytest.raises(ValueError):
        parse_moment("12:00")

    day = date(2026, 12, 24)
    winter = moment_datetimes(day, "America/New_York", ["T-1 12:00", "T 08:00"])
    assert winter[0].isoformat() == "2026-12-23T17:00:00+00:00"   # EST = UTC-5
    assert winter[1].isoformat() == "2026-12-24T13:00:00+00:00"
    summer = moment_datetimes(date(2026, 7, 1), "America/New_York", ["T-1 12:00"])[0]
    assert summer.isoformat() == "2026-06-30T16:00:00+00:00"      # EDT = UTC-4

    assert intraday_slot(datetime(2026, 12, 23, 17, 7, 30, tzinfo=timezone.utc)) == "2026-12-23T17:05Z"
    assert intraday_slot(datetime(2026, 12, 23, 17, 0, 0, tzinfo=timezone.utc)) == "2026-12-23T17:00Z"


def test_shadow_config_loads_nine_series():
    cfg = load_shadow_config(REPO_ROOT / "configs" / "shadow.yaml")
    assert len(cfg.series) == 9
    assert len({s.series_id for s in cfg.series}) == 9
    assert len({s.station.station_id for s in cfg.series}) == 9
    assert cfg.bbo_levels == 5
    assert cfg.full_every_minutes == 30
    assert "T-1 12:00" in cfg.prices_moments_local
    assert cfg.forecast_models == ("ecmwf_ifs", "gfs_global")
    assert cfg.forecast_retry_hour_local == 17


def test_intraday_bbo_full_and_idempotent(tmp_path: Path, monkeypatch):
    reg = make_registry(tmp_path)
    station = load_station(STATION)
    profile = load_profile(PROFILE).profile
    reg.upsert_station(station)
    reg.upsert_profile(profile)
    cfg = ShadowConfig(series=[ShadowSeries(10005, station)])

    raw = fake_raw_event()
    monkeypatch.setattr(shadow, "fetch_series_events", lambda client, series_id, closed, max_events=10: [raw])
    monkeypatch.setattr(shadow, "fetch_book", lambda client, token: fake_book())
    monkeypatch.setattr(
        shadow, "fetch_trades",
        lambda client, condition_id, limit=200: [{
            "condition_id": condition_id, "token_id": "yes-1", "timestamp": 1, "proxy_wallet": "w",
            "side": "BUY", "size": "5", "price": "0.5",
        }],
    )
    client = FakeClient()

    # 20:12 UTC: не слот полного стакана и не окно момента решения → BBO top-5
    earlier = datetime(2026, 12, 23, 20, 12, tzinfo=timezone.utc)
    res = run_intraday(reg, client, cfg, now=earlier, clock=lambda: earlier,
                       collect_observations=False)
    assert res["status"] == "success"
    assert res["counters"]["snapshots_bbo"] == 4          # 2 рынка × YES/NO
    assert res["counters"]["snapshots_full"] == 0
    assert res["counters"]["trades_new"] == 2
    row = reg.conn.execute("SELECT snapshot_kind, bids_json FROM market_snapshots LIMIT 1").fetchone()
    assert row["snapshot_kind"] == "bbo"
    assert len(json.loads(row["bids_json"])) == 5
    assert reg.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    assert reg.conn.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0] == 2

    # тот же 5-минутный слот — пропуск
    again = run_intraday(reg, client, cfg, now=datetime(2026, 12, 23, 20, 14, tzinfo=timezone.utc),
                         collect_observations=False)
    assert again["status"] == "skipped"

    # 23:07 UTC — окно T-1 18:00 local (23:00Z): полный стакан
    later = datetime(2026, 12, 23, 23, 7, tzinfo=timezone.utc)
    res2 = run_intraday(reg, client, cfg, now=later, clock=lambda: later,
                        collect_observations=False)
    assert res2["status"] == "success"
    assert res2["counters"]["snapshots_full"] == 4
    full_row = reg.conn.execute(
        "SELECT bids_json FROM market_snapshots WHERE snapshot_kind='full' LIMIT 1"
    ).fetchone()
    assert len(json.loads(full_row["bids_json"])) == 8

    # The local event is still open after the nominal endDate at noon UTC.
    raw["endDate"] = "2026-12-23T12:00:00Z"
    reg.start_job("intraday", "interrupted")
    reg.conn.execute("UPDATE job_runs SET started_at='2000-01-01T00:00:00Z' WHERE run_key='interrupted'")
    monkeypatch.setattr(shadow, "ingest_observations", lambda *a, **kw: {"errors": 1})
    moment = later + timedelta(minutes=10)
    result = run_intraday(reg, client, cfg, now=moment, clock=lambda: moment + timedelta(seconds=30),
                          iem_client=client)
    assert result["status"] == "partial"
    assert result["counters"]["events"] == 1
    assert result["counters"]["expired_runs"] == 1
    assert reg.get_job_run("intraday", "interrupted")["status"] == "failed"
    assert reg.latest_market_snapshots("polymarket:555")[0]["fetched_at"] == "2026-12-23T23:17:30Z"
    reg.close()


def test_prices_job_due_moments(tmp_path: Path, monkeypatch):
    reg = make_registry(tmp_path)
    station = load_station(STATION)
    profile = load_profile(PROFILE).profile
    reg.upsert_station(station)
    reg.upsert_profile(profile)
    ev = summarize_event(fake_raw_event(event_id="777"))
    ev["series_id"] = "10005"
    key, _ = reg.upsert_event(
        ev, station_id="KLGA", profile_id=profile.profile_id, profile_version=profile.version,
    )
    reg.upsert_outcomes(key, ev["markets"])
    cfg = ShadowConfig(series=[ShadowSeries(10005, station)])

    calls = {"history": 0}

    def fake_history(client, token_id, as_of=None):
        calls["history"] += 1
        return {"data": [{"timestamp": as_of, "price": "0.25", "resolution_seconds": 300}]}

    monkeypatch.setattr(shadow, "fetch_price_history", fake_history)
    client = FakeClient()

    res = run_prices_job(reg, client, cfg, now=datetime(2026, 12, 23, 17, 5, tzinfo=timezone.utc))
    assert res["status"] == "success"
    assert res["counters"]["points_new"] == 2
    assert calls["history"] == 2
    rows = reg.conn.execute("SELECT as_of, price FROM market_price_points ORDER BY token_id").fetchall()
    assert [r["as_of"] for r in rows] == ["2026-12-23T17:00:00Z"] * 2
    assert rows[0]["price"] == "0.25"

    # тот же слот — пропуск
    same = run_prices_job(reg, client, cfg, now=datetime(2026, 12, 23, 17, 8, tzinfo=timezone.utc))
    assert same["status"] == "skipped"

    # новый слот: момент уже записан — повторно не запрашиваем
    later = run_prices_job(reg, client, cfg, now=datetime(2026, 12, 23, 17, 12, tzinfo=timezone.utc))
    assert later["status"] == "success"
    assert later["counters"]["points_new"] == 0
    assert calls["history"] == 2
    reg.conn.execute("DELETE FROM market_price_points WHERE token_id=(SELECT MIN(token_id) FROM market_price_points)")
    retry = run_prices_job(reg, client, cfg, now=datetime(2026, 12, 23, 17, 22, tzinfo=timezone.utc))
    assert retry["counters"]["points_new"] == 1
    assert calls["history"] == 3
    reg.close()


def test_stale_alert_once(tmp_path: Path):
    reg = make_registry(tmp_path)
    t0 = datetime.now(timezone.utc)
    reg.start_job("intraday", "slot-alert-test")
    reg.finish_job("intraday", "slot-alert-test", "success", {"events": 1})

    assert check_job_alerts(
        reg, now=t0 + timedelta(minutes=5), job_name="intraday", stale_minutes=15
    ) == []
    first = check_job_alerts(
        reg, now=t0 + timedelta(minutes=40), job_name="intraday", stale_minutes=15
    )
    assert len(first) == 1 and first[0]["kind"] == "missed_run"
    second = check_job_alerts(
        reg, now=t0 + timedelta(minutes=41), job_name="intraday", stale_minutes=15
    )
    assert second == []
    assert len(reg.list_job_alerts()) == 1
    reg.close()


def test_go_no_go_criteria_fixed():
    cfg = yaml.safe_load((REPO_ROOT / "configs" / "go_no_go.yaml").read_text(encoding="utf-8"))
    assert cfg["version"] == 1
    assert cfg["final_test"]["frozen"] is False
    edge = cfg["edge"]
    assert 0 < edge["min_brier_improvement_vs_market"] < 0.5
    assert 0 <= edge["cost_haircut_per_share"] < 0.5
    sample = cfg["sample"]
    assert sample["min_events_total"] >= sample["min_events_per_city"] >= 1
    assert sample["min_cities"] >= 1
    risk = cfg["risk"]
    assert 0 < risk["max_drawdown_pct_of_bankroll"] <= 100
    assert 0 < risk["max_loss_per_event_pct_of_bankroll"] <= 100
    dq = cfg["data_quality"]
    for key in ("min_share_events_with_actual", "min_share_events_with_forecast",
                "min_share_events_with_market_price"):
        assert 0 < dq[key] <= 1
    assert set(cfg["verdicts"]) >= {"real_pilot_candidate", "continue_research_only", "stop"}

def test_pre_noon_forecast_collection(tmp_path, monkeypatch):
    reg = make_registry(tmp_path)
    cfg = ShadowConfig(series=[ShadowSeries(10005, load_station(STATION))],
                       forecast_models=("ecmwf_ifs", "gfs_global"))
    seen = []
    def record(*args, **kw):
        seen.append((kw["start"].isoformat(), kw["model"]))
        return {"runs_new": 1}
    monkeypatch.setattr(shadow, "ingest_eve_forecasts", record)
    for hour in (15, 16, 17):
        result = run_prices_job(reg, FakeClient(), cfg, now=datetime(2026, 12, 23, hour, 30, tzinfo=timezone.utc))
        assert result["status"] == "success"
    assert seen == [("2026-12-24", "ecmwf_ifs"), ("2026-12-24", "gfs_global")]
    reg.close()


def test_forecast_retry_hour_local_17(tmp_path, monkeypatch):
    """Час дозаписи выпуска «накануне» настраивается: 17:00 local — час перед решением T-1 18:00."""
    reg = make_registry(tmp_path)
    ny = load_station(STATION)
    la = load_station(REPO_ROOT / "configs" / "stations" / "ksea.yaml")
    cfg = ShadowConfig(
        series=[ShadowSeries(10005, ny), ShadowSeries(10734, la)],
        forecast_models=("ecmwf_ifs", "gfs_global"),
        forecast_retry_hour_local=17,
    )
    seen = []

    def record(*args, **kw):
        seen.append((kw["timezone_name"], kw["start"].isoformat(), kw["model"]))
        return {"runs_new": 1}

    monkeypatch.setattr(shadow, "ingest_eve_forecasts", record)

    # 16:30Z = 11:30 EST (NY): час 11 при значении 17 не триггерит
    early = run_prices_job(reg, FakeClient(), cfg, now=datetime(2026, 12, 23, 16, 30, tzinfo=timezone.utc))
    assert early["status"] == "success"
    assert seen == []

    # 22:30Z = 17:30 EST (NY), но 14:30 PST (LA): дозапись только для NY
    res = run_prices_job(reg, FakeClient(), cfg, now=datetime(2026, 12, 23, 22, 30, tzinfo=timezone.utc))
    assert res["status"] == "success"
    assert seen == [
        ("America/New_York", "2026-12-24", "ecmwf_ifs"),
        ("America/New_York", "2026-12-24", "gfs_global"),
    ]

    # 01:30Z 2026-12-24 = 17:30 PST 2026-12-23 (LA): дозапись для Тихоокеанского пояса
    res2 = run_prices_job(reg, FakeClient(), cfg, now=datetime(2026, 12, 24, 1, 30, tzinfo=timezone.utc))
    assert res2["status"] == "success"
    assert seen[2:] == [
        ("America/Los_Angeles", "2026-12-24", "ecmwf_ifs"),
        ("America/Los_Angeles", "2026-12-24", "gfs_global"),
    ]
    reg.close()
