"""Аудит правил Wellington (NZWN, °C): сверка разбиения и итогов с фактом IEM ASOS."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from predix.audit.rules_audit import audit_station_rules, render_rules_report  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402


def main() -> None:
    reg = Registry(ROOT / "data" / "predix.db")
    res = audit_station_rules(reg, "NZWN", "Pacific/Auckland")
    res["name"] = "Wellington International Airport"
    summary = {k: res.get(k) for k in (
        "station_id", "events", "period", "partition_ok", "events_with_unparsed_labels",
        "compared", "agree", "disagree", "missing_actual", "other_station", "agreement_share",
    )}
    print(json.dumps(summary, ensure_ascii=False, default=str))
    print("disagreements:", json.dumps(res.get("disagreements", [])[:6], ensure_ascii=False, default=str))
    result = {
        "method": ("Wellington (NZWN, °C): подписи диапазонов из реестра (outcomes) проверяются "
                   "check_partition(precision=0); факт — суточный максимум IEM ASOS, переведённый °F→°C "
                   "для °C-исходов; сверка с official_winner_outcome_id."),
        "totals": {
            "stations": 1,
            "events": res["events"],
            "partition_ok": res["partition_ok"],
            "compared": res["compared"],
            "agree": res["agree"],
            "other_station": res["other_station"],
            "agreement_share": res["agreement_share"],
        },
        "stations": [res],
    }
    (ROOT / "data" / "audit").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "audit" / "rules_nzwn.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (ROOT / "reports" / "audit").mkdir(parents=True, exist_ok=True)
    (ROOT / "reports" / "audit" / "rules_nzwn.md").write_text(
        render_rules_report(result), encoding="utf-8")
    print("written: reports/audit/rules_nzwn.md")
    reg.close()


if __name__ == "__main__":
    main()
