from __future__ import annotations

from datetime import date
from pathlib import Path

from predix.audit.rules_audit import run_rules_audit
from predix.audit.polymarket import summarize_event
from predix.rules.loader import load_profile, load_station
from predix.storage.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "migrations" / "sqlite"
STATION = REPO_ROOT / "configs" / "stations" / "klga.yaml"
PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"


def _market(mid: str, label: str, winner: str | None) -> dict:
    return {
        "id": mid, "slug": mid, "groupItemTitle": label, "question": "q", "conditionId": f"0x{mid}",
        "clobTokenIds": f'["yes-{mid}", "no-{mid}"]', "volumeNum": 10, "liquidityNum": 5,
        "spread": 0.02, "bestBid": 0.3, "bestAsk": 0.32, "orderPriceMinTickSize": 0.001,
        "orderMinSize": 5, "feesEnabled": False, "negRisk": True, "acceptingOrders": False,
        "closed": True, "outcomes": '["Yes", "No"]',
        "outcomePrices": '["1", "0"]' if winner == "YES" else '["0", "1"]',
        "resolutionSource": "https://example.test/rules",
    }


def _event(markets: list[dict], event_id: str = "900") -> dict:
    return summarize_event({
        "id": event_id, "slug": f"event-{event_id}", "title": "Highest temperature",
        "startDate": "2026-12-20T07:00:00Z", "endDate": "2026-12-21T12:00:00Z", "closed": True,
        "closedTime": "2026-12-22T06:00:00Z", "description": "rules", "seriesSlug": "nyc-daily-weather",
        "markets": markets,
    })


def _registry(tmp_path: Path) -> Registry:
    reg = Registry(tmp_path / "predix.db", migrations_dir=MIGRATIONS)
    station = load_station(STATION)
    profile = load_profile(PROFILE).profile
    reg.upsert_station(station)
    reg.upsert_profile(profile)
    return reg


def test_rules_audit_agreement_and_gap(tmp_path: Path):
    reg = _registry(tmp_path)
    profile = load_profile(PROFILE).profile

    # корректное разбиение, факт 58.4 → 58–59 = официальный победитель m2
    ev = _event([
        _market("m1", "≤57°F", None),
        _market("m2", "58-59°F", "YES"),
        _market("m3", "≥60°F", None),
    ])
    key, _ = reg.upsert_event(
        ev, station_id="KLGA", profile_id=profile.profile_id, profile_version=profile.version,
    )
    reg.upsert_outcomes(key, ev["markets"])
    reg.upsert_settlement(key, ev["markets"], closed=True)
    reg.upsert_daily_actual(station_id="KLGA", date="2026-12-21", tmax_f=58.4, n_values=24,
                            max_time_local="2026-12-21 14:51", source="iem_asos")

    result = run_rules_audit(reg, station_ids=["KLGA"], out_dir=tmp_path / "reports", data_dir=tmp_path / "data")
    s = result["stations"][0]
    assert s["events"] == 1
    assert s["partition_ok"] == 1
    assert s["compared"] == 1 and s["agree"] == 1 and s["disagree"] == 0
    assert s["events_detail"][0]["computed_winner"] == "m2"

    # событие с пробелом в разбиении: 58–59 и ≥62 → gap, вычисленный победитель не считается
    ev2 = _event([
        _market("g1", "≤57°F", None),
        _market("g2", "58-59°F", "YES"),
        _market("g3", "≥62°F", None),
    ], event_id="901")
    key2, _ = reg.upsert_event(
        ev2, station_id="KLGA", profile_id=profile.profile_id, profile_version=profile.version,
    )
    reg.upsert_outcomes(key2, ev2["markets"])
    reg.upsert_settlement(key2, ev2["markets"], closed=True)
    reg.upsert_daily_actual(station_id="KLGA", date="2026-12-21", tmax_f=58.4, n_values=24,
                            max_time_local="2026-12-21 14:51", source="iem_asos")

    result2 = run_rules_audit(reg, station_ids=["KLGA"], out_dir=tmp_path / "reports", data_dir=tmp_path / "data")
    s2 = result2["stations"][0]
    assert s2["events"] == 2
    assert s2["partition_ok"] == 1          # второе событие с пробелом не проходит
    gap_event = next(e for e in s2["events_detail"] if e["event_id"] == key2)
    assert gap_event["partition_issues"] and gap_event["computed_winner"] is None
    assert s2["compared"] == 1 and s2["agree"] == 1
    assert (tmp_path / "reports" / "rules_cities.md").exists()
    assert (tmp_path / "data" / "rules_cities.json").exists()
    reg.close()
