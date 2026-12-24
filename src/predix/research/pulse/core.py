"""Детектор ценовых эпизодов (Market Pulse).

Чистые функции: принимают отсортированный по времени ряд снимков YES и параметры,
возвращают эпизоды и проблемы ряда. Ввод/вывод — в __main__.py, данные — в db.py.

Схема проверки по README: снимки YES → проверка времени и полноты книги → ряд
середин спреда → порог изменения → объединение повторов одного всплеска →
контрольные интервалы → отчёт о направлении.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

DEFAULT_THRESHOLD_PP = 10.0
DEFAULT_WINDOW_MINUTES = 15
DEFAULT_MAX_GAP_MINUTES = 15.0
DEFAULT_MERGE_GAP_MINUTES = 15.0
DEFAULT_HORIZONS_MINUTES = (15, 30)
DEFAULT_HORIZON_MAX_AGE_MINUTES = 15.0


def parse_utc(value) -> datetime | None:
    """Парсинг 'YYYY-MM-DDTHH:MM:SSZ' (UTC) и ISO-строки; None при неуспехе."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_price(value) -> float | None:
    """Жёсткий разбор цены в диапазоне (0, 1]; всё остальное — None."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


@dataclass(frozen=True)
class SnapshotRow:
    """Сырый снимок YES. best_bid/best_ask могут быть None или строками.

    bids/asks — уровни книги ((price, size), ...): bid по убыванию цены, ask по возрастанию.
    Пустой кортеж означает, что книга не записана (BBO без уровней или старый формат).
    """
    snapshot_id: int | None
    fetched_at: datetime | str | None
    best_bid: float | str | None
    best_ask: float | str | None
    bid_depth: float = 0.0
    ask_depth: float = 0.0
    kind: str | None = None
    bids: tuple = ()
    asks: tuple = ()


@dataclass(frozen=True)
class ValidSnapshot:
    snapshot_id: int | None
    fetched_at: datetime
    best_bid: float
    best_ask: float
    mid: float
    spread: float
    bid_depth: float
    ask_depth: float
    kind: str | None
    bids: tuple = ()
    asks: tuple = ()


@dataclass(frozen=True)
class Issue:
    kind: str  # 'invalid' | 'duplicate' | 'gap'
    time: datetime | None
    detail: str


@dataclass(frozen=True)
class HorizonResult:
    minutes: int
    mid: float | None
    delta_pp: float | None
    age_minutes: float | None
    spread_pp: float | None = None
    net_pp: float | None = None
    # 'ok' | 'no_snapshot' | 'stale' | 'gap_spanned'
    reason: str = "ok"


@dataclass
class ControlComparison:
    n_controls: int
    median_15_pp: float | None
    median_30_pp: float | None
    episode_15_pp: float | None
    episode_30_pp: float | None
    episode_reasons: str  # например 'ok,gap_spanned'
    verdict: str  # 'no_control_pairs' или 'reported' — вывод о преимуществе не делаем
    episode_15_net_pp: float | None = None
    episode_30_net_pp: float | None = None
    median_15_net_pp: float | None = None
    median_30_net_pp: float | None = None


@dataclass
class Episode:
    episode_id: str
    event_id: str
    outcome_id: str
    direction: str  # 'up' | 'down'
    start_time: datetime
    detection_time: datetime
    end_time: datetime
    before_mid: float
    detection_mid: float
    peak_mid: float
    delta_pp: float
    extent_pp: float
    spread_before_pp: float
    spread_after_pp: float
    bid_at_detection: float
    ask_at_detection: float
    spread_at_detection_pp: float
    depth_at_detection: float
    cost_entry_pp: float = 0.0
    snapshot_id_start: int | None = None
    snapshot_id_detection: int | None = None
    snapshot_id_end: int | None = None
    horizons: list[HorizonResult] = field(default_factory=list)
    control: ControlComparison | None = None


@dataclass
class DetectionResult:
    episodes: list[Episode]
    issues: list[Issue]
    n_in: int
    n_gaps: int


def validate_snapshots(rows) -> tuple[list[ValidSnapshot], list[Issue]]:
    """Проверка обеих сторон книги и корректности цены.

    Снимок считается валидным только при двусторонней книге: оба уровня (bid и ask)
    присутствуют, конечны, положительны, в диапазоне (0..1), bid <= ask.
    """
    valid: list[ValidSnapshot] = []
    issues: list[Issue] = []
    for row in rows:
        ts = parse_utc(row.fetched_at)
        label = f"snapshot {row.snapshot_id}" if row.snapshot_id is not None else "snapshot"
        if ts is None:
            issues.append(Issue("invalid", None, f"{label}: не удалось распарсить fetched_at"))
            continue
        bid = parse_price(row.best_bid)
        ask = parse_price(row.best_ask)
        if bid is None and ask is None:
            issues.append(Issue("invalid", ts, f"{label}: нет ни bid, ни ask"))
            continue
        if bid is None:
            issues.append(Issue("invalid", ts, f"{label}: потеряно bid (best_bid)"))
            continue
        if ask is None:
            issues.append(Issue("invalid", ts, f"{label}: потеряно ask (best_ask)"))
            continue
        if bid <= 0 or ask <= 0:
            issues.append(Issue("invalid", ts, f"{label}: цены неположительные (bid={bid}, ask={ask})"))
            continue
        if bid > 1 or ask > 1:
            issues.append(Issue("invalid", ts, f"{label}: цена вне диапазона (0..1): bid={bid}, ask={ask}"))
            continue
        if bid > ask:
            issues.append(Issue("invalid", ts, f"{label}: крест книги (bid={bid} > ask={ask})"))
            continue
        spread = ask - bid
        mid = (bid + ask) / 2.0
        valid.append(ValidSnapshot(
            snapshot_id=row.snapshot_id, fetched_at=ts,
            best_bid=bid, best_ask=ask, mid=mid, spread=spread,
            bid_depth=float(row.bid_depth or 0.0), ask_depth=float(row.ask_depth or 0.0),
            kind=row.kind, bids=tuple(row.bids or ()), asks=tuple(row.asks or ()),
        ))
    return valid, issues


def dedupe_snapshots(valid) -> tuple[list[ValidSnapshot], list[Issue]]:
    """Дубль = один и тот же момент fetched_at. Оставляем первый снимок."""
    seen: set = set()
    out: list[ValidSnapshot] = []
    issues: list[Issue] = []
    for s in valid:
        if s.fetched_at in seen:
            issues.append(Issue(
                "duplicate", s.fetched_at,
                f"дубль снимка на {s.fetched_at.isoformat()} — оставлен первый",
            ))
            continue
        seen.add(s.fetched_at)
        out.append(s)
    return out, issues


def find_horizon_snapshot(valid, detection_snapshot, minutes, horizon_max_age_minutes, max_gap_minutes):
    """Снимок для горизонта +minutes после снимка обнаружения.

    Возвращает (snap | None, age_minutes | None, reason):
    'ok' | 'gap_spanned' (снимок есть, но ряд между детекцией и им прерван) |
    'stale' | 'no_snapshot'. Единая логика для горизонтов и модели исполнения.
    """
    if detection_snapshot is None:
        return None, None, "no_snapshot"
    target = detection_snapshot.fetched_at + timedelta(minutes=minutes)
    candidates = [s for s in valid if s.fetched_at <= target]
    if not candidates:
        return None, None, "no_snapshot"
    snap = candidates[-1]
    age = (target - snap.fetched_at).total_seconds() / 60
    if age > horizon_max_age_minutes:
        return None, age, "stale"
    if _gap_between(valid, detection_snapshot, snap, max_gap_minutes):
        return snap, age, "gap_spanned"
    return snap, age, "ok"


def _close_open_episode(build, event_id, outcome_id, valid, horizon_minutes_list, horizon_max_age, max_gap_minutes):
    detection_snapshot = build["detection_snapshot"]
    entry_cost_pp = detection_snapshot.spread * 100 / 2.0
    horizons: list[HorizonResult] = []
    for m in horizon_minutes_list:
        snap, age, reason = find_horizon_snapshot(
            valid, detection_snapshot, m, horizon_max_age, max_gap_minutes
        )
        if reason in ("no_snapshot", "stale"):
            horizons.append(HorizonResult(
                m, None, None, age if reason == "stale" else None, None, None, reason,
            ))
            continue
        delta_pp = (snap.mid - build["detection_mid"]) * 100
        exit_cost_pp = snap.spread * 100 / 2.0
        net_pp = delta_pp - entry_cost_pp - exit_cost_pp
        horizons.append(HorizonResult(m, snap.mid, delta_pp, age, snap.spread * 100, net_pp, reason))

    ep = Episode(
        episode_id="",
        event_id=event_id,
        outcome_id=outcome_id,
        direction=build["direction"],
        start_time=build["start_time"],
        detection_time=build["detection_time"],
        end_time=build["end_time"],
        before_mid=build["before_mid"],
        detection_mid=build["detection_mid"],
        peak_mid=build["peak_mid"],
        delta_pp=(build["detection_mid"] - build["before_mid"]) * 100,
        extent_pp=(build["peak_mid"] - build["before_mid"]) * 100,
        spread_before_pp=build["before_spread"] * 100,
        spread_after_pp=detection_snapshot.spread * 100,
        bid_at_detection=detection_snapshot.best_bid,
        ask_at_detection=detection_snapshot.best_ask,
        spread_at_detection_pp=detection_snapshot.spread * 100,
        depth_at_detection=detection_snapshot.bid_depth + detection_snapshot.ask_depth,
        cost_entry_pp=entry_cost_pp,
        snapshot_id_start=build["start_snapshot"].snapshot_id,
        snapshot_id_detection=detection_snapshot.snapshot_id,
        snapshot_id_end=build["end_snapshot"].snapshot_id,
        horizons=horizons,
    )
    return ep


def _gap_between(valid, start: ValidSnapshot | None, end: ValidSnapshot | None, max_gap_minutes: float) -> bool:
    """Есть ли разрыв ряда между двумя снимками (гранично и строго)."""
    if start is None or end is None:
        return False
    lo, hi = (start, end) if start.fetched_at <= end.fetched_at else (end, start)
    prev: ValidSnapshot | None = None
    for s in valid:
        if lo.fetched_at <= s.fetched_at <= hi.fetched_at:
            if prev is not None and (s.fetched_at - prev.fetched_at).total_seconds() / 60 > max_gap_minutes:
                return True
            prev = s
    return False


def window_delta_net(
    series,
    start: ValidSnapshot,
    horizon_minutes: int,
    max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES,
    max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES,
) -> tuple[float, float] | None:
    """(Δmid, net) за окно horizon_minutes от снимка start; None если горизонт недоступен.

    Единая формула для контрольных окон и модели: Δ = (mid_end - mid_start)·100,
    издержки = (spread_start + spread_end)/2·100, net = Δ − издержки.
    Ряд должен быть отсортирован по времени (как в detect_episodes/control_comparison).
    """
    snap, _age, reason = find_horizon_snapshot(
        series, start, horizon_minutes, max_age_minutes, max_gap_minutes
    )
    if reason != "ok" or snap is None:
        return None
    delta = (snap.mid - start.mid) * 100.0
    cost_pp = (start.spread + snap.spread) / 2.0 * 100.0
    return delta, delta - cost_pp


def detect_episodes(
    valid,
    *,
    event_id: str,
    outcome_id: str,
    threshold_pp: float = DEFAULT_THRESHOLD_PP,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    merge_gap_minutes: float = DEFAULT_MERGE_GAP_MINUTES,
    max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES,
    horizons_minutes: tuple[int, ...] = DEFAULT_HORIZONS_MINUTES,
    horizon_max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES,
) -> DetectionResult:
    """Строит ряд середин спреда, находит пороговые скачки и объединяет повторы.

    Правила:
    - trigger: есть снимок j внутри window_minutes от снимка i, |Δmid| >= threshold_pp.
      Берётся наиболее свежий j (наиболее близкий к i) — начало всплеска не жёстко привязано.
    - эпизода: повторные срабатывания одного направления, разделенные не более
      merge_gap_minutes, объединяются в один эпизод. Момент обнаружения — момент
      первого срабатывания; будущие снимки его не меняют.
    - разрыв ряда: сравнение не пересекает разрыв; эпизод закрывается на разрыве.
    - горизонтальные значения +15/+30 мин вычисляются только после детекции.
    """
    rows = sorted(valid, key=lambda s: s.fetched_at)
    issues: list[Issue] = []
    episodes: list[Episode] = []
    open_build: dict | None = None
    contiguous_start = 0

    def finalize(build) -> Episode:
        return _close_open_episode(
            build, event_id, outcome_id, rows,
            horizons_minutes, horizon_max_age_minutes, max_gap_minutes,
        )

    for i in range(1, len(rows)):
        gap = (rows[i].fetched_at - rows[i - 1].fetched_at).total_seconds() / 60
        if gap > max_gap_minutes:
            issues.append(Issue(
                "gap", rows[i - 1].fetched_at,
                f"разрыв ряда: {gap:.1f} мин между снимками ({rows[i-1].fetched_at.isoformat()} → {rows[i].fetched_at.isoformat()})",
            ))
            if open_build is not None:
                episodes.append(finalize(open_build))
                open_build = None
            contiguous_start = i

        trigger = None
        for j in range(contiguous_start, i):
            span = (rows[i].fetched_at - rows[j].fetched_at).total_seconds() / 60
            if span <= 0 or span > window_minutes:
                continue
            delta = rows[i].mid - rows[j].mid
            if abs(delta) < threshold_pp / 100.0:
                continue
            trigger = (j, delta, "up" if delta > 0 else "down")

        if trigger is None:
            continue
        j, delta, direction = trigger
        if (
            open_build is not None
            and open_build["direction"] == direction
            and (rows[i].fetched_at - open_build["last_trigger_time"]).total_seconds() / 60 <= merge_gap_minutes
        ):
            open_build["end_time"] = rows[i].fetched_at
            open_build["end_snapshot"] = rows[i]
            open_build["last_trigger_time"] = rows[i].fetched_at
            if direction == "up" and rows[i].mid > open_build["peak_mid"]:
                open_build["peak_mid"] = rows[i].mid
            elif direction == "down" and rows[i].mid < open_build["peak_mid"]:
                open_build["peak_mid"] = rows[i].mid
            continue
        if open_build is not None:
            episodes.append(finalize(open_build))
        open_build = {
            "direction": direction,
            "start_time": rows[j].fetched_at,
            "detection_time": rows[i].fetched_at,
            "end_time": rows[i].fetched_at,
            "before_mid": rows[j].mid,
            "detection_mid": rows[i].mid,
            "peak_mid": rows[i].mid,
            "before_spread": rows[j].spread,
            "start_snapshot": rows[j],
            "detection_snapshot": rows[i],
            "end_snapshot": rows[i],
            "last_trigger_time": rows[i].fetched_at,
        }

    if open_build is not None:
        episodes.append(finalize(open_build))

    for idx, ep in enumerate(episodes, start=1):
        ep.episode_id = f"E{idx}"

    return DetectionResult(
        episodes=episodes,
        issues=issues,
        n_in=len(rows),
        n_gaps=sum(1 for x in issues if x.kind == "gap"),
    )


def control_comparison(
    episode: Episode,
    feed_by_outcome: dict[str, list[ValidSnapshot]],
    *,
    station_tz=None,
    horizons_minutes: tuple[int, ...] = DEFAULT_HORIZONS_MINUTES,
    max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES,
    max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES,
) -> ControlComparison:
    """Сравнение эпизода с контрольными окнами того же события.

    Контроль = то же событие (одна станция, одна дата расчёта), другие исходы,
    окна [t, t+15 мин] и [t, t+30 мин] с тем же локальным часом, что у обнаружения.
    Окна, пересекающие длительность эпизода, отбрасываются.

    Вывода о преимуществе не делается: контрольные пары могут отсутствовать.
    """
    detection_hour = None
    if station_tz is not None:
        detection_hour = episode.detection_time.astimezone(station_tz).hour
    deltas_15: list[float] = []
    deltas_30: list[float] = []
    nets_15: list[float] = []
    nets_30: list[float] = []
    for oid, series in feed_by_outcome.items():
        if oid == episode.outcome_id:
            continue
        series = sorted(series, key=lambda s: s.fetched_at)
        for idx, start in enumerate(series):
            if detection_hour is not None and start.fetched_at.astimezone(station_tz).hour != detection_hour:
                continue
            start_end = start.fetched_at + timedelta(minutes=15)
            if start.fetched_at < episode.end_time and start_end > episode.start_time:
                continue
            for horizon, bucket, net_bucket in ((15, deltas_15, nets_15), (30, deltas_30, nets_30)):
                if horizon not in horizons_minutes:
                    continue
                values = window_delta_net(series, start, horizon, max_age_minutes, max_gap_minutes)
                if values is None:
                    continue
                delta, net = values
                bucket.append(delta)
                net_bucket.append(net)

    def median(values):
        if not values:
            return None
        s = sorted(values)
        mid = len(s) // 2
        return s[mid] if len(s) % 2 == 1 else (s[mid - 1] + s[mid]) / 2

    reasons = [h.reason for h in episode.horizons]
    deltas_by_minutes = {h.minutes: h.delta_pp for h in episode.horizons}
    episode_15 = deltas_by_minutes.get(15)
    episode_30 = deltas_by_minutes.get(30)
    nets_by_minutes = {h.minutes: h.net_pp for h in episode.horizons}
    verdict = "no_control_pairs" if not deltas_15 else "reported"
    return ControlComparison(
        n_controls=len(deltas_15),
        median_15_pp=median(deltas_15),
        median_30_pp=median(deltas_30),
        episode_15_pp=episode_15,
        episode_30_pp=episode_30,
        episode_reasons=",".join(reasons),
        verdict=verdict,
        episode_15_net_pp=nets_by_minutes.get(15),
        episode_30_net_pp=nets_by_minutes.get(30),
        median_15_net_pp=median(nets_15),
        median_30_net_pp=median(nets_30),
    )


@dataclass(frozen=True)
class CoverageResult:
    horizon_minutes: int
    n_slots: int
    n_available: int
    fraction: float  # доля слотов с валидным двусторонним снимком в горизонте


@dataclass(frozen=True)
class Segment:
    direction: str
    liquidity: str
    settlement_bucket: str
    n: int
    mean_delta_pp: float | None
    mean_extent_pp: float | None
    mean_horizon_15_delta_pp: float | None
    mean_horizon_30_delta_pp: float | None
    mean_net_15_pp: float | None


def horizon_coverage(rows, horizons_minutes=DEFAULT_HORIZONS_MINUTES, max_age_minutes: float = DEFAULT_HORIZON_MAX_AGE_MINUTES, max_gap_minutes: float = DEFAULT_MAX_GAP_MINUTES):
    """Покрытие двусторонних котировок на интервалах 15 и 30 минут.

    Для каждого снимка t проверяется, существует ли кандидат-значение в окне
    [t, t + h]: ближайший снимок не позже t+h с возрастом не больше max_age_minutes
    и без разрыва ряда между t и кандидатом. Возвращает долю слотов с доступным
    горизонтом — честное покрытие, без экстраполяции.
    """
    series = sorted(rows, key=lambda s: s.fetched_at)
    out: list[CoverageResult] = []
    for h in horizons_minutes:
        n_avail = 0
        for start in series:
            target = start.fetched_at + timedelta(minutes=h)
            snap = None
            for s in series:
                if s.fetched_at <= target:
                    snap = s
            if snap is None:
                continue
            age = (target - snap.fetched_at).total_seconds() / 60
            if age > max_age_minutes:
                continue
            if _gap_between(series, start, snap, max_gap_minutes):
                continue
            n_avail += 1
        n = len(series)
        out.append(CoverageResult(h, n, n_avail, n_avail / n if n else 0.0))
    return out


def _mean(values):
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return sum(vals) / len(vals)


def liquidity_bucket(depth, thresholds=(10.0, 50.0)):
    if depth < thresholds[0]:
        return "low"
    if depth < thresholds[1]:
        return "mid"
    return "high"


def settlement_bucket(hours, buckets=((1.0, "<1ч"), (4.0, "1–4ч"), (12.0, "4–12ч"), (float("inf"), "≥12ч"))):
    if hours is None:
        return "unknown"
    for bound, label in buckets:
        if hours < bound:
            return label
    return "unknown"


def segment_episodes(episodes, event_end_at, liquidity_thresholds=(10.0, 50.0)):
    """Сегментация эпизодов по направлению, ликвидности и сроку до расчёта.

    Ликвидность — суммарная глубина лучшей части bid/ask в момент обнаружения.
    Срок до расчёта — локальные часы от момента обнаружения до конца события.
    """
    cells = {}
    for ep in episodes:
        direction = ep.direction
        liq = liquidity_bucket(ep.depth_at_detection, liquidity_thresholds)
        if event_end_at is None:
            hours = None
        else:
            hours = (event_end_at - ep.detection_time).total_seconds() / 3600.0
        sett = settlement_bucket(hours)
        key = (direction, liq, sett)
        cell = cells.setdefault(key, {
            "direction": direction, "liquidity": liq, "settlement_bucket": sett,
            "n": 0, "deltas": [], "extents": [], "h15": [], "h30": [], "net15": [],
        })
        cell["n"] += 1
        cell["deltas"].append(ep.delta_pp)
        cell["extents"].append(ep.extent_pp)
        h15 = next((h for h in ep.horizons if h.minutes == 15), None)
        h30 = next((h for h in ep.horizons if h.minutes == 30), None)
        if h15 and h15.delta_pp is not None:
            cell["h15"].append(h15.delta_pp)
        if h30 and h30.delta_pp is not None:
            cell["h30"].append(h30.delta_pp)
        if h15 and h15.net_pp is not None:
            cell["net15"].append(h15.net_pp)

    segments = []
    for key, cell in cells.items():
        segments.append(Segment(
            direction=cell["direction"],
            liquidity=cell["liquidity"],
            settlement_bucket=cell["settlement_bucket"],
            n=cell["n"],
            mean_delta_pp=_mean(cell["deltas"]),
            mean_extent_pp=_mean(cell["extents"]),
            mean_horizon_15_delta_pp=_mean(cell["h15"]),
            mean_horizon_30_delta_pp=_mean(cell["h30"]),
            mean_net_15_pp=_mean(cell["net15"]),
        ))
    segments.sort(key=lambda s: (s.direction, s.liquidity, s.settlement_bucket))
    return segments
