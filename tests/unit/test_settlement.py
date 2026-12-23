from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from predix.domain.enums import SettlementStatus
from predix.labels.settlement import settle
from predix.rules.loader import load_profile

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_PROFILE = REPO_ROOT / "configs" / "resolution_profiles" / "klga_daily_max_v1.example.yaml"


def profile():
    return load_profile(EXAMPLE_PROFILE).profile


def test_resolved_and_disputed():
    p = profile()
    ok = settle("ev1", p, final_value=58, official_winner_outcome_id="58_59", source="NWS")
    assert ok.status == SettlementStatus.RESOLVED
    assert ok.computed_outcome_id == "58_59"
    assert ok.computed_label == "58–59°F"
    assert ok.discrepancy_reason is None

    bad = settle("ev1", p, final_value=58, official_winner_outcome_id="ge_60")
    assert bad.status == SettlementStatus.DISPUTED
    assert bad.computed_outcome_id == "58_59"
    assert "computed_winner=58_59" in (bad.discrepancy_reason or "")


def test_missing_and_ambiguous():
    p = profile()
    missing = settle("ev2", p, final_value=None)
    assert missing.status == SettlementStatus.MISSING
    assert missing.computed_outcome_id is None

    ambiguous = settle("ev3", p, final_value="58.4", source="NWS")
    assert ambiguous.status == SettlementStatus.AMBIGUOUS
    assert ambiguous.discrepancy_reason is not None


def test_settlement_with_unit_conversion():
    p = profile()
    res = settle("ev4", p, final_value=15.0, unit="C", official_winner_outcome_id="58_59")
    # 15 °C = 59 °F ровно
    assert res.computed_outcome_id == "58_59"
    assert res.status == SettlementStatus.RESOLVED
    assert res.received_at.tzinfo is not None
