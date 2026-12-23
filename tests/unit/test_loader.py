from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from predix.domain.enums import RuleStatus
from predix.rules.loader import load_profile, load_station, rules_sha256
from predix.rules.mapping import map_value_to_outcome

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"
KLGA_STATION = REPO_ROOT / "configs" / "stations" / "klga.yaml"


def test_load_example_profile():
    loaded = load_profile(EXAMPLE_PROFILE)
    assert loaded.profile.profile_id == "klga_daily_max"
    assert not loaded.blocked
    assert not loaded.decision_ready
    assert loaded.profile.status == RuleStatus.RULES_PARSED
    assert map_value_to_outcome(58, loaded.profile).outcome_id == "58_59"


def test_load_station():
    station = load_station(KLGA_STATION)
    assert station.station_id == "KLGA"
    assert station.timezone == "America/New_York"
    assert station.latitude == pytest.approx(40.7769)


def test_rules_hash_match_keeps_status(tmp_path: Path):
    data = yaml.safe_load(EXAMPLE_PROFILE.read_text(encoding="utf-8"))
    text = "Highest temperature at KLGA on the event date, per NWS."
    data["rules_text"] = text
    data["rules_text_sha256"] = rules_sha256(text)
    data["status"] = "RULES_VERIFIED"
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

    loaded = load_profile(path)
    assert not loaded.blocked
    assert not loaded.warnings
    assert loaded.profile.status == RuleStatus.RULES_VERIFIED
    assert loaded.decision_ready


def test_rules_text_change_forces_review(tmp_path: Path):
    data = yaml.safe_load(EXAMPLE_PROFILE.read_text(encoding="utf-8"))
    text = "Highest temperature at KLGA on the event date, per NWS."
    data["rules_text"] = text + " (edited)"
    data["rules_text_sha256"] = rules_sha256(text)
    data["status"] = "RULES_VERIFIED"
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

    loaded = load_profile(path)
    assert loaded.profile.status == RuleStatus.REVIEW_REQUIRED
    assert any("RULES_HASH_MISMATCH" in w for w in loaded.warnings)
    assert not loaded.decision_ready
