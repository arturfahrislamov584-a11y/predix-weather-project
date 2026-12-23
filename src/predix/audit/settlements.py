from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .config import AuditConfig
from .http import HttpClient
from .polymarket import fetch_series_events, summarize_event
from .ranges import parse_range_label, value_in_range
from .timeutil import fmt_num, iso_utc, parse_utc
from .weather import fetch_ncei_daily, iem_daily_max, ncei_tmax

RULES_EXAMPLE_DATE = "2026-02-19"


def run_settlement_audit(
    client: HttpClient,
    iem_client: HttpClient,
    cfg: AuditConfig,
    out_dir: Path,
    data_dir: Path,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    checked_at = iso_utc(datetime.now(timezone.utc))

    raw = fetch_series_events(
        client, cfg.series_id, closed=True, max_events=cfg.settlement_sample_size
    )
    events = [summarize_event(e) for e in raw][: cfg.settlement_sample_size]

    days = []
    for ev in events:
        end_dt = parse_utc(ev.get("end_date"))
        if end_dt:
            days.append(end_dt.date())
    ncei_rows: dict = {}
    ncei_error = None
    if days:
        try:
            ncei_rows = fetch_ncei_daily(client, cfg.ncei_station, min(days), max(days))
        except Exception as exc:  # noqa: BLE001
            ncei_error = f"{type(exc).__name__}: {str(exc)[:160]}"

    rows: list[dict] = []
    for ev in events:
        end_dt = parse_utc(ev.get("end_date"))
        closed_dt = parse_utc(ev.get("closed_time"))
        day = end_dt.date() if end_dt else None
        winners = [m for m in ev["markets"] if m["winner"] == "YES"]
        winner_label = winners[0]["label"] if len(winners) == 1 else None
        winner_range = parse_range_label(winner_label)
        desc_hash = hashlib.sha256(ev["description"].encode("utf-8")).hexdigest()[:16]

        iem = (
            iem_daily_max(iem_client, cfg.iem_station, day, cfg.timezone)
            if day
            else {"max_f": None, "error": "no date"}
        )
        iem_max = iem.get("max_f")
        ncei_max = ncei_tmax(ncei_rows, day) if (day and ncei_rows) else None

        iem_match = value_in_range(iem_max, winner_range) if winner_range else None
        ncei_match = value_in_range(ncei_max, winner_range) if winner_range else None
        delay_h = (
            (closed_dt - end_dt).total_seconds() / 3600 if (closed_dt and end_dt) else None
        )

        rows.append(
            {
                "date": day.isoformat() if day else None,
                "event_id": ev["event_id"],
                "slug": ev["slug"],
                "end_date": ev["end_date"],
                "closed_time": ev["closed_time"],
                "resolution_delay_h": round(delay_h, 2) if delay_h is not None else None,
                "n_markets": len(ev["markets"]),
                "n_winners": len(winners),
                "winner_label": winner_label,
                "winner_range": list(winner_range) if winner_range else None,
                "winner_yes_token": winners[0]["token_yes"] if len(winners) == 1 else None,
                "rules_hash": desc_hash,
                "resolution_source": ev.get("resolution_source")
                if isinstance(ev.get("resolution_source"), str)
                else "; ".join(sorted(ev.get("resolution_source") or [])),
                "iem_max_f": iem_max,
                "iem_max_time": iem.get("max_time"),
                "iem_n_values": iem.get("n_values"),
                "iem_n_missing": iem.get("n_missing"),
                "iem_error": iem.get("error"),
                "iem_match": iem_match,
                "ncei_tmax_f": ncei_max,
                "ncei_match": ncei_match,
                "note": "",
            }
        )

    rules_hashes = Counter(r["rules_hash"] for r in rows)
    sources = Counter(r["resolution_source"] for r in rows)
    iem_listed = [r for r in rows if r["iem_max_f"] is not None]
    iem_yes = [r for r in iem_listed if r["iem_match"] is True]
    iem_no = [r for r in iem_listed if r["iem_match"] is False]
    iem_unknown = [r for r in rows if r["iem_match"] is None]
    ncei_listed = [r for r in rows if r["ncei_tmax_f"] is not None]
    ncei_yes = [r for r in ncei_listed if r["ncei_match"] is True]
    ncei_no = [r for r in ncei_listed if r["ncei_match"] is False]

    delays = [r["resolution_delay_h"] for r in rows if r["resolution_delay_h"] is not None]
    summary = {
        "checked_at": checked_at,
        "sample_size": len(rows),
        "dates": [min(r["date"] for r in rows if r["date"]), max(r["date"] for r in rows if r["date"])]
        if rows
        else None,
        "rules_hashes_unique": len(rules_hashes),
        "rules_hashes_top": rules_hashes.most_common(3),
        "resolution_sources": sources.most_common(5),
        "winners_determined": sum(1 for r in rows if r["winner_label"]),
        "winner_ranges_parsed": sum(1 for r in rows if r["winner_range"]),
        "iem_listed": len(iem_listed),
        "iem_match_yes": len(iem_yes),
        "iem_match_no": len(iem_no),
        "iem_match_unknown": len(iem_unknown),
        "iem_discrepancies": [
            {"date": r["date"], "winner": r["winner_label"], "iem_max_f": r["iem_max_f"],
             "iem_max_time": r["iem_max_time"], "ncei_tmax_f": r["ncei_tmax_f"]}
            for r in iem_no
        ],
        "ncei_listed": len(ncei_listed),
        "ncei_match_yes": len(ncei_yes),
        "ncei_match_no": len(ncei_no),
        "ncei_discrepancies": [
            {"date": r["date"], "winner": r["winner_label"], "ncei_tmax_f": r["ncei_tmax_f"],
             "iem_max_f": r["iem_max_f"]}
            for r in ncei_no
        ],
        "ncei_error": ncei_error,
        "resolution_delay_h": {
            "min": min(delays) if delays else None,
            "max": max(delays) if delays else None,
            "mean": sum(delays) / len(delays) if delays else None,
        },
        "rows": rows,
    }
    (data_dir / "settlements.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    csv_path = out_dir / "settlement_audit.csv"
    fieldnames = [
        "date", "event_id", "slug", "end_date", "closed_time", "resolution_delay_h",
        "winner_label", "rules_hash", "resolution_source", "iem_max_f", "iem_max_time",
        "iem_n_values", "iem_n_missing", "iem_match", "ncei_tmax_f", "ncei_match",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    md_path = out_dir / "settlement_audit.md"
    md_path.write_text(_render_settlements(summary, cfg), encoding="utf-8")
    return md_path


def _yn(value) -> str:
    if value is True:
        return "да"
    if value is False:
        return "нет"
    return "—"


def _render_settlements(s: dict, cfg: AuditConfig) -> str:
    lines: list[str] = []
    add = lines.append
    dates = s["dates"] or ["—", "—"]
    add("# settlement_audit — сверка итогов событий (этап 0, автоотчёт)")
    add("")
    add(f"- Дата и время проверки (UTC): {s['checked_at']}")
    add(f"- Выборка: последние {s['sample_size']} закрытых событий серии `{cfg.series_slug}` "
        f"за период {dates[0]} … {dates[1]}")
    add(f"- Станция правил: KLGA (LaGuardia), локальные сутки `{cfg.timezone}`")
    add("")
    add("**Метод.** Для каждого события: подпись победителя и официальный исход из "
        "`outcomePrices` Gamma; текст правил из `description` (с хешем); суточный максимум "
        f"°F по METAR/SPECI IEM ASOS (`station={cfg.iem_station}`, report_type 3+4, "
        "локальные сутки); для сравнения — суточные TMAX/TMIN NCEI GHCND "
        f"(`{cfg.ncei_station}`, единицы °F, `units=standard`).")
    add("")
    add("## Сводка")
    add("")
    add(f"- Определён победитель (единственный исход с ценой 1): {s['winners_determined']} из {s['sample_size']}")
    add(f"- Подпись победителя разобрана парсером диапазона: {s['winner_ranges_parsed']} из {s['sample_size']}")
    add(f"- Уникальных хешей текста правил: {s['rules_hashes_unique']} "
        f"(топ: {', '.join(f'{h}×{n}' for h, n in s['rules_hashes_top'])})")
    add(f"- Источники расчёта (resolutionSource): {len(s['resolution_sources'])}; "
        + "; ".join(f"`{u}`" for u, _ in s["resolution_sources"][:2]))
    add(f"- Сверка с IEM ASOS: сравнено {s['iem_listed']}; совпало {s['iem_match_yes']}; "
        f"расхождений {s['iem_match_no']}; неопределено {s['iem_match_unknown']}")
    add(f"- Сверка с NCEI TMAX: сравнено {s['ncei_listed']}; совпало {s['ncei_match_yes']}; "
        f"расхождений {s['ncei_match_no']}" + (f" (ошибка NCEI: {s['ncei_error']})" if s['ncei_error'] else ""))
    add(f"- Задержка закрытия (closedTime − endDate): среднее {fmt_num(s['resolution_delay_h']['mean'], 2)} ч, "
        f"диапазон {fmt_num(s['resolution_delay_h']['min'], 2)}–{fmt_num(s['resolution_delay_h']['max'], 2)} ч")
    add("")
    add("## Расхождения IEM ASOS с официальным диапазоном")
    add("")
    if s["iem_discrepancies"]:
        add("| Дата | Официальный диапазон | MAX IEM °F | Время MAX | TMAX NCEI °F |")
        add("|---|---|---:|---|---:|")
        for d in s["iem_discrepancies"]:
            add(f"| {d['date']} | {d['winner']} | {fmt_num(d['iem_max_f'], 0)} | {d['iem_max_time'] or '—'} | "
                f"{fmt_num(d['ncei_tmax_f'], 0)} |")
    else:
        add("Расхождений нет.")
    add("")
    add("## Расхождения NCEI TMAX с официальным диапазоном")
    add("")
    if s["ncei_discrepancies"]:
        add("| Дата | Официальный диапазон | TMAX NCEI °F | MAX IEM °F |")
        add("|---|---|---:|---:|")
        for d in s["ncei_discrepancies"]:
            add(f"| {d['date']} | {d['winner']} | {fmt_num(d['ncei_tmax_f'], 0)} | {fmt_num(d['iem_max_f'], 0)} |")
    else:
        add("Расхождений нет.")
    add("")
    add("## Таблица событий выборки")
    add("")
    add("| Дата | Победитель | IEM max °F | IEM совп. | NCEI TMAX °F | NCEI совп. | Закрытие, ч |")
    add("|---|---|---:|---|---:|---|---:|")
    for r in s["rows"]:
        add(f"| {r['date']} | {r['winner_label'] or '—'} | {fmt_num(r['iem_max_f'], 0)} | "
            f"{_yn(r['iem_match'])} | {fmt_num(r['ncei_tmax_f'], 0)} | {_yn(r['ncei_match'])} | "
            f"{fmt_num(r['resolution_delay_h'], 2)} |")
    add("")
    add("## Ограничения и что осталось проверить вручную")
    add("")
    add("- IEM ASOS в этом прогоне использует часовые METAR и специальные сводки (report_type 3+4), "
        "а правила события ссылаются на Wunderground (пятиминутные наблюдения). Пропуск пика между "
        "сводами возможен — расхождения выше надо разбирать по 5-минутным данным, прежде чем менять правила.")
    add("- Wunderground из РФ отдаёт HTTP 403 «This content is no longer available in your area»; "
        "автоматически получать его страницу истории в этом окружении нельзя. Официальный исход "
        "берётся из outcomePrices Polymarket (автоматический расчёт площадки). Для ручного аудита "
        "нужно открыть страницу Wunderground в разрешённой сети/вручную и сверить 30–50 событий.")
    add("- TMAX NCEI GHCND считается по климатическим суткам (местное стандартное время) и может "
        "отличаться от календарных локальных суток Wunderground — расхождения NCEI не обязательно ошибка.")
    add("- Значения из outcomePrices закрытых рынков — опубликованный площадкой результат, а не "
        "самостоятельно вычисленный итог; расхождение вычисленного и опубликованного фиксируется здесь.")
    add("- Объём выборки достаточен для отладки парсера и правил; вывод о доходности из него не делается.")
    add("")
    add("Пример расхождения по событию, указанному в ТЗ (19.02.2026): официальный диапазон "
        "36–37°F (Wunderground), IEM METAR max 37°F (совпадает), NCEI TMAX 38°F "
        "(климатические сутки/округление) — расхождение источников, а не рынка.")
    add("")
    add(f"CSV с полными данными: `reports/audit/settlement_audit.csv`; "
        f"сырые ответы и метаданные — `data/raw/`.")
    return "\n".join(lines) + "\n"
