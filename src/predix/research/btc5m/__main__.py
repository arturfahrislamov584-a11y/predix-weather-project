"""Точка входа проигрывателя BTC 5m.

Запуск из корня репозитория:
    python -m predix.research.btc5m
    python -m predix.research.btc5m --demo
    python -m predix.research.btc5m --input data/btc5m/messages.jsonl --interval 2026-04-25T13:05:00Z --official up
    python -m predix.research.btc5m --verify
    python -m predix.research.btc5m --analyze data/btc5m/messages.jsonl
    python -m predix.research.btc5m --collect --duration-seconds 300 --poll-seconds 5 --out data/btc5m/messages.jsonl

Без аргументов выводит демонстрационный результат на синтетических данных
(маркер SYNTHETIC в выводе). Реальные данные не смешиваются с демонстрацией.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .collector import DEFAULT_STREAM_URL, collect, poll_collect
from .demo import SYNTHETIC_NOTE, SYNTHETIC_WINDOWS, synthetic_messages
from .latency import analyze_messages
from .messages import load_messages
from .official import boundary_shares, decision_policy, resolution_delays, verify_intervals
from .player import replay_interval, result_to_dict
from .profile import EXAMPLE_PROFILE


def _parse_arg_dt(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _print_result(r, *, verbose: bool = True):
    def fmt_price(v):
        return f"{v:,.2f}".replace(",", " ") if v is not None else "—"

    def fmt_ts(v):
        return v.strftime("%H:%M:%S") if v is not None else "—"

    start_lbl = r.interval_start.strftime("%H:%M")
    end_lbl = r.interval_end.strftime("%H:%M")
    print(f"Окно [{start_lbl}–{end_lbl} UTC]")
    print(f"  старт: {fmt_price(r.start_price)} (источник {fmt_ts(r.start_source_ts)}, получено {fmt_ts(r.start_received_at)})")
    print(f"  конец: {fmt_price(r.end_price)} (источник {fmt_ts(r.end_source_ts)}, получено {fmt_ts(r.end_received_at)})")
    print(f"  решение: {r.decision_at.strftime('%H:%M:%S')} UTC · завершение: {r.completion_at.strftime('%H:%M:%S')} UTC")
    official = r.official_outcome or "нет"
    match = ""
    if r.official_match is not None:
        match = " · совпало с официальным: " + ("да" if r.official_match else "нет")
    print(f"  исход: {r.outcome} | официально: {official}{match}")
    if r.reason:
        print(f"  причина: {r.reason}")
    print(f"  дубликаты: {r.duplicates_seen} · конфликты: {r.conflicts_seen} · out-of-order: {r.out_of_order_seen} · поздние: {r.late_messages_seen}")
    print(f"  разрыв у границы: {'да' if r.gap_before_boundary else 'нет'} · разрывы: {len(r.gaps)}")
    if verbose and r.gaps:
        for g in r.gaps:
            print(f"    [{g['type']}] {g['from_ts'].strftime('%H:%M:%S')} → {g['to_ts'].strftime('%H:%M:%S')} ({g['seconds']:.0f}s)")


def run_demo(args) -> int:
    print("Демо btc5m — SYNTHETIC (выдуманные данные, не реальные наблюдения)")
    print(f"  {SYNTHETIC_NOTE}")
    print()
    messages = synthetic_messages()
    results = []
    for start_str, official in SYNTHETIC_WINDOWS:
        start = _parse_arg_dt(start_str)
        res = replay_interval(
            messages, EXAMPLE_PROFILE, start,
            official_outcome=official,
            gap_minutes=args.gap_minutes,
        )
        results.append(res)
        if not args.json:
            _print_result(res)
            print()
    if args.json:
        print(json.dumps([result_to_dict(r) for r in results], ensure_ascii=False, indent=2))
    return 0


def run_verify(args) -> int:
    checks = verify_intervals(EXAMPLE_PROFILE)
    if args.json:
        print(json.dumps([
            {
                "interval": f"{c.interval.interval_start.strftime('%Y-%m-%dT%H:%M:%SZ')}–{c.interval.interval_end.strftime('%H:%M:%SZ')}",
                "price_to_beat": str(c.interval.price_to_beat),
                "final_price": str(c.interval.final_price),
                "official_outcome": c.interval.official_outcome,
                "player_outcome": c.player_outcome,
                "official_match": c.official_match,
                "resolution_delay_seconds": c.resolution_delay_seconds,
            }
            for c in checks
        ], ensure_ascii=False, indent=2))
    else:
        print("Официальная сверка (данные gamma-api.polymarket.com, 2026-04-25 UTC)")
        print("5 последовательных интервалов, без заявок")
        print()
        for c in checks:
            iv = c.interval
            window = f"{iv.interval_start.strftime('%H:%M')}–{iv.interval_end.strftime('%H:%M')} UTC"
            print(f"Окно [{window}]")
            print(f"  priceToBeat: {iv.price_to_beat}")
            print(f"  finalPrice:  {iv.final_price}")
            print(f"  официально:  {iv.official_outcome} | проигрыватель: {c.player_outcome} | совпало: {'да' if c.official_match else 'нет'}")
            print(f"  задержка закрытия: {c.resolution_delay_seconds:.0f}с (closedTime {iv.official_closed_at.strftime('%H:%M:%S')} UTC)")
        print()
        print("Границы (finalPrice окна N == priceToBeat окна N+1):")
        for r in boundary_shares():
            print(f"  {r['boundary']}  совпадает: {'да' if r['matches'] else 'нет'}")
        print()
        delays = resolution_delays()
        print(f"Задержка подтверждения: min {delays['min']:.0f}с · медиана {delays['median']:.0f}с · среднее {delays['mean']:.1f}с · макс {delays['max']:.0f}с")
        policy = decision_policy()
        print()
        print(f"Рекомендация частоты решения: {policy['recommended_frequency']}")
        print(f"  обоснование: {policy['rationale']}")
    return 0


def run_input(args) -> int:
    messages = load_messages(args.input)
    if args.interval:
        starts = [_parse_arg_dt(args.interval)]
    else:
        starts = None
    if starts is None:
        print(f"Файл: {args.input}")
        print(f"Сообщения: {len(messages)}")
        if messages:
            first = min(m.source_ts for m in messages)
            last = max(m.source_ts for m in messages)
            print(f"Период источника: {first.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} — {last.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC")
            print()
            print("Укажите --interval (напр. --interval 2026-04-25T13:05:00Z) для проигрывания.")
        else:
            print("Файл пуст.")
        return 1
    for start in starts:
        res = replay_interval(
            messages, EXAMPLE_PROFILE, start,
            decision_at=_parse_arg_dt(args.decision_at) if args.decision_at else None,
            official_outcome=args.official,
            gap_minutes=args.gap_minutes,
        )
        if args.json:
            print(json.dumps(result_to_dict(res), ensure_ascii=False, indent=2))
        else:
            _print_result(res)
    return 0


def run_collect(args) -> int:
    url = args.url or DEFAULT_STREAM_URL
    out = args.out or str(Path("data") / "btc5m" / "messages.jsonl")
    if args.duration_seconds and args.duration_seconds > 0:
        res = poll_collect(
            url,
            duration_seconds=args.duration_seconds,
            poll_seconds=args.poll_seconds,
            timeout=args.timeout,
            out=out,
        )
    else:
        res = collect(url, out=out, timeout=args.timeout)
    if args.json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"Поток: {res.url}")
        print(f"Статус: {res.status if res.status is not None else '—'}")
        if res.ok and res.messages:
            print(f"Получено тиков: {len(res.messages)}")
            print(f"Режим времени получения: {res.received_at_mode}")
            print(f"Записано: {res.out}")
        else:
            print(f"Тики не записаны: {res.error or (res.errors[-1] if res.errors else 'нет данных')}")
            print("Файл не создан/не изменён — выдуманные данные не записываются.")
    return 0 if (res.ok and res.messages) else 1


def run_analyze(args) -> int:
    path = Path(args.analyze)
    messages = load_messages(path)
    meta_file = path.with_suffix(".meta.json")
    declared_mode = None
    meta = None
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8-sig"))
            declared_mode = meta.get("received_at_mode")
        except (OSError, json.JSONDecodeError):
            meta = None
    analysis = analyze_messages(messages, received_at_mode=declared_mode)
    if args.json:
        print(json.dumps(analysis, ensure_ascii=False, indent=2))
    else:
        lag = analysis["lag_seconds"]
        tick = analysis["tick_interval_seconds"]
        rec = analysis["decision_frequency"]
        print(f"Файл: {path}")
        print(f"Сообщения: {analysis['message_count']} · режим времени получения: {analysis['received_at_mode']}")
        print(f"Период источника: {analysis['period_start'] or '—'} — {analysis['period_end'] or '—'}")
        if lag["count"] and rec["tick_level_lag_measured"]:
            print(
                "Задержка source_ts → received_at: "
                f"min {lag['min_seconds']:.2f}с · медиана {lag['median_seconds']:.2f}с · "
                f"среднее {lag['mean_seconds']:.2f}с · p95 {lag['p95_seconds']:.2f}с · "
                f"макс {lag['max_seconds']:.2f}с · отрицательных: {lag['negative_count']}"
            )
        else:
            print("Задержка source_ts → received_at: не измерена (нет потиковых времён получения)")
        if tick["count"]:
            print(
                "Интервалы между тиками: "
                f"min {tick['min_seconds']:.1f}с · медиана {tick['median_seconds']:.1f}с · "
                f"среднее {tick['mean_seconds']:.1f}с · макс {tick['max_seconds']:.1f}с"
            )
        else:
            print("Интервалы между тиками: недостаточно данных")
        print(f"Частота решения: {rec['recommended_frequency']}")
        print(f"  обоснование: {rec['rationale']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="BTC 5m — локальный проигрыватель контрактов Up/Down (направление 07).",
    )
    parser.add_argument("--input", "-i", help="путь к CSV/JSONL с сообщениями (source_ts, received_at, price)")
    parser.add_argument("--interval", help="стартовая граница окна (ISO UTC, напр. 2026-04-25T13:05:00Z)")
    parser.add_argument("--official", choices=["up", "down", "not_determined"], help="официальный исход контракта (для сверки)")
    parser.add_argument("--decision-at", help="момент решения (ISO UTC; по умолчанию конец окна)")
    parser.add_argument("--gap-minutes", type=int, default=1, help="порог разрыва в минутах (по умолчанию 1)")
    parser.add_argument("--demo", action="store_true", help="демо на синтетических данных (по умолчанию без аргументов)")
    parser.add_argument("--verify", action="store_true", help="сверка официальных результатов 5 последовательных интервалов (без заявок)")
    parser.add_argument("--collect", action="store_true", help="запросить поток Chainlink и записать тики в JSONL")
    parser.add_argument("--url", help=f"URL потока для --collect (по умолчанию {DEFAULT_STREAM_URL})")
    parser.add_argument("--out", help="файл для --collect (по умолчанию data/btc5m/messages.jsonl)")
    parser.add_argument("--duration-seconds", type=float, default=0.0, help="длительность опроса для --collect (0 — один запрос)")
    parser.add_argument("--poll-seconds", type=float, default=1.0, help="шаг опроса для --collect")
    parser.add_argument("--timeout", type=float, default=20.0, help="таймаут запроса, секунд")
    parser.add_argument("--analyze", metavar="FILE", help="посчитать задержку source_ts→received_at и частоту тиков по файлу")
    parser.add_argument("--json", action="store_true", help="JSON-вывод")
    args = parser.parse_args(argv)

    if args.verify:
        return run_verify(args)
    if args.analyze:
        return run_analyze(args)
    if args.collect:
        return run_collect(args)
    if args.input:
        return run_input(args)
    return run_demo(args)


if __name__ == "__main__":
    sys.exit(main())
