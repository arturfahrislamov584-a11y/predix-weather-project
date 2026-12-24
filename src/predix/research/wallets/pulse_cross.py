"""Сопоставление сигнальных окон 03 Wallet Analysis с эпизодами 02 Market Pulse.

Чистые функции: обе стороны заданы списками словарей (эпизоды Pulse, справочник
исходов, сделки). Модуль не читает базу.

Правило сопоставления (см. projects/03-wallet-analysis/INTEGRATION.md):
- пространство соответствия — (event_id, token_id, окно);
- привязка эпизода Pulse к токену исхода — по (event_id, outcome_id, token_id) в
  справочнике исходов (token_yes/token_no); эпизод Pulse строится по YES-токену;
- временная привязка:
  - ``detection_window`` (по умолчанию): окно 03, содержащее момент обнаружения
    ``detection_time`` эпизода (снимки Pulse 10–15 мин, момент «до открытия»);
  - ``start_window``: окно 03, содержащее ``start_time`` (начало всплеска);
  - ``any_overlap``: любое сигнальное окно токена, перекрывающее
    [start_time, end_time];
- окно 03 — непересекающиеся окна периода от начала первой сделки
  (та же разметка, что ``stability_analysis``);
- пересечение обозначает, что сигнал 03 загорается внутри эпизода Pulse, а не
  подтверждает его как второй независимый сигнал.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Mapping, Sequence

from .analysis import Trade, parse_iso
from .stability import (
    DEFAULT_WINDOW_MINUTES,
    MIN_BUY_FILLS,
    classify_outcome_window,
    window_index,
)

ANCHOR_DETECTION = "detection_window"
ANCHOR_START = "start_window"
ANCHOR_OVERLAP = "any_overlap"
ANCHORS = (ANCHOR_DETECTION, ANCHOR_START, ANCHOR_OVERLAP)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_utc(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    try:
        return parse_iso(str(value))
    except ValueError:
        return None


def outcome_tokens_from_rows(outcomes: Sequence[Mapping]) -> dict[tuple[str, str], dict]:
    """Справочник (event_id, outcome_id) -> {token_yes, token_no, label}.

    Строки таблицы outcomes; маркетплейс-буквенные токены ценятся только если
    они есть в записи.
    """
    out: dict[tuple[str, str], dict] = {}
    for row in outcomes:
        ev, oid = row.get("event_id"), row.get("outcome_id")
        if ev is None or oid is None:
            continue
        out[(str(ev), str(oid))] = {
            "token_yes": (str(row["token_yes"]) if row.get("token_yes") else None),
            "token_no": (str(row["token_no"]) if row.get("token_no") else None),
            "label": row.get("label"),
            "condition_id": (str(row["condition_id"]) if row.get("condition_id") else None),
        }
    return out


def _dedupe(trades: Sequence[Trade]) -> list[Trade]:
    seen: set[tuple] = set()
    kept: list[Trade] = []
    for t in trades:
        key = t.row_key
        if key in seen:
            continue
        seen.add(key)
        kept.append(t)
    return kept


def _outcome_groups(trades: Sequence[Trade]) -> dict[str, list[Trade]]:
    groups: dict[str, list[Trade]] = {}
    for t in trades:
        groups.setdefault(f"{t.condition_id or '?'}|{t.token_id or '?'}", []).append(t)
    return groups


def wallet_signal_windows(
    trades: Sequence[Trade],
    *,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    min_fills: int = MIN_BUY_FILLS,
) -> dict[tuple[str, str], dict]:
    """Сигнальные окна 03: (window_start_iso, token_id) -> описание окна."""
    if not trades:
        return {}
    span = window_minutes * 60
    first_ts = min(t.traded_at_ts for t in trades)
    start_epoch = (first_ts // span) * span
    by_win: dict[int, list[Trade]] = {}
    for t in trades:
        by_win.setdefault(window_index(t.traded_at_ts, start_epoch, span), []).append(t)
    out: dict[tuple[str, str], dict] = {}
    for idx in sorted(by_win):
        deduped = _dedupe(by_win[idx])
        w_start = start_epoch + idx * span
        w_end = w_start + span
        ws = iso_z(datetime.fromtimestamp(w_start, tz=timezone.utc))
        we = iso_z(datetime.fromtimestamp(w_end, tz=timezone.utc))
        for key, group in _outcome_groups(deduped).items():
            metrics, cls = classify_outcome_window(group, min_fills=min_fills)
            if cls != "signal" or not metrics:
                continue
            token = group[0].token_id or ""
            out[(ws, token)] = {
                "window_start": ws,
                "window_end": we,
                "window_index": idx,
                "event_id": group[0].event_id,
                "condition_id": group[0].condition_id,
                "token_id": token,
                "outcome_id": group[0].outcome_id,
                "outcome_label": group[0].outcome_label,
                "source_key": key,
                "n_buys": metrics["n_buys"],
                "top_buyer_share": metrics["top_buyer_share"],
                "move_pct": metrics["move_pct"],
            }
    return out


def _classify_token_window(
    trades: Sequence[Trade],
    token_id: str,
    w_start: int,
    w_end: int,
    *,
    min_fills: int,
) -> str | None:
    inside = [t for t in trades if w_start <= t.traded_at_ts < w_end and (t.token_id or "") == token_id]
    if not inside:
        return None
    _, cls = classify_outcome_window(_dedupe(inside), min_fills=min_fills)
    return cls


def _empty_result(anchor: str, window_minutes: int, min_fills: int, episodes) -> dict:
    counts = {k: 0 for k in ("signal", "price_shock", "neutral", "too_few", "no_window")}
    counts["episodes_total"] = len(episodes)
    return {
        "anchor": anchor,
        "window_minutes": window_minutes,
        "min_fills": min_fills,
        "episodes_total": len(episodes),
        "counts": counts,
        "episode_rows": [],
        "signal_windows": [],
        "signal_outcomes": [],
    }


def match_pulse_episodes(
    trades: Sequence[Trade],
    episodes: Sequence[Mapping],
    *,
    outcome_tokens: Mapping[tuple[str, str], Mapping] | None = None,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    min_fills: int = MIN_BUY_FILLS,
    anchor: str = ANCHOR_DETECTION,
) -> dict:
    """Сопоставить эпизоды Pulse с сигнальными окнами Wallet Analysis.

    ``episodes`` — словари: event_id, outcome_id, episode_id, direction,
    start_time, detection_time, end_time, delta_pp. ``token_id`` может быть
    задан явно; иначе берётся ``token_yes`` по (event_id, outcome_id) из
    ``outcome_tokens``.
    """
    if anchor not in ANCHORS:
        raise ValueError(f"unknown anchor: {anchor}")
    trades = list(trades)
    if not trades:
        return _empty_result(anchor, window_minutes, min_fills, episodes)

    span = window_minutes * 60
    first_ts = min(t.traded_at_ts for t in trades)
    start_epoch = (first_ts // span) * span
    signal_map = wallet_signal_windows(trades, window_minutes=window_minutes, min_fills=min_fills)

    episode_rows: list[dict] = []
    for ep in episodes:
        ev = ep.get("event_id")
        oid = ep.get("outcome_id")
        token = ep.get("token_id")
        ref: Mapping = {}
        if outcome_tokens is not None:
            ref = outcome_tokens.get((str(ev), str(oid))) or {}
        if token is None and outcome_tokens is not None:
            token = ref.get("token_yes")
        det = _to_utc(ep.get("detection_time"))
        start = _to_utc(ep.get("start_time"))
        end = _to_utc(ep.get("end_time"))
        row = {
            "event_id": ev,
            "outcome_id": oid,
            "outcome_label": ep.get("outcome_label") or ref.get("label"),
            "token_id": token,
            "episode_id": ep.get("episode_id"),
            "direction": ep.get("direction"),
            "delta_pp": ep.get("delta_pp"),
            "start_time": iso_z(start) if start else ep.get("start_time"),
            "detection_time": iso_z(det) if det else ep.get("detection_time"),
            "end_time": iso_z(end) if end else ep.get("end_time"),
            "window_start": None,
            "window_end": None,
            "wallet_class": None,
            "wallet_signal": False,
            "overlap_signal_windows": 0,
        }
        if token:
            if anchor == ANCHOR_OVERLAP:
                if start is not None and end is not None:
                    s_ts, e_ts = int(start.timestamp()), int(end.timestamp())
                    hits = [
                        info for (ws, tok), info in signal_map.items()
                        if tok == token
                        and int(parse_iso(info["window_start"]).timestamp()) < e_ts
                        and int(parse_iso(info["window_end"]).timestamp()) > s_ts
                    ]
                else:
                    hits = []
                row["overlap_signal_windows"] = len(hits)
                if hits:
                    first = sorted(hits, key=lambda x: x["window_start"])[0]
                    row["window_start"] = first["window_start"]
                    row["window_end"] = first["window_end"]
                    row["wallet_class"] = "signal"
                    row["wallet_signal"] = True
                elif start is not None:
                    idx = (int(start.timestamp()) - start_epoch) // span
                    w_start, w_end = start_epoch + idx * span, start_epoch + (idx + 1) * span
                    row["window_start"] = iso_z(datetime.fromtimestamp(w_start, tz=timezone.utc))
                    row["window_end"] = iso_z(datetime.fromtimestamp(w_end, tz=timezone.utc))
                    row["wallet_class"] = _classify_token_window(trades, token, w_start, w_end, min_fills=min_fills)
            else:
                ts_anchor = det if anchor == ANCHOR_DETECTION else start
                if ts_anchor is None:
                    ts_anchor = det or start
                if ts_anchor is not None:
                    idx = (int(ts_anchor.timestamp()) - start_epoch) // span
                    w_start, w_end = start_epoch + idx * span, start_epoch + (idx + 1) * span
                    ws = iso_z(datetime.fromtimestamp(w_start, tz=timezone.utc))
                    we = iso_z(datetime.fromtimestamp(w_end, tz=timezone.utc))
                    row["window_start"] = ws
                    row["window_end"] = we
                    info = signal_map.get((ws, token))
                    if info:
                        row["wallet_class"] = "signal"
                        row["wallet_signal"] = True
                    else:
                        row["wallet_class"] = _classify_token_window(
                            trades, token, w_start, w_end, min_fills=min_fills
                        )
        episode_rows.append(row)

    counts: Counter[str] = Counter()
    for cls_name in (
        "signal",
        "price_shock",
        "neutral",
        "too_few",
        "no_window",
        "episodes_total",
        "episodes_with_wallet_signal",
        "episodes_without_wallet_signal",
        "episodes_without_trades_window",
    ):
        counts[cls_name] = 0
    for r in episode_rows:
        counts["episodes_total"] += 1
        counts[r["wallet_class"] or "no_window"] += 1
        if r["wallet_signal"]:
            counts["episodes_with_wallet_signal"] += 1
        else:
            counts["episodes_without_wallet_signal"] += 1
        if r["wallet_class"] is None:
            counts["episodes_without_trades_window"] += 1
    counts["signal_windows_total"] = len(signal_map)
    counts["signal_outcomes_total"] = len({(v["event_id"], v["condition_id"], v["token_id"]) for v in signal_map.values()})

    signal_outcome_rows = [
        {
            "event_id": v["event_id"],
            "condition_id": v["condition_id"],
            "token_id": v["token_id"],
            "outcome_id": v["outcome_id"],
            "outcome_label": v["outcome_label"],
            "window_start": k[0],
            "window_end": v["window_end"],
            "n_buys": v["n_buys"],
            "top_buyer_share": v["top_buyer_share"],
            "move_pct": v["move_pct"],
        }
        for k, v in sorted(signal_map.items(), key=lambda kv: (kv[0][0], -float(kv[1]["move_pct"] or 0)))
    ]
    return {
        "anchor": anchor,
        "window_minutes": window_minutes,
        "min_fills": min_fills,
        "episodes_total": len(episode_rows),
        "counts": dict(counts),
        "episode_rows": episode_rows,
        "signal_windows": sorted(signal_map.keys()),
        "signal_outcomes": signal_outcome_rows,
    }


def reverse_signal_overlap(
    trades: Sequence[Trade],
    episodes: Sequence[Mapping],
    *,
    outcome_tokens: Mapping[tuple[str, str], Mapping] | None = None,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
    min_fills: int = MIN_BUY_FILLS,
    period_start: datetime | str | None = None,
) -> dict:
    """Обратная проверка: сигнальные окна 03 в токенах, покрытых эпизодами 02.

    Считает, сколько сигнальных окон 03 (``signal``) приходится на YES-токены
    исходов, для которых 02 нашёл эпизоды, и сколько из них пересекаются с
    интервалом [start_time, end_time] хотя бы одного эпизода. ``period_start``
    (необязательно) ограничивает окна периодом снимков 02 (окно должно
    заканчиваться позже начала периода).
    """
    trades = list(trades)
    if not trades:
        return {
            "signal_windows_total": 0,
            "covered_tokens": 0,
            "signal_windows_in_covered_tokens": 0,
            "signal_windows_overlapping_episodes": 0,
            "in_pulse_period": None,
        }
    signal_map = wallet_signal_windows(trades, window_minutes=window_minutes, min_fills=min_fills)

    covered_tokens: set[str] = set()
    episodes_by_token: dict[str, list[tuple[int, int]]] = {}
    for ep in episodes:
        token = ep.get("token_id")
        if token is None and outcome_tokens is not None:
            ref = outcome_tokens.get((str(ep.get("event_id")), str(ep.get("outcome_id")))) or {}
            token = ref.get("token_yes")
        if not token:
            continue
        covered_tokens.add(token)
        s = _to_utc(ep.get("start_time"))
        e = _to_utc(ep.get("end_time")) or s
        d = _to_utc(ep.get("detection_time"))
        if s is None and d is not None:
            s = d
        if e is None and d is not None:
            e = d
        if s is None or e is None:
            continue
        episodes_by_token.setdefault(token, []).append((int(s.timestamp()), int(e.timestamp())))

    p_start = _to_utc(period_start) if period_start is not None else None
    p_start_ts = int(p_start.timestamp()) if p_start is not None else None

    def _counts(map_items) -> tuple[int, int, int]:
        total = in_covered = overlapping = 0
        for (ws, token), info in map_items:
            total += 1
            if token not in covered_tokens:
                continue
            in_covered += 1
            w_s = int(parse_iso(info["window_start"]).timestamp())
            w_e = int(parse_iso(info["window_end"]).timestamp())
            for s_ts, e_ts in episodes_by_token.get(token, []):
                if w_s < e_ts and w_e > s_ts:
                    overlapping += 1
                    break
        return total, in_covered, overlapping

    items = sorted(signal_map.items())
    total, in_covered, overlapping = _counts(items)
    in_period = None
    if p_start_ts is not None:
        period_items = [
            (k, v) for k, v in items
            if int(parse_iso(v["window_end"]).timestamp()) > p_start_ts
        ]
        p_total, p_cov, p_ovl = _counts(period_items)
        in_period = {
            "period_start": iso_z(p_start),
            "signal_windows_total": p_total,
            "signal_windows_in_covered_tokens": p_cov,
            "signal_windows_overlapping_episodes": p_ovl,
        }
    return {
        "signal_windows_total": total,
        "covered_tokens": len(covered_tokens),
        "signal_windows_in_covered_tokens": in_covered,
        "signal_windows_overlapping_episodes": overlapping,
        "in_pulse_period": in_period,
    }
