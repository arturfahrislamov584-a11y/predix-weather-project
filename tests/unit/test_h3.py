from predix.models.h3 import tvd, _mid


def test_tvd_is_symmetric_and_bounded():
    a = {"x": 0.6, "y": 0.4}
    b = {"x": 0.7, "y": 0.3}
    assert tvd(a, b) == tvd(b, a)
    assert abs(tvd(a, b) - 0.1) < 1e-12
    full = tvd({"x": 1.0, "y": 0.0}, {"x": 0.0, "y": 1.0})
    assert abs(full - 1.0) < 1e-12


def test_tvd_common_outcomes_only():
    assert tvd({"x": 0.5}, {"y": 0.5}) is None
    assert tvd({"x": 0.5}, {"x": 0.5, "y": 0.5}) == 0.0


def test_mid_price():
    assert abs(_mid("0.40", "0.44") - 0.42) < 1e-9
    assert _mid(None, "0.44") == 0.44
    assert _mid("0.40", None) == 0.40
    assert _mid("", "") is None

def test_h3_uses_first_seen_and_matched_windows(tmp_path):
    import sqlite3
    from datetime import date
    from types import SimpleNamespace
    from predix.models.h3 import run_h3_evaluation

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE stations(station_id,timezone);
        INSERT INTO stations VALUES ('S','UTC');
        CREATE TABLE events(event_id,station_id,end_at);
        INSERT INTO events VALUES ('e','S','2026-12-23T12:00:00Z');
        CREATE TABLE outcomes(event_id,outcome_id);
        INSERT INTO outcomes VALUES ('e','a'),('e','b');
        CREATE TABLE observations(station_id,observed_at,first_seen_at,value,unit,variable);
        INSERT INTO observations VALUES ('S','2026-12-23T11:20:00Z','2026-12-23T12:00:00Z',1,'F','temperature_2m');
        CREATE TABLE market_snapshots(event_id,outcome_id,fetched_at,best_bid,best_ask,side);
    """)
    for t, p in [('11:55', .2), ('12:00', .3), ('12:05', .8)]:
        for oid, value in [('a', p), ('b', 1-p)]:
            db.execute("INSERT INTO market_snapshots VALUES ('e',?,?,?,?, 'YES')",
                       (oid, '2026-12-23T'+t+':00Z', value, value))
    day = date(2026, 12, 23)
    report = run_h3_evaluation(SimpleNamespace(conn=db), start=day, end=day, out_dir=tmp_path,
                               data_dir=tmp_path, window_minutes=5)
    windows = report["summary"]["paired_windows_seconds"]
    assert windows["300"]["n"] == 1
    assert windows["300"]["after"]["mean"] == .5
    assert windows["300"]["control"]["mean"] == .1
    assert windows["15"]["n"] == 0
    db.close()


def test_archive_run_before_local_noon():
    from datetime import date
    from predix.models.mvp import archive_run, eve_cutoff
    day = date(2026, 12, 24)
    for zone, expected in [('Pacific/Auckland', 22), ('Asia/Tokyo', 22), ('America/New_York', 23)]:
        run = archive_run(day, zone, 12)
        assert run.day == expected and run < eve_cutoff(day, zone)
