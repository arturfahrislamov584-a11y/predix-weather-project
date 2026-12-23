from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from predix.cli import main

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"


def invoke(*args):
    return CliRunner().invoke(main, list(args))


def test_version():
    res = invoke("--version")
    assert res.exit_code == 0
    assert "0.1.0" in res.output


def test_rules_validate_example():
    res = invoke("rules", "validate", "--profile", str(EXAMPLE_PROFILE))
    assert res.exit_code == 0
    assert "status=RULES_PARSED" in res.output
    assert "partition: ok" in res.output
    assert "decision_ready: false" in res.output


def test_rules_map():
    res = invoke("rules", "map", "--profile", str(EXAMPLE_PROFILE), "--value", "58")
    assert res.exit_code == 0
    assert "58–59°F" in res.output


def test_rules_map_error():
    res = invoke("rules", "map", "--profile", str(EXAMPLE_PROFILE), "--value", "58.4")
    assert res.exit_code == 2
    assert "VALUE_PRECISION_MISMATCH" in res.output


def test_calendar_day_dst():
    res = invoke("calendar", "day", "--tz", "America/New_York", "--date", "2026-11-01")
    assert res.exit_code == 0
    assert "2026-11-01T04:00:00Z" in res.output
    assert "2026-11-02T05:00:00Z" in res.output
    assert "25" in res.output
