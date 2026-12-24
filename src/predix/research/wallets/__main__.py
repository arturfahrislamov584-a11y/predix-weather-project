"""Точка входа анализа концентрации покупок по адресам (03 «Wallet Analysis»).

Запуск из корня репозитория:
    .\\.venv\\Scripts\\python.exe -m predix.research.wallets
    .\\.venv\\Scripts\\python.exe -m predix.research.wallets --demo
    .\\.venv\\Scripts\\python.exe -m predix.research.wallets --db data/predix.db --window-minutes 30

По умолчанию читает реальные данные из data/predix.db только для чтения.
Если база отсутствует или пуста, выдаёт демонстрационный результат (явно помечен).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .analysis import (
    analyze,
    format_report,
    parse_iso,
    pulse_events,
    report_console_summary,
    row_to_trade,
    utcnow,
)
from .stability import stability_analysis
from .pulse_cross import (
    ANCHOR_DETECTION,
    ANCHORS,
    match_pulse_episodes,
    outcome_tokens_from_rows,
    reverse_signal_overlap,
)

DEFAULT_DB = Path("data/predix.db")
DEFAULT_OUT = Path("reports/research/wallets/README.md")
DEFAULT_PULSE_CONTROLS = Path("reports/research/pulse/cross-event-control-all.json")
DEFAULT_PULSE_FEED = Path("reports/research/pulse/feed.csv")
FETCH_LIMIT = 200
DEFAULT_PAGE_SIZE = 5000


def _parse_arg_dt(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"database not found: {db_path}")
    uri = "file:" + str(db_path.resolve()).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _load_real(db_path: Path, *, page_size: int = DEFAULT_PAGE_SIZE) -> tuple[list[dict], dict]:
    """Прочитать сделки (постранично, keyset по rowid) и справочник событий.

    Возвращает (rows, event_titles). Страницы фиксируются по MAX(rowid) на момент
    старта — чтение консистентно даже при параллельной записи. ``page_size <= 0``
    означает читать без разбиения на страницы.
    """
    conn = _open_readonly(db_path)
    try:
        max_rowid = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM market_trades").fetchone()[0]
        select_cols = (
            "rowid AS rid, trade_key, event_id, condition_id, token_id, side, size, price, "
            "traded_at_ts, wallet, fetched_at"
        )
        rows_raw: list[sqlite3.Row] = []
        if page_size <= 0:
            rows_raw = conn.execute(
                f"SELECT {select_cols} FROM market_trades WHERE rowid <= ? ORDER BY rowid",
                (max_rowid,),
            ).fetchall()
        else:
            last_rowid = 0
            while True:
                page = conn.execute(
                    f"SELECT {select_cols} FROM market_trades "
                    "WHERE rowid > ? AND rowid <= ? ORDER BY rowid LIMIT ?",
                    (last_rowid, max_rowid, page_size),
                ).fetchall()
                if not page:
                    break
                rows_raw.extend(page)
                last_rowid = page[-1]["rid"]
                if len(page) < page_size:
                    break
        events = {r["event_id"]: r["title"] for r in conn.execute("SELECT event_id, title FROM events")}
        outcomes = {}
        for r in conn.execute("SELECT condition_id, outcome_id, label FROM outcomes"):
            outcomes[r["condition_id"]] = {"outcome_id": r["outcome_id"], "label": r["label"]}
        rows = []
        for r in rows_raw:
            row = dict(r)
            o = outcomes.get(row["condition_id"]) or {}
            row["outcome_id"] = o.get("outcome_id")
            row["outcome_label"] = o.get("label")
            rows.append(row)
        return rows, events
    finally:
        conn.close()


def batch_evidence(rows: list[dict], *, fetch_limit: int = FETCH_LIMIT) -> dict[str, dict]:
    """Фактическая выгрузка по условию: сколько записей и батчей, сколько батчей на лимите.

    Батч — одна загрузка условия (``fetched_at``). Батч с числом записей, равным
    лимиту, означает, что выгрузка могла быть обрезана сверху. Это эмпирическая
    проверка, а не гарантия полноты истории.
    """
    by_cond_batch: dict[str, dict[str, int]] = {}
    for r in rows:
        cid = r.get("condition_id")
        if not cid:
            continue
        fetched_at = r.get("fetched_at") or "?"
        per_batch = by_cond_batch.setdefault(cid, {})
        per_batch[fetched_at] = per_batch.get(fetched_at, 0) + 1
    out: dict[str, dict] = {}
    for cid, batches in by_cond_batch.items():
        sizes = list(batches.values())
        out[cid] = {
            "rows": sum(sizes),
            "batches": len(sizes),
            "capped_batches": sum(1 for s in sizes if s >= fetch_limit),
            "max_batch_rows": max(sizes),
        }
    return out


def _events_titles(events: dict, report: dict) -> None:
    """Подставить названия событий из справочника, если они есть."""
    for evt in report["events"]:
        evt["title"] = events.get(evt["event_id"])


def _round_price(v) -> float | None:
    if v is None:
        return None
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def _load_market_price(db_path: Path, *, window_start: datetime, as_of_date: str) -> dict:
    """Цена по снимкам книг (best_bid) по временно́му интервалу окна.

    Возвращает словарь token_id -> {first, last, move_pct, n_snapshots}.
    Только агрегаты по времени; часть окна без снимков помечается честно.
    """
    conn = _open_readonly(db_path)
    try:
        start_str = window_start.strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = conn.execute(
            "SELECT token_id, fetched_at, best_bid FROM market_snapshots "
            "WHERE fetched_at >= ? AND fetched_at <= ?",
            (start_str, as_of_date),
        ).fetchall()
        by_token: dict[str, list] = {}
        for r in rows:
            by_token.setdefault(r["token_id"], []).append(r["best_bid"])
        out = {}
        for token_id, bids in by_token.items():
            bids = [b for b in bids if b is not None]
            if not bids:
                continue
            first_p, last_p = _round_price(bids[0]), _round_price(bids[-1])
            if first_p is None or last_p is None or first_p == 0:
                continue
            out[token_id] = {
                "first": first_p,
                "last": last_p,
                "move_pct": (last_p - first_p) / first_p,
                "n_snapshots": len(bids),
            }
        return out
    finally:
        conn.close()


def _load_outcomes_rows(db_path: Path) -> list[dict]:
    """Справочник исходов (event_id, outcome_id, condition_id, token_yes, token_no, label)."""
    conn = _open_readonly(db_path)
    try:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT event_id, outcome_id, condition_id, token_yes, token_no, label FROM outcomes"
            )
        ]
    finally:
        conn.close()


def _snapshot_period(db_path: Path) -> tuple[datetime | None, datetime | None]:
    conn = _open_readonly(db_path)
    try:
        row = conn.execute("SELECT min(fetched_at) mn, max(fetched_at) mx FROM market_snapshots").fetchone()
        out = []
        for value in (row["mn"], row["mx"]):
            try:
                out.append(_parse_arg_dt(value) if value else None)
            except ValueError:
                out.append(None)
        return out[0], out[1]
    finally:
        conn.close()


def _pulse_episode_refs(controls_path: Path, feed_path: Path) -> dict:
    """Справочные числа прогона 02 Pulse для отчёта (на момент прогона)."""
    ref: dict = {"controls_file": str(controls_path), "feed_file": str(feed_path)}
    try:
        controls = json.loads(controls_path.read_text(encoding="utf-8"))
        summary = (controls.get("cross_event") or {}).get("summary") or {}
        ref["markets_with_episodes"] = summary.get("n_markets")
        ref["episodes"] = summary.get("n_episodes")
        ref["horizon_pairs"] = summary.get("n_horizon_pairs")
        ref["pairs_with_control"] = summary.get("n_pairs_with_control")
        ref["verdict"] = summary.get("verdict")
        ref["threshold_pp"] = (controls.get("params") or {}).get("threshold_pp")
        ref["window_minutes"] = (controls.get("params") or {}).get("window_minutes")
    except (OSError, ValueError):
        pass
    try:
        import csv
        with feed_path.open(encoding="utf-8", newline="") as fh:
            lines = [ln for ln in fh if ln.strip() and not ln.startswith("#")]
        ref["feed_episodes"] = max(0, len(list(csv.reader(lines))) - 1)
    except (OSError, ValueError):
        pass
    return ref


def _load_pulse_episodes(db_path: Path) -> list[dict]:
    """Найти эпизоды 02 Market Pulse по рынкам из отчёта cross-event-control-all.

    Рынки (event_id, outcome_id) берутся из отчёта Pulse, эпизоды заново
    детектируются тем же детектором Pulse по текущей базе (mode=ro) — времена
    эпизодов согласованы с базой на момент прогона.
    """
    if not db_path.exists() or not DEFAULT_PULSE_CONTROLS.exists():
        return []
    try:
        controls = json.loads(DEFAULT_PULSE_CONTROLS.read_text(encoding="utf-8"))
        keys = sorted(
            {
                (r.get("event_id"), r.get("outcome_id"))
                for r in (controls.get("cross_event") or {}).get("rows", [])
                if r.get("event_id") and r.get("outcome_id")
            }
        )
    except (OSError, ValueError):
        return []
    if not keys:
        return []
    try:
        from predix.research.pulse.db import load_outcome_rows, open_db
        from predix.research.pulse.core import dedupe_snapshots, detect_episodes, validate_snapshots
    except Exception:
        return []
    con = open_db(db_path)
    try:
        episodes: list[dict] = []
        for event_id, outcome_id in keys:
            snaps = load_outcome_rows(con, event_id, outcome_id)
            valid, _ = validate_snapshots(snaps)
            deduped, _ = dedupe_snapshots(valid)
            res = detect_episodes(deduped, event_id=event_id, outcome_id=outcome_id, threshold_pp=10.0, window_minutes=15)
            for ep in res.episodes:
                episodes.append(
                    {
                        "event_id": event_id,
                        "outcome_id": outcome_id,
                        "episode_id": ep.episode_id,
                        "direction": ep.direction,
                        "delta_pp": ep.delta_pp,
                        "start_time": ep.start_time,
                        "detection_time": ep.detection_time,
                        "end_time": ep.end_time,
                    }
                )
        return episodes
    except Exception:
        return []
    finally:
        con.close()


def _format_pulse_cross_section(
    cross: dict,
    *,
    anchor: str,
    reverse_rows: dict,
    pulse_ref: dict,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    is_demo: bool = False,
) -> list[str]:
    """Раздел отчёта: сопоставление сигнальных окон 03 с эпизодами 02 Pulse."""
    rows = cross.get("episode_rows") or []
    counts = cross.get("counts") or {}
    lines: list[str] = []
    lines.append("## Сопоставление с эпизодами 02 Market Pulse")
    lines.append("")
    lines.append(
        f"Эпизоды 02 Pulse (порог {pulse_ref.get('threshold_pp', '—')} п.п. за {pulse_ref.get('window_minutes', '—')} мин; "
        f"рынков с эпизодами {pulse_ref.get('markets_with_episodes', '—')}, эпизодов {pulse_ref.get('episodes', '—')}, "
        f"пар эпизод×горизонт {pulse_ref.get('horizon_pairs', '—')} / с контролем {pulse_ref.get('pairs_with_control', '—')}, "
        f"вердикт `{pulse_ref.get('verdict', '—')}`; файл `{pulse_ref.get('controls_file', '—')}`) сопоставлены "
        f"с окнами 03 (окна по {cross.get('window_minutes')} мин, привязка `{anchor}`: момент эпизода → окно 03, "
        "токен исхода — `token_yes` по (event_id, outcome_id))."
    )
    lines.append("")
    lines.append("| Класс окна 03 для эпизода Pulse | Эпизодов |")
    lines.append("|---|---:|")
    for cls, title in (
        ("signal", "концентрация без скачка цены (signal)"),
        ("price_shock", "скачок цены ≥ 5% (price_shock)"),
        ("neutral", "остальные (neutral)"),
        ("too_few", "мало покупок (< 3, too_few)"),
        ("no_window", "нет сделок в окне (no_window)"),
    ):
        lines.append(f"| {title} | {counts.get(cls, 0)} |")
    lines.append("")
    lines.append(
        f"- Эпизодов с сигналом 03 в их окне: {counts.get('episodes_with_wallet_signal', 0)} из {counts.get('episodes_total', 0)}"
    )
    lines.append(
        f"- Сигнальных окон 03 по всему периоду: {counts.get('signal_windows_total', 0)} "
        f"({counts.get('signal_outcomes_total', 0)} исходов)"
    )
    if reverse_rows:
        lines.append(
            f"- Обратная проверка: сигнальных окон 03 в YES-токенах, для которых у Pulse есть эпизоды: "
            f"{reverse_rows.get('signal_windows_in_covered_tokens', 0)} из {reverse_rows.get('signal_windows_total', 0)}; "
            f"перекрываются с интервалом [start_time, end_time] эпизода: "
            f"{reverse_rows.get('signal_windows_overlapping_episodes', 0)}"
        )
    in_period = (reverse_rows or {}).get("in_pulse_period") or {}
    if in_period:
        lines.append(
            f"- Ограничение периодом снимков Pulse (с {in_period.get('period_start')}): "
            f"сигнальных окон 03 {in_period.get('signal_windows_total', 0)}, из них в покрытых токенах "
            f"{in_period.get('signal_windows_in_covered_tokens', 0)}, пересекаются с эпизодами "
            f"{in_period.get('signal_windows_overlapping_episodes', 0)}"
        )
    lines.append("")
    matched = [r for r in rows if r.get("wallet_signal")]
    if matched:
        lines.append("Эпизоды Pulse, в окне которых 03 дал сигнал:")
        lines.append("")
        lines.append("| Рынок | Исход | Эпизод | Напр. | Detection (UTC) | Окно 03 (UTC) | Класс 03 |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in matched:
            lines.append(
                f"| {r['event_id']} | {r.get('outcome_label') or r['outcome_id']} | {r['episode_id']} | "
                f"{r.get('direction') or '—'} | {r['detection_time']} | {r['window_start']} — {r['window_end']} | "
                f"{r['wallet_class']} |"
            )
        lines.append("")
    else:
        lines.append(
            "**Пересечения нет:** ни в одном из эпизодов Pulse окно 03 в тот же момент не дало класса `signal` "
            "(см. таблицу выше: price_shock / neutral / too_few / no_window). На доступном периоде сигнал 03 "
            "не совпал с эпизодами 02, а эпизоды 02 не сопровождались концентрацией без скачка цены."
        )
        lines.append("")
    lines.append(
        "Примечание: 02 Pulse детектирует эпизоды по YES-стороне; эпизоды NO-стороны не строятся, "
        "поэтому в сопоставлении участвуют только YES-токены. Период снимков Pulse сокращает окно "
        "сравнения относительно периода сделок; вне периода снимков пересечение оценить нельзя."
    )
    if is_demo:
        lines.append("")
        lines.append("- **Демонстрационные данные (синтетика):** числа синтетические, не для выводов.")
    lines.append("")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Концентрация покупок по публичным адресам (30-минутное окно).",
    )
    parser.add_argument("--db", default=str(DEFAULT_DB), help="путь к базе (read-only, по умолчанию data/predix.db)")
    parser.add_argument("--demo", action="store_true", help="демонстрационные данные вместо реальной базы")
    parser.add_argument("--window-minutes", type=int, default=30, help="окно в минутах (по умолчанию 30)")
    parser.add_argument("--as-of", help="момент конца окна (UTC, ISO). По умолчанию — последнее обновление данных")
    parser.add_argument("--event", help="ограничить вывод одним event_id")
    parser.add_argument("--json", action="store_true", help="вывести JSON вместо Markdown")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="путь итогового отчёта (по умолчанию reports/research/wallets/README.md)")
    parser.add_argument("--no-write", action="store_true", help="не писать отчёт в файл")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE,
                        help="размер страницы чтения market_trades (по умолчанию 5000; <=0 — без разбиения)")
    parser.add_argument("--no-stability", action="store_true",
                        help="не считать устойчивость сигнала по всем окнам периода")
    parser.add_argument("--no-pulse-match", action="store_true",
                        help="не сопоставлять сигнальные окна с эпизодами 02 Market Pulse")
    parser.add_argument("--pulse-anchor", choices=list(ANCHORS), default=ANCHOR_DETECTION,
                        help="привязка эпизода Pulse к окну 03 (по умолчанию detection_window)")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = Path(".") / db_path

    is_demo = args.demo
    if is_demo:
        from .demo import DEMO_AS_OF, demo_trades
        rows = demo_trades()
        events: dict = {}
        as_of = DEMO_AS_OF
        source_label = "demo (встроенная синтетическая выборка)"
    else:
        try:
            rows, events = _load_real(db_path, page_size=args.page_size)
            if not rows:
                raise FileNotFoundError("market_trades пуст")
        except (FileNotFoundError, sqlite3.Error) as exc:
            # Никаких данных — демонстрация с явной пометкой
            from .demo import DEMO_AS_OF, demo_trades
            rows = demo_trades()
            events = {}
            as_of = DEMO_AS_OF
            source_label = f"demo (реальные данные недоступны: {exc})"
            is_demo = True
        else:
            source_label = str(db_path)
            ts_values = [r["traded_at_ts"] for r in rows if r.get("traded_at_ts")]
            if args.as_of:
                as_of = _parse_arg_dt(args.as_of)
            elif ts_values:
                as_of = datetime.fromtimestamp(max(ts_values), tz=timezone.utc)
            else:
                as_of = utcnow()

    if args.event:
        rows = [r for r in rows if r.get("event_id") == args.event]

    trades = []
    skipped = 0
    for r in rows:
        t = row_to_trade(r)
        if t is None:
            skipped += 1
            continue
        trades.append(t)

    # Снимки книг — честная цена по рынку (если доступны), для сравнения с implied из сделок
    market_price_by_token: dict = {}
    if not is_demo and db_path.exists():
        try:
            window_start = as_of - timedelta(minutes=args.window_minutes)
            as_of_date = as_of.strftime("%Y-%m-%dT%H:%M:%SZ")
            market_price_by_token = _load_market_price(
                db_path,
                window_start=window_start,
                as_of_date=as_of_date,
            )
        except Exception:
            market_price_by_token = {}

    report = analyze(
        trades,
        as_of=as_of,
        window_minutes=args.window_minutes,
        fetch_limit=FETCH_LIMIT,
        market_price_by_token=market_price_by_token,
    )
    _events_titles(events, report)

    stability = None
    if not args.no_stability:
        try:
            # Период устойчивости — все доступные сделки (не только окно --as-of)
            stability_as_of = (
                datetime.fromtimestamp(max(t.traded_at_ts for t in trades), tz=timezone.utc)
                if trades
                else as_of
            )
            stability = stability_analysis(trades, as_of=stability_as_of, window_minutes=args.window_minutes)
        except Exception:
            stability = None

    evidence = None
    if not is_demo:
        evidence = batch_evidence(rows, fetch_limit=FETCH_LIMIT)

    pulse_cross = None
    pulse_cross_section = None
    pulse_ref: dict = {}
    if not args.no_pulse_match and not is_demo:
        pulse_eps = _load_pulse_episodes(db_path)
        if pulse_eps:
            out_rows = _load_outcomes_rows(db_path)
            outcome_tokens = outcome_tokens_from_rows(out_rows)
            pulse_cross = match_pulse_episodes(
                trades,
                pulse_eps,
                outcome_tokens=outcome_tokens,
                window_minutes=args.window_minutes,
                anchor=args.pulse_anchor,
            )
            snap_start, snap_end = _snapshot_period(db_path)
            reverse_rows = reverse_signal_overlap(
                trades,
                pulse_eps,
                outcome_tokens=outcome_tokens,
                window_minutes=args.window_minutes,
                period_start=snap_start,
            )
            pulse_ref = _pulse_episode_refs(DEFAULT_PULSE_CONTROLS, DEFAULT_PULSE_FEED)
            pulse_cross["reverse"] = reverse_rows
            pulse_cross["pulse_ref"] = pulse_ref
            pulse_cross_section = _format_pulse_cross_section(
                pulse_cross,
                anchor=args.pulse_anchor,
                reverse_rows=reverse_rows,
                pulse_ref=pulse_ref,
                period_start=snap_start,
                period_end=snap_end,
            )

    written_path = None
    if not args.no_write:
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = Path(".") / out_path
        if not args.json:
            repro_cmd = ".\\.venv\\Scripts\\python.exe -m predix.research.wallets"
            if is_demo:
                repro_cmd += " --demo"
            text = format_report(
                report,
                source_label=source_label,
                is_demo=is_demo,
                repro_cmd=repro_cmd,
                stability=stability,
                batch_evidence=evidence,
                pulse_cross_section=pulse_cross_section,
            )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(text, encoding="utf-8")
            written_path = out_path

    pulse = pulse_events(report)
    summary_text = report_console_summary(report, is_demo=is_demo)
    print(summary_text)
    if stability is not None:
        cl = stability["classes"]
        print(
            f"Устойчивость ({stability['window_minutes']} мин, окон {stability['n_windows']}): "
            f"signal {cl['signal']} · price_shock {cl['price_shock']} · neutral {cl['neutral']} · "
            f"too_few {cl['too_few']}; исходов с сигналом {stability['signal_outcomes']}, "
            f"повторялись {stability['repeated_outcomes']}"
        )
    if pulse_cross is not None:
        pc_counts = pulse_cross.get("counts") or {}
        rev = pulse_cross.get("reverse") or {}
        print(
            f"Сопоставление с 02 Pulse ({pulse_cross.get('anchor')}): эпизодов {pc_counts.get('episodes_total', 0)}; "
            f"signal {pc_counts.get('signal', 0)}, price_shock {pc_counts.get('price_shock', 0)}, "
            f"neutral {pc_counts.get('neutral', 0)}, too_few {pc_counts.get('too_few', 0)}, "
            f"no_window {pc_counts.get('no_window', 0)}; "
            f"сигнальных окон 03 в покрытых токенах {rev.get('signal_windows_in_covered_tokens', 0)}, "
            f"пересечений {rev.get('signal_windows_overlapping_episodes', 0)}"
        )
    if skipped:
        print(f"Пропущено строк из-за нечитаемых размера/времени: {skipped}")
    if written_path:
        print(f"Отчёт записан: {written_path}")

    if args.json:
        payload = {
            "mode": "demo" if is_demo else "real",
            "source": source_label,
            "as_of": report["as_of"],
            "window": report["window"],
            "n_trades_after_dedup": report["n_trades_after_dedup"],
            "n_duplicates_dropped": report["n_duplicates_dropped"],
            "total_buyers": report["total_buyers"],
            "total_buy_volume": str(report["total_buy_volume"]),
            "total_sell_volume": str(report["total_sell_volume"]),
            "total_buy_spend": str(report["total_buy_spend"]),
            "no_wallet_fills": report["no_wallet_fills"],
            "no_wallet_volume": str(report["no_wallet_volume"]),
            "stability": stability,
            "pulse_cross": pulse_cross,
            "events": [
                {
                    "event_id": e["event_id"],
                    "title": e.get("title"),
                    "n_outcomes": e["n_outcomes"],
                    "unique_buyers": e["unique_buyers"],
                    "total_buy_volume": str(e["total_buy_volume"]),
                    "total_sell_volume": str(e["total_sell_volume"]),
                    "total_buy_spend": str(e["total_buy_spend"]),
                    "outcomes": [
                        {
                            "condition_id": o["condition_id"],
                            "token_id": o["token_id"],
                            "outcome_id": o["outcome_id"],
                            "outcome_label": o["outcome_label"],
                            "n_trades": o["n_trades"],
                            "n_buys": o["n_buys"],
                            "n_sells": o["n_sells"],
                            "buy_volume": str(o["buy_volume"]),
                            "buy_spend": str(o["buy_spend"]),
                            "sell_volume": str(o["sell_volume"]),
                            "n_buyers": o["n_buyers"],
                            "top_buyer": (
                                {
                                    "wallet": o["top_buyer"]["wallet"],
                                    "share_of_buy_volume": o["top_buyer"]["share_of_buy_volume"],
                                    "fills": o["top_buyer"]["fills"],
                                    "volume": str(o["top_buyer"]["volume"]),
                                }
                                if o["top_buyer"] else None
                            ),
                            "residual_volume": str(o["residual"]["volume"]),
                            "residual_share": o["residual"]["share_of_buy_volume"],
                            "residual_wallets": o["residual"]["n_wallets"],
                            "no_wallet_buy_fills": o["no_wallet_buy_fills"],
                            "no_wallet_buy_volume": str(o["no_wallet_buy_volume"]),
                            "limit_hit": o["coverage"]["limit_hit"],
                            "gap_flag": o["coverage"]["gap_flag"],
                            "gap_max_seconds": o["coverage"]["gap_max_seconds"],
                        }
                        for o in e["outcomes"]
                    ],
                }
                for e in report["events"]
            ],
            "pulse_events": pulse,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
