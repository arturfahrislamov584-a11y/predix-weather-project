"""Докачка рыночных цен as_of на 4 момента решения для всех закрытых событий 9 городов (ноябрь–декабрь 2026).

Использует почасовую историю data-api v2 (start/end, bucket_seconds=3600) по каждому токену YES:
одна выборка на токен, затем для каждого момента (T-1 12:00, T-1 18:00, T 08:00, T 12:00 локально)
берётся последняя точка не позже момента (fill-forward, как отдаёт одиночный `as_of`).

Запуск из корня: .venv\\Scripts\\python.exe scripts\\backfill_prices.py [station_id ...]
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from predix.audit.http import HttpClient  # noqa: E402
from predix.audit.polymarket import fetch_price_history  # noqa: E402
from predix.audit.timeutil import iso_utc, parse_utc  # noqa: E402
from predix.ingestion.shadow import load_shadow_config, moment_datetimes  # noqa: E402
from predix.storage.registry import Registry  # noqa: E402

START = date(2026, 11, 1)
LOOKBACK_BEFORE = timedelta(days=3)
WORKERS = 6
BUCKET = 3600


def fetch_one(task):
    token, start_ts, end_ts = task
    client = HttpClient(raw_dir=ROOT / "data" / "raw")
    try:
        ph = fetch_price_history(client, token, start=start_ts, end=end_ts, bucket_seconds=BUCKET)
        data = ph.get("data", []) if isinstance(ph, dict) else []
        responses = client.drain_responses()
        return token, data, responses, None
    except Exception as exc:  # noqa: BLE001
        return token, [], [], f"{type(exc).__name__}: {exc}"


def main() -> None:
    only = sys.argv[1:]
    cfg = load_shadow_config(ROOT / "configs" / "shadow.yaml")
    registry = Registry(ROOT / "data" / "predix.db")
    now = datetime.now(timezone.utc)
    now_ts = int(now.timestamp())
    fetched_at = iso_utc(now)

    events = []  # {event_id, station_id, moments: [datetime], outcomes: [...]}
    for s in cfg.series:
        sid = s.station.station_id
        if only and sid not in only:
            continue
        rows = registry.conn.execute(
            "SELECT event_id, end_at FROM events WHERE station_id=? AND closed=1 AND end_at >= ? AND end_at <= ? "
            "ORDER BY end_at",
            (sid, iso_utc(datetime.combine(START, datetime.min.time(), tzinfo=timezone.utc)), iso_utc(now)),
        ).fetchall()
        for r in rows:
            end_dt = parse_utc(r["end_at"])
            if end_dt is None:
                continue
            moments = moment_datetimes(end_dt.date(), s.station.timezone, cfg.prices_moments_local)
            outcomes = registry.conn.execute(
                "SELECT outcome_id, token_yes FROM outcomes WHERE event_id=? AND token_yes IS NOT NULL "
                "ORDER BY sort_order",
                (r["event_id"],),
            ).fetchall()
            if not outcomes:
                continue
            events.append({
                "event_id": r["event_id"], "station_id": sid, "moments": moments,
                "outcomes": [(o["outcome_id"], o["token_yes"]) for o in outcomes],
            })

    tasks = []
    seen: dict[str, tuple[int, int]] = {}
    for ev in events:
        start_ts = int((min(ev["moments"]) - LOOKBACK_BEFORE).timestamp())
        end_ts = min(int(max(ev["moments"]).timestamp()) + BUCKET, now_ts)
        ev["start_ts"], ev["end_ts"] = start_ts, end_ts
        for _, token in ev["outcomes"]:
            if token not in seen:
                seen[token] = (start_ts, end_ts)
                tasks.append((token, start_ts, end_ts))

    print(f"events={len(events)} tokens={len(tasks)} workers={WORKERS}", flush=True)
    t0 = time.time()
    series: dict[str, list[dict]] = {}
    errors: list[str] = []
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for token, data, responses, err in ex.map(fetch_one, tasks):
            done += 1
            if err:
                errors.append(f"{token}: {err}")
                series[token] = []
            else:
                series[token] = data
            for resp in responses:
                registry.register_raw(resp, source="polymarket", product="prices_history_hourly")
            if done % 250 == 0:
                print(f"  fetched {done}/{len(tasks)} ({time.time() - t0:.0f}s), errors={len(errors)}", flush=True)

    counters = {"events": 0, "moments": 0, "points_new": 0, "points_existing": 0, "missing": 0}
    for ev in events:
        touched = False
        for moment in ev["moments"]:
            target = int(moment.timestamp())
            if target > now_ts:
                continue
            as_of_iso = iso_utc(moment)
            have = registry.conn.execute(
                "SELECT COUNT(*) AS c FROM market_price_points WHERE event_id=? AND as_of=?",
                (ev["event_id"], as_of_iso),
            ).fetchone()["c"]
            if have:
                counters["points_existing"] += have
                continue
            counters["moments"] += 1
            touched = True
            for outcome_id, token in ev["outcomes"]:
                points = series.get(token) or []
                best = None
                for p in points:
                    ts = p.get("timestamp")
                    if ts is None:
                        continue
                    if ts <= target and (best is None or ts > best["timestamp"]):
                        best = p
                if best is None:
                    counters["missing"] += 1
                    continue
                counters["points_new"] += registry.upsert_price_point(
                    token_id=token, event_id=ev["event_id"], outcome_id=outcome_id,
                    as_of=as_of_iso, ts=best.get("timestamp"), price=str(best.get("price")),
                    resolution_seconds=best.get("resolution_seconds"),
                    fetched_at=fetched_at, raw_sha256=None,
                )
        if touched:
            counters["events"] += 1

    out = {
        "params": {"start": START.isoformat(), "workers": WORKERS, "only": only},
        "tokens": len(tasks), "errors": errors[:30], "counters": counters,
        "elapsed_s": round(time.time() - t0, 1),
    }
    (ROOT / "data" / "audit" / "backfill_prices.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(out, ensure_ascii=False), flush=True)
    registry.close()


if __name__ == "__main__":
    main()
