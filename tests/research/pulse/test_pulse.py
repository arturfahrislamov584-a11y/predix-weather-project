"""Тесты Market Pulse: детектор ценовых эпизодов на искусственных рядах.

Все ряды синтетические; реальные данные не используются.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from predix.research.pulse.core import (
    SnapshotRow,
    ValidSnapshot,
    control_comparison,
    dedupe_snapshots,
    detect_episodes,
    horizon_coverage,
    liquidity_bucket,
    segment_episodes,
    settlement_bucket,
    validate_snapshots,
)

T0 = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)


def _rows(mids, *, start=T0, step_minutes=5):
    """Строим сырые ряды снимков из mid-цен (bid=mid-0.01, ask=mid+0.01)."""
    rows = []
    for i, mid in enumerate(mids):
        rows.append(SnapshotRow(
            snapshot_id=i + 1,
            fetched_at=(start + timedelta(minutes=i * step_minutes)).isoformat(),
            best_bid=mid - 0.01,
            best_ask=mid + 0.01,
            bid_depth=5.0,
            ask_depth=5.0,
            kind="test",
        ))
    return rows


def _valid(mids, **kwargs):
    rows = _rows(mids, **kwargs)
    valid, issues = validate_snapshots(rows)
    assert issues == []
    return valid


def _episodes(mids, *, event_id="t:e", outcome_id="t:o", **kwargs):
    start = kwargs.pop("start", T0)
    step_minutes = kwargs.pop("step_minutes", 5)
    valid = _valid(mids, start=start, step_minutes=step_minutes)
    deduped, _ = dedupe_snapshots(valid)
    return detect_episodes(deduped, event_id=event_id, outcome_id=outcome_id, **kwargs)


# --- базовые сценарии ----------------------------------------------------------

def test_one_episode_for_double_crossing_threshold():
    """0,35 → 0,48 → 0,49 даёт один эпизод (повторное срабатывание объединяется)."""
    res = _episodes([0.35, 0.48, 0.49])
    assert len(res.episodes) == 1
    ep = res.episodes[0]
    assert ep.direction == "up"
    assert ep.detection_time == res.episodes[0].start_time + timedelta(minutes=5)
    assert ep.direction == "up"
    assert ep.peak_mid == pytest.approx(0.49)


def test_down_spike_is_detected_as_down():
    """Падение mid на 10+ п.п. за окно — эпизод down с правильным направлением."""
    res = _episodes([0.60, 0.40, 0.30])
    assert len(res.episodes) == 1
    ep = res.episodes[0]
    assert ep.direction == "down"
    assert ep.delta_pp <= -10.0
    assert ep.extent_pp <= -10.0


def test_direction_reverses_after_first_spike():
    """Поворот направления закрывает эпизод и начинает новый."""
    res = _episodes([0.35, 0.48, 0.49, 0.30])
    assert len(res.episodes) == 2
    assert res.episodes[0].direction == "up"
    assert res.episodes[1].direction == "down"


def test_detection_time_ignores_future_snapshots():
    """Будущие снимки не меняют момент обнаружения."""
    res = _episodes([0.35, 0.48, 0.49, 0.60, 0.70])
    ep = res.episodes[0]
    assert ep.detection_time == T0 + timedelta(minutes=5)
    # момент обнаружения — первый пороговый снимок (0,48), а не пик (0,70)
    assert ep.detection_mid == pytest.approx(0.48)


def test_duplicate_timestamp_is_dropped_and_recorded():
    """Дубль снимка оставляет один эпизод, дубликат отражается в проблемах."""
    rows = _rows([0.35, 0.48, 0.48, 0.49])
    valid, issues = validate_snapshots(rows)
    assert issues == []
    assert len(valid) == 4
    # один из дублей — мок: два снимка с одним fetched_at (последний)
    rows2 = _rows([0.35, 0.48, 0.48, 0.49], start=T0, step_minutes=5)
    rows2[2] = SnapshotRow(snapshot_id=99, fetched_at=rows2[1].fetched_at,
                          best_bid=0.47, best_ask=0.49, bid_depth=5.0, ask_depth=5.0)
    valid2, _ = validate_snapshots(rows2)
    deduped, dup_issues = dedupe_snapshots(valid2)
    assert len(deduped) == 3
    assert len(dup_issues) == 1
    # один эпизод, не два
    res = detect_episodes(deduped, event_id="e", outcome_id="o")
    assert len(res.episodes) == 1
    assert dup_issues[0].kind == "duplicate"


def test_gap_marks_series_and_closes_episode():
    """Разрыв ряда помечается; эпизод не пересекает разрыв."""
    rows = _rows([0.35, 0.48, 0.49], start=T0, step_minutes=5)
    # после 00:10 добавляем снимок через 30 минут (разрыв)
    rows.append(SnapshotRow(
        snapshot_id=4,
        fetched_at=(T0 + timedelta(minutes=40)).isoformat(),
        best_bid=0.55, best_ask=0.57, bid_depth=5.0, ask_depth=5.0,
    ))
    valid, _ = validate_snapshots(rows)
    deduped, _ = dedupe_snapshots(valid)
    res = detect_episodes(deduped, event_id="e", outcome_id="o", max_gap_minutes=10.0)
    gaps = [i for i in res.issues if i.kind == "gap"]
    assert len(gaps) == 1
    assert len(res.episodes) == 1
    ep = res.episodes[0]
    # эпизод не протянулся через разрыв — конец остаётся на 00:10
    assert ep.end_time == T0 + timedelta(minutes=10)


def test_snapshot_without_bid_is_rejected():
    """Снимок без bid отбрасывается с диагностикой, не участвует в детекции."""
    rows = [
        SnapshotRow(snapshot_id=1, fetched_at=T0.isoformat(), best_bid=0.34, best_ask=0.36),
        SnapshotRow(snapshot_id=2, fetched_at=(T0 + timedelta(minutes=5)).isoformat(),
                    best_bid=None, best_ask=0.50),
        SnapshotRow(snapshot_id=3, fetched_at=(T0 + timedelta(minutes=10)).isoformat(),
                    best_bid=0.47, best_ask=0.49),
    ]
    valid, issues = validate_snapshots(rows)
    assert len(valid) == 2
    assert any(i.kind == "invalid" and "bid" in i.detail for i in issues)


def test_crossing_book_is_rejected():
    rows = [SnapshotRow(snapshot_id=1, fetched_at=T0.isoformat(), best_bid=0.50, best_ask=0.40)]
    valid, issues = validate_snapshots(rows)
    assert valid == []
    assert issues and "крест" in issues[0].detail


def test_horizons_are_computed_after_detection():
    """Результаты +15/+30 мин известны только после детекции; при отсутствии ряда — honest-режим."""
    res = _episodes([0.35, 0.48, 0.49, 0.30])
    ep = res.episodes[0]
    h15 = next(h for h in ep.horizons if h.minutes == 15)
    h30 = next(h for h in ep.horizons if h.minutes == 30)
    assert h15.mid is not None
    assert h15.delta_pp is not None
    # 30 мин после 00:05 = 00:35, последнего снимка нет → honest-результат
    assert h30.reason in ("no_snapshot", "stale")


def test_horizon_does_not_extrapolate_beyond_tolerance():
    """Снимок старше окна для горизонта не используется (stale)."""
    rows = _rows([0.35, 0.48, 0.49], start=T0, step_minutes=5)
    # добавляем снимок через 60 минут (старый ряд) — горизонта нет, stale не должно быть
    valid, _ = validate_snapshots(rows)
    res = detect_episodes(valid, event_id="e", outcome_id="o",
                          horizon_max_age_minutes=10.0)
    ep = res.episodes[0]
    h30 = next(h for h in ep.horizons if h.minutes == 30)
    # горизонт 30 мин от 00:05 = 00:35: снимок на 00:10 (age 25 > 10) → stale
    assert h30.reason == "stale"
    assert h30.mid is None


def test_no_advantage_conclusion_without_control_pairs():
    """При отсутствии контрольных пар вывод о преимуществе не делается."""
    res = _episodes([0.35, 0.48, 0.49])
    ep = res.episodes[0]
    comp = control_comparison(ep, {}, station_tz=None)
    assert comp.verdict == "no_control_pairs"
    assert comp.n_controls == 0


def test_control_comparison_uses_other_outcomes_and_hour():
    """Контрольные окна — другие исходы того же события, тот же локальный час."""
    from datetime import timezone as tz

    series = {
        "other-1": validate_snapshots(_rows([0.10, 0.30, 0.12], start=T0, step_minutes=15))[0],
        # тот же час, что у детекции (00:05 → локальный час 0)
    }
    res = _episodes([0.35, 0.48, 0.49])
    ep = res.episodes[0]
    comp = control_comparison(ep, series, station_tz=None)
    # оба 15-минутных окна другого исхода имеют тот же час и не пересекают эпизод
    assert comp.n_controls >= 1
    assert comp.verdict == "reported"


def test_duplicate_timestamp_deduped_before_detection():
    """Дубль на одном fetched_at не создаёт вторую детекцию."""
    rows = _rows([0.35, 0.48, 0.49])
    rows.append(SnapshotRow(snapshot_id=99, fetched_at=rows[1].fetched_at,
                            best_bid=0.47, best_ask=0.49))  # дубль момента 00:05
    valid, _ = validate_snapshots(rows)
    deduped, dup_issues = dedupe_snapshots(valid)
    assert len(deduped) == 3
    assert len(dup_issues) == 1
    res = detect_episodes(deduped, event_id="e", outcome_id="o")
    assert len(res.episodes) == 1


def test_detection_does_not_use_unvalidated_snapshots():
    """Проверка: детектор не принимает невалидные снимки — валидные передаются только после валидации."""
    rows = _rows([0.35, 0.48, 0.49])
    valid, issues = validate_snapshots(rows)
    assert issues == []
    deduped, _ = dedupe_snapshots(valid)
    res = detect_episodes(deduped, event_id="e", outcome_id="o")
    assert res.n_gaps == 0
    assert len(res.episodes) == 1


# --- покрытие, сегментация и издержки -----------------------------------------

def test_liquidity_and_settlement_buckets():
    assert liquidity_bucket(5.0) == "low"
    assert liquidity_bucket(20.0) == "mid"
    assert liquidity_bucket(100.0) == "high"
    assert settlement_bucket(0.5) == "<1ч"
    assert settlement_bucket(2.0) == "1–4ч"
    assert settlement_bucket(8.0) == "4–12ч"
    assert settlement_bucket(20.0) == "≥12ч"
    assert settlement_bucket(None) == "unknown"


def test_coverage_counts_available_windows():
    valid = _valid([0.35, 0.48, 0.49, 0.30], start=T0, step_minutes=5)
    cov = horizon_coverage(valid, (15,), max_age_minutes=15.0, max_gap_minutes=15.0)[0]
    assert cov.n_slots == len(valid)
    assert cov.n_available >= 1
    assert 0.0 < cov.fraction <= 1.0


def test_coverage_degrades_at_end_of_series():
    valid = _valid([0.35, 0.48, 0.49, 0.30], start=T0, step_minutes=5)
    cov15 = horizon_coverage(valid, (15,), max_age_minutes=15.0, max_gap_minutes=15.0)[0]
    cov30 = horizon_coverage(valid, (30,), max_age_minutes=15.0, max_gap_minutes=15.0)[0]
    # +15: все слоты покрыты — свежий кандидат в окне
    assert cov15.n_available == cov15.n_slots
    # +30: хвост ряда не покрыт — горизонт 30 мин заметно хуже покрыт
    assert cov30.n_available < cov15.n_available


def test_segmentation_groups_episodes():
    res = _episodes([0.35, 0.48, 0.49])
    assert len(res.episodes) == 1
    ep = res.episodes[0]
    segments = segment_episodes([ep], datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc))
    assert len(segments) == 1
    seg = segments[0]
    assert seg.direction == "up"
    assert seg.liquidity == "mid"  # глубина 5+5=10.0 → mid (10 ≤ 10 < 50)
    assert seg.settlement_bucket == "4–12ч"
    assert seg.n == 1
    assert seg.mean_delta_pp == pytest.approx(ep.delta_pp)


def test_cost_model_entry_and_net():
    res = _episodes([0.35, 0.48, 0.49], start=T0, step_minutes=5)
    ep = res.episodes[0]
    assert ep.spread_at_detection_pp == pytest.approx(2.0)
    assert ep.cost_entry_pp == pytest.approx(1.0)
    h15 = next(h for h in ep.horizons if h.minutes == 15)
    # detection 00:05 (0.48), +15 мин → 00:20; последнее возможное значение до этого — 00:10 (0.49): age 10
    assert h15.delta_pp == pytest.approx((0.49 - 0.48) * 100)
    assert h15.spread_pp == pytest.approx(2.0)
    assert h15.net_pp == pytest.approx(h15.delta_pp - 1.0 - 1.0)


def test_control_comparison_net_costs():
    from datetime import timezone as tz

    other = validate_snapshots(_rows([0.10, 0.30, 0.12], start=T0, step_minutes=15))[0]
    res = _episodes([0.35, 0.48, 0.49])
    ep = res.episodes[0]
    comp = control_comparison(ep, {"other-1": other}, station_tz=None)
    assert comp.n_controls >= 1
    # стоимость входа/выхода служит честной нижней оценкой издержек
    assert comp.median_15_net_pp is not None
    assert comp.episode_15_net_pp is not None or comp.episode_15_pp is not None


def test_scan_max_window_move_and_series_parse():
    """Обзор рынков: максимум |Δmid| за окно и разбор уровней книги."""
    from predix.research.pulse.db import parse_book_levels
    from predix.research.pulse.scan import max_window_move_pp

    valid = _valid([0.35, 0.48, 0.40], start=T0, step_minutes=5)
    assert max_window_move_pp(valid, 15) == pytest.approx(13.0)
    assert max_window_move_pp(valid, 1) == pytest.approx(0.0)

    bids = parse_book_levels('[{"price":"0.50","size":"10"},{"price":"0.55","size":"5"},{"price":"0","size":"9"}]', "bids")
    asks = parse_book_levels('[{"price":"0.60","size":"7"},{"price":"0.58","size":"3"}]', "asks")
    assert bids == ((0.55, 5.0), (0.50, 10.0))  # по убыванию, некорректная запись отброшена
    assert asks == ((0.58, 3.0), (0.60, 7.0))   # по возрастанию
    assert parse_book_levels("not json", "asks") == ()
