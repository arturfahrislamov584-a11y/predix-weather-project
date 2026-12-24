"""Тесты контрольных сравнений между событиями/датами (синтетические ряды)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from predix.research.pulse.controls import (
    EpisodeHorizonControl,
    MarketSeries,
    aggregate_advantage_verdict,
    collect_windows,
    cross_event_controls,
    median,
    percentile_rank,
    precompute_market_windows,
)
from predix.research.pulse.core import (
    SnapshotRow,
    dedupe_snapshots,
    detect_episodes,
    validate_snapshots,
)

T0 = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)


def _rows(mids, *, start=T0, step_minutes=5):
    rows = []
    for i, mid in enumerate(mids):
        rows.append(SnapshotRow(
            snapshot_id=i + 1,
            fetched_at=(start + timedelta(minutes=i * step_minutes)).isoformat(),
            best_bid=mid - 0.01,
            best_ask=mid + 0.01,
            bid_depth=5.0,
            ask_depth=5.0,
        ))
    return rows


def _valid(mids, **kwargs):
    valid, issues = validate_snapshots(_rows(mids, **kwargs))
    assert issues == []
    deduped, _ = dedupe_snapshots(valid)
    return deduped


def _episodes(mids, *, event_id="e1", outcome_id="o1", start=T0):
    series = _valid(mids, start=start, step_minutes=5)
    res = detect_episodes(series, event_id=event_id, outcome_id=outcome_id)
    assert res.episodes
    return res.episodes, series


def test_collect_windows_and_helpers():
    series = _valid([0.30, 0.31, 0.32, 0.33], start=T0, step_minutes=5)
    windows = collect_windows(series, (15,), max_age_minutes=15.0, max_gap_minutes=15.0)[15]
    assert len(windows) >= 1
    # первые два окна: 00:00→00:15 (снимок 00:15) и 00:05→00:20 (снимок 00:15)
    assert median([1.0, 2.0, 3.0]) == pytest.approx(2.0)
    assert percentile_rank([1.0, 2.0, 3.0], 2.5) == pytest.approx(2 / 3)
    assert percentile_rank([], 1.0) is None


def test_cross_event_controls_excludes_own_event_and_filters_hour():
    episodes, _ = _episodes([0.35, 0.48, 0.49])
    assert len(episodes) == 1
    # событие A (то же событие эпизода) — не должно попасть в базис
    own = MarketSeries("e1", "other", "ST1", _valid([0.10, 0.30, 0.12], start=T0, step_minutes=15))
    # событие B, та же локальная зона UTC, окно стартует на 00:00 (час 0)
    other_same_hour = MarketSeries(
        "e2", "o2", "ST1", _valid([0.10, 0.30, 0.12], start=T0, step_minutes=15)
    )
    # событие C, старт в 05:00 UTC (час 5) — при фильтре по часу не попадает
    later = T0 + timedelta(hours=5)
    other_later = MarketSeries(
        "e3", "o3", "ST2", _valid([0.10, 0.30, 0.12], start=later, step_minutes=15)
    )
    markets = [own, other_same_hour, other_later]
    rows = cross_event_controls(
        episodes, markets,
        station_id="ST1", station_tz=timezone.utc,
        same_hour=True, min_control=1,
    )
    assert len(rows) == 2  # 2 горизонта
    r15 = next(r for r in rows if r.horizon_minutes == 15)
    # в базисе только окна события B (3 окна), а не своего и не другого часа
    assert r15.baseline_net.n == 3
    assert r15.status == "reported"
    assert r15.episode_net_pp is not None
    assert r15.net_percentile is not None

    rows_no_hour = cross_event_controls(
        episodes, markets,
        station_id="ST1", station_tz=timezone.utc,
        same_hour=False, min_control=1,
    )
    r15b = next(r for r in rows_no_hour if r.horizon_minutes == 15)
    assert r15b.baseline_net.n > r15.baseline_net.n

    rows_station = cross_event_controls(
        episodes, markets,
        station_id="ST1", station_tz=timezone.utc,
        same_hour=False, same_station=True, min_control=1,
    )
    r15c = next(r for r in rows_station if r.horizon_minutes == 15)
    assert r15c.baseline_net.n == r15.baseline_net.n  # ST2 отфильтрован


def test_insufficient_control_when_baseline_too_small():
    episodes, _ = _episodes([0.35, 0.48, 0.49, 0.30])
    markets = [
        MarketSeries("e2", "o2", "ST1", _valid([0.10, 0.30, 0.12], start=T0, step_minutes=15)),
    ]
    rows = cross_event_controls(
        episodes, markets, station_id="ST1", station_tz=timezone.utc,
        same_hour=False, min_control=50,
    )
    assert all(r.status == "insufficient_control" for r in rows)
    summary = aggregate_advantage_verdict(rows, min_control=50)
    assert summary.verdict == "insufficient_data"


def _row(episode_net_pp, baseline_net, *, above_median=True, percentile=0.95,
         n=60, status="reported", horizon=15):
    from predix.research.pulse.controls import BaselineStats

    def stats(values):
        return BaselineStats(
            n=n, median_pp=median(values), p10_pp=min(values), p90_pp=max(values),
            mean_pp=sum(values) / len(values),
        )

    return EpisodeHorizonControl(
        episode_id="E1", event_id="e1", outcome_id="o1", horizon_minutes=horizon,
        episode_delta_pp=episode_net_pp, episode_net_pp=episode_net_pp,
        baseline_delta=stats(baseline_net),
        baseline_net=stats(baseline_net),
        net_percentile=percentile, above_median=above_median, status=status,
    )


def test_aggregate_verdict_no_stable_advantage_for_negative_episode():
    rows = [
        _row(-5.0, [0.0, 1.0, -1.0], above_median=False, percentile=0.2),
        _row(-3.0, [0.0, 1.0, -1.0], above_median=False, percentile=0.3, horizon=30),
    ]
    s = aggregate_advantage_verdict(rows)
    assert s.verdict == "no_stable_advantage"
    assert s.share_above_median == 0.0
    assert s.n_pairs_with_control == 2


def test_aggregate_verdict_stable_advantage_requires_all_above_and_positive():
    rows = [
        _row(8.0, [0.0, 1.0, -1.0], above_median=True, percentile=1.0),
        _row(6.0, [0.0, 1.0, -1.0], above_median=True, percentile=1.0, horizon=30),
    ]
    s = aggregate_advantage_verdict(rows)
    assert s.verdict == "stable_advantage"
    # одного эпизода ниже медианы достаточно, чтобы преимущество не считалось устойчивым
    rows[1] = _row(-1.0, [0.0, 1.0, -1.0], above_median=False, percentile=0.2, horizon=30)
    assert aggregate_advantage_verdict(rows).verdict == "no_stable_advantage"


def test_aggregate_verdict_insufficient_data_without_reported_pairs():
    rows = [_row(5.0, [0.0, 1.0], status="insufficient_control", n=2)]
    assert aggregate_advantage_verdict(rows, min_control=20).verdict == "insufficient_data"


def test_precomputed_matches_direct_call():
    episodes, _ = _episodes([0.35, 0.48, 0.49, 0.30])
    markets = [
        MarketSeries("e2", "o2", "ST1", _valid([0.10, 0.30, 0.12], start=T0, step_minutes=15)),
    ]
    pre = precompute_market_windows(markets, {"ST1": timezone.utc}, horizons_minutes=(15, 30))
    a = cross_event_controls(episodes, markets, station_id="ST1", station_tz=timezone.utc,
                             same_hour=False, min_control=1, precomputed=pre)
    b = cross_event_controls(episodes, markets, station_id="ST1", station_tz=timezone.utc,
                             same_hour=False, min_control=1)
    assert [r.baseline_net.n for r in a] == [r.baseline_net.n for r in b]


def test_breakdown_verdicts_groups_by_station_and_date():
    from predix.research.pulse.controls import breakdown_verdicts

    d1 = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    d2 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    episodes_e1, _ = _episodes([0.35, 0.48, 0.49], event_id="e1", outcome_id="o1")
    episodes_e2, _ = _episodes([0.35, 0.48, 0.49], event_id="e2", outcome_id="o2")
    markets = [
        MarketSeries("e1", "o1", "ST1", _valid([0.35, 0.48, 0.49]), event_end_at=d1),
        MarketSeries("e1", "o2", "ST1", _valid([0.10, 0.30, 0.12], start=T0, step_minutes=15), event_end_at=d1),
        MarketSeries("e2", "o2", "ST2", _valid([0.35, 0.48, 0.49]), event_end_at=d2),
        MarketSeries("e2", "o1", "ST2", _valid([0.10, 0.30, 0.12], start=T0, step_minutes=15), event_end_at=d2),
    ]
    rows = cross_event_controls(
        episodes_e1, markets, station_id="ST1", station_tz=timezone.utc,
        same_hour=False, min_control=1,
    ) + cross_event_controls(
        episodes_e2, markets, station_id="ST2", station_tz=timezone.utc,
        same_hour=False, min_control=1,
    )
    breakdown = breakdown_verdicts(rows, markets, min_control=1)
    by_station = {b["group"]: b for b in breakdown if b["group_by"] == "station"}
    by_date = {b["group"]: b for b in breakdown if b["group_by"] == "date"}
    assert set(by_station) == {"ST1", "ST2"}
    assert set(by_date) == {"2026-12-24", "2026-12-25"}
    # оба события дают по 2 горизонта → по 2 строки на группу
    assert by_station["ST1"]["n_horizon_pairs"] == 2
    assert by_station["ST2"]["n_horizon_pairs"] == 2
    assert by_date["2026-12-24"]["n_horizon_pairs"] == 2
    assert by_date["2026-12-25"]["n_horizon_pairs"] == 2
    assert by_station["ST1"]["n_episodes"] == 1
    assert by_date["2026-12-25"]["n_markets"] == 1
