"""Локальный сканер стоимости полного набора исходов (06 «Arbitrage»).

Запуск без аргументов — демонстрационный результат поверх синтетических данных.
Запуск с --db и --event — скан реального события из базы (только чтение).

Примеры:
    python -m predix.research.arbitrage
    python -m predix.research.arbitrage --db data/predix.db --event polymarket:1595649
    python -m predix.research.arbitrage --db data/predix.db --event polymarket:1595649 --size 5 --size 10 --size 100
"""
from __future__ import annotations

import argparse
import sys
from decimal import Decimal

from .core import (
    open_readonly,
    load_real_scan,
    scan_set,
    OutcomeSpec,
    OutcomeBook,
    AskLevel,
)


def _fmt_num(value, digits=3) -> str:
    if value is None:
        return "-"
    d = Decimal(str(value))
    s = f"{d:.{digits}f}"
    return s.replace(".", ",")


def _fmt_money(value) -> str:
    if value is None:
        return "-"
    d = Decimal(str(value))
    if d == 0:
        return "0,00"
    sign = "-" if d < 0 else ""
    return f"{sign}{abs(d):.2f}".replace(".", ",")


def report_text(result: dict, *, demo: bool) -> str:
    v = result["validation"]
    ev = result.get("event") or {}
    lines: list[str] = []
    lines.append("=" * 74)
    lines.append("Сканер стоимости полного набора исходов  ·  06 «Arbitrage»")
    lines.append("ДЕМО · синтетические данные (не наблюдение, не решения)" if demo else "РЕАЛЬНЫЕ ДАННЫЕ · только чтение (SQLite mode=ro)")
    lines.append("=" * 74)
    lines.append("")
    lines.append(f"Событие:      {ev.get('title') or ev.get('event_id')}")
    lines.append(f"Event id:     {ev.get('event_id')}")
    if ev.get("station_id"):
        lines.append(f"Станция:      {ev.get('station_id')}")
    if ev.get("profile_id"):
        lines.append(f"Профиль:      {ev.get('profile_id')} v{ev.get('profile_version')}")
    if ev.get("end_at"):
        lines.append(f"Конец:        {ev.get('end_at')}")
    if result.get("fetched_at"):
        lines.append(f"Снимок:       {result.get('fetched_at')}")
    lines.append(f"Статус правил: {result.get('rules_status') or 'unknown'}")
    lines.append("")
    lines.append("Проверки матрицы исходов:")
    lines.append(f"  Диапазоны (полнота/покрытие): {'OK' if v.partition_ok else 'НЕ РЕШЕНА'}")
    for issue in v.partition_issues:
        lines.append(f"     - {issue}")
    lines.append(f"  Токены YES:                    {'OK' if v.tokens_ok else 'НЕ РЕШЕНО'}")
    if v.token_missing:
        lines.append(f"     - нет: {', '.join(v.token_missing)}")
    lines.append(f"  Синхронность снимков:          {'OK' if v.snapshots_sync else 'НЕ РЕШЕНА'}")
    if v.sync_spread_seconds is not None:
        lines.append(f"     - разброс fetched_at: {_fmt_num(v.sync_spread_seconds, 1)} с")
    lines.append(f"  Тип снимка (full):             {'OK' if v.snapshot_kinds_ok else 'НЕ РЕШЕНА'}")
    if v.snapshot_kinds_issue:
        lines.append(f"     - {', '.join(v.snapshot_kinds_issue)}")
    lines.append(f"  Комиссии известны:             {'OK' if v.fees_known else 'НЕ РЕШЕНО'}")
    if v.fees_unknown:
        lines.append(f"     - неизвестны: {', '.join(v.fees_unknown)}")
    lines.append(f"  Закрытые исходы:               {'нет' if not v.closed_outcomes else 'закрыты: ' + ', '.join(v.closed_outcomes)}")
    lines.append(f"  Отказ принятия заявок:        {'нет' if not v.accepting_orders_off else ', '.join(v.accepting_orders_off)}")
    if v.warnings:
        lines.append("  Предупреждения:")
        for w in v.warnings:
            lines.append(f"     - {w}")
    lines.append("")
    lines.append(f"Правила верифицированы: {v.profile_is_rules_verified}")
    lines.append(f"Матрица подтверждена:   {result['confirmed']}")
    if not v.confirmed:
        lines.append("")
        lines.append("Блокировки — сравнение стоимости с выплатой приостановлено:")
        for b in v.blockers:
            lines.append(f"  - {b}")
    lines.append("")

    for sr in result["sizes"]:
        lines.append(f"q = {_fmt_num(sr.size, 0)} лотов на исход")
        lines.append(f"  сумма верхних цен:      {_fmt_money(sr.best_sum_pre_fee)}  ({_fmt_num(sr.best_sum_pre_fee / sr.size if sr.size else None)} на лот)")
        lines.append(f"  стоимость по глубине:   {_fmt_money(sr.total_cost)}  ({_fmt_num(sr.total_cost / sr.size if sr.size else None)} на лот)")
        if sr.total_fee:
            lines.append(f"  из них комиссии:        {_fmt_money(sr.total_fee)}")
        slip = sr.total_cost - sr.best_sum_pre_fee
        lines.append(f"  проскальзывание глубины: {_fmt_money(slip)} (стоимость глубины минус сумма верхних цен)")
        filled_pool = sum((p.filled for p in sr.per_outcome), Decimal(0))
        total_pool = sr.size * Decimal(len(sr.per_outcome))
        lines.append(f"  заполненность:          {_fmt_num(filled_pool, 0)} из {_fmt_num(total_pool, 0)} лотов ({'полная' if sr.fully_filled else 'частичная'})")
        lines.append(f"  стоимость на лучшей цене (+комиссий): {_fmt_money(sr.best_sum_net)}")
        if result["confirmed"]:
            lines.append(f"  выплата (подтверждённая матрица): {_fmt_money(sr.confirmed_payout)}   явная разница: {_fmt_money(sr.confirmed_payout - sr.total_cost)}")
        else:
            lines.append("  выплата: НЕ сравнивается — матрица не подтверждена")
        for p in sr.per_outcome:
            if p.skipped_reason:
                lines.append(f"    {p.label}: пропуск ({p.skipped_reason})")
            else:
                lines.append(f"    {p.label}: best={_fmt_num(p.best_ask) if p.best_ask is not None else '-'}, filled={_fmt_num(p.filled, 1)}, levels={p.levels_used}, cost={_fmt_money(p.cost_pre_fee)}, fee={_fmt_money(p.fee)}, total={_fmt_money(p.total_cost)}")
                if p.levels_used > 1:
                    detail = "; ".join(
                        f"{_fmt_num(lf.price)}×{_fmt_num(lf.size, 1)} (ком. {_fmt_money(lf.fee)})"
                        for lf in p.level_fills[:6]
                    )
                    more = " …" if len(p.level_fills) > 6 else ""
                    lines.append(f"      уровни: {detail}{more}")
        lines.append("")

    if result["sizes"]:
        sr = result["sizes"][-1]
        lines.append("Сценарии (последний объём):")
        lines.append("")
        lines.append(f"  без проблем:      выплата {_fmt_money(sr.confirmed_payout)}, явная разница {_fmt_money(sr.confirmed_payout - sr.total_cost)} (не прибыль, не гарантия)")
        lines.append(f"  отмена события:   выплата 0,00, убыток {_fmt_money(sr.void_loss)}")
        lines.append("  спор/неопределённость: выплата не определена — сравнение приостановлено")
        lines.append(
            f"  частичное заполнение: наихудшая выплата {_fmt_money(sr.partial_payout_worst)}, "
            f"наилучшая {_fmt_money(sr.partial_payout_best)}; "
            f"худший результат {_fmt_money(sr.worst_profit_if_partial)}, "
            f"лучший {_fmt_money(sr.best_profit_if_partial)}"
        )
        if sr.unfilled_total > 0:
            lines.append(f"  незаполненная часть: {_fmt_num(sr.unfilled_total, 1)} лотов осталось вне заполнения")
        if sr.exit_complete:
            lines.append(
                f"  выход по bid (заполненная часть): {_fmt_money(sr.exit_proceeds_total)}, "
                f"убыток выхода {_fmt_money(sr.exit_loss)}"
            )
        else:
            lines.append("  выход по bid: неизвестен — в снимке нет достаточных бидов")
        seq = sr.sequential_execution
        if seq:
            if seq["all_filled"]:
                lines.append(
                    f"  порядок исполнения ({' → '.join(seq['order'])}): все шаги заполнены, "
                    f"гарантированная выплата {_fmt_money(seq['guaranteed_payout'])}"
                )
            else:
                lines.append(
                    f"  порядок исполнения ({' → '.join(seq['order'])}): остановка на "
                    f"{seq['aborted_at']} ({seq['abort_reason']}), "
                    f"потрачено {_fmt_money(seq['total_cost'])}, выплата не гарантируется"
                )
        lines.append("")
        lines.append("Пропуск одного исхода (стоимость без него и цена набора):")
        for p in sr.per_outcome:
            others_best = sum((x.best_ask for x in sr.per_outcome if x.outcome_id != p.outcome_id and x.best_ask is not None), Decimal(0)) * sr.size
            without = sr.total_cost - p.total_cost
            lines.append(f"  без {p.label}: сумма верхних цен {_fmt_money(others_best)}, стоимость {_fmt_money(without)}, выплата не гарантируется (исход может выиграть)")
        lines.append("")

    latency = result.get("latency") or []
    if latency:
        lines.append("Сценарий задержки (решение → исполнение, синхронные снимки):")
        lines.append("")
        for sc in latency:
            delay = sc.get("delay_seconds")
            rate = f"{delay/60:.1f} мин" if delay is not None else "?"
            lines.append(f"  решение {sc['decision_at']} → исполнение {sc['execution_at']} (задержка {rate})")
            for s in sc["per_size"]:
                pct = f" ({s['relative_pct']:+.1f}%)" if s["relative_pct"] is not None else ""
                lines.append(f"    q={_fmt_num(s['size'], 0)}: {_fmt_money(s['cost_decision'])} → {_fmt_money(s['cost_execution'])} (Δ {_fmt_money(s['delta'])}{pct})")
            lines.append("")

    profile = result.get("latency_profile") or []
    if profile:
        lines.append("Профиль задержки по снимкам БД (решение → шаг через delay):")
        lines.append("")
        for entry in profile:
            delay_s = entry.get("delay_seconds") or 0
            lines.append(f"  задержка {delay_s:.0f} с: решение {entry['decision_at']} → {entry['execution_at']}")
            if entry.get("missing_outcomes"):
                lines.append(f"    нет снимка на момент исполнения: {', '.join(entry['missing_outcomes'])}")
            newer = entry.get("newer_snapshots_used") or []
            if newer:
                lines.append(f"    использованы более свежие снимки для: {len(newer)} исходов")
            else:
                lines.append("    более свежих снимков нет — движение цены не наблюдалось (цена принята неизменной)")
            for s in entry.get("per_size", []):
                pct = f" ({s['relative_pct']:+.1f}%)" if s.get("relative_pct") is not None else ""
                lines.append(
                    f"    q={_fmt_num(s['size'], 0)}: стоимость {_fmt_money(s['cost'])}, "
                    f"Δ к решению {_fmt_money(s['delta'])}{pct}, "
                    f"незаполнено {_fmt_num(s['unfilled_total'], 1)}, "
                    f"худший результат {_fmt_money(s['worst_profit_if_partial'])}"
                )
            lines.append("")

    lines.append("-" * 74)
    lines.append("Замечание: это не подтверждение прибыли. Стоимость по глубине завышает")
    lines.append("сумму верхних цен из-за проскальзывания; сравнение с выплатой при")
    lines.append("подтверждённой матрице даёт лишь явную разницу без учёта задержек.")
    if demo:
        lines.append("ДЕМО: все данные синтетические, не используются в решениях.")
    lines.append("=" * 74)
    return "\n".join(lines)


def cross_report_text(result: dict) -> str:
    """Текст межплощадочного синтетического примера (демо)."""
    verdict = result["match"]
    scan = result["scan"]
    lines: list[str] = []
    lines.append("=" * 74)
    lines.append("Межплощадочное сопоставление (Polymarket ↔ Kalshi)  ·  06 «Arbitrage»")
    lines.append("ДЕМО · синтетические данные (не наблюдение, не решения)")
    lines.append("=" * 74)
    lines.append("")
    lines.append(f"Сопоставление событий подтверждено: {verdict['verified']}")
    for c in verdict["checks"]:
        mark = {"ok": "OK", "fail": "БЛОК", "unknown": "?"}.get(c["status"], c["status"])
        lines.append(f"  [{mark}] {c['name']}: {c['detail']}")
    if verdict["blockers"]:
        lines.append("Блокировки:")
        for b in verdict["blockers"]:
            lines.append(f"  - {b}")
    lines.append("")
    lines.append(f"Объём q = {_fmt_num(scan['size'], 0)} на сторону")
    for key, d in scan["directions"].items():
        yes, no = d["yes"], d["no"]
        lines.append(
            f"  {yes['venue']} YES + {no['venue']} NO: "
            f"стоимость {_fmt_money(d['total_cost'])} (комиссии {_fmt_money(d['total_fee'])}), "
            f"заполнено YES {_fmt_num(yes['filled'], 0)} / NO {_fmt_num(no['filled'], 0)}"
        )
        lines.append(
            f"    хедж {_fmt_num(d['hedged_size'], 0)}, нехедж YES {_fmt_num(d['unhedged_yes'], 0)} / "
            f"NO {_fmt_num(d['unhedged_no'], 0)}; худшая выплата {_fmt_money(d['worst_payout'])}, "
            f"худший результат {_fmt_money(d['worst_profit'])}"
        )
        if d["comparison_blocked"]:
            lines.append("    сравнение с выплатой заблокировано:")
            for b in d["blockers"]:
                lines.append(f"      - {b}")
        else:
            pct = d.get("explicit_edge_pct_of_cost")
            pct_txt = f" ({pct:+.2f}% от затрат)" if pct is not None else ""
            lines.append(
                f"    явная разница при подтверждённой матрице: {_fmt_money(d['explicit_edge'])}{pct_txt}"
            )
        lines.append("")
    lines.append("Синтетика: правила (RULES_VERIFIED), источник и политика отмены заданы")
    lines.append("условно для демонстрации; на реальных данных они не выставляются кодом.")
    lines.append("=" * 74)
    return "\n".join(lines)


def cross_availability_text(avail: dict) -> str:
    """Краткий отчёт о наличии площадок для межплощадочного расчёта."""
    inv = avail["inventory"]
    lines: list[str] = []
    lines.append("-" * 74)
    lines.append("Межплощадочное сопоставление (Polymarket ↔ Kalshi): подготовлено")
    lines.append(f"  События в базе по площадкам: {inv['venues'] or 'нет'}")
    lines.append(f"  Доступно для расчёта: {'да' if avail['available'] else 'НЕТ'}")
    lines.append(f"  Причина: {avail['reason']}")
    lines.append("  Чек-лист и расчёт реализованы в cross.py; правила RULES_VERIFIED")
    lines.append("  не выставляются кодом — это ручное подтверждение человека.")
    lines.append("=" * 74)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Сканер стоимости полного набора исходов (06 Arbitrage)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Запуск без аргументов — демонстрационный результат (синтетические данные).",
    )
    parser.add_argument("--db", metavar="PATH", help="путь к data/predix.db (только чтение)")
    parser.add_argument("--event", metavar="ID", help="идентификатор события из базы (обязателен с --db)")
    parser.add_argument("--size", metavar="Q", action="append", help="объём/q (можно повторять)")
    parser.add_argument("--demo", action="store_true", help="показать демонстрационный скан")
    parser.add_argument(
        "--cross-venue", action="store_true",
        help="показать наличие площадок для межплощадочного расчёта (с --db)",
    )
    parser.add_argument(
        "--kalshi-probe", action="store_true",
        help="проверить доступность публичного API Kalshi без ключа (без обходов)",
    )
    args = parser.parse_args(argv)

    if args.kalshi_probe:
        from .kalshi_probe import probe_kalshi_public, probe_report_text
        print(probe_report_text(probe_kalshi_public()))
        return 0

    sizes = [Decimal(str(s)) for s in args.size] if args.size else None

    if args.db:
        from .cross import cross_venue_availability
        try:
            conn = open_readonly(args.db)
        except FileNotFoundError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 2
        try:
            if args.cross_venue and not args.event:
                print(cross_availability_text(cross_venue_availability(conn)))
                return 0
            if not args.event:
                print("Ошибка: --event обязателен вместе с --db (кроме --cross-venue)", file=sys.stderr)
                return 2
            result = load_real_scan(conn, args.event, sizes=sizes or (Decimal("5"), Decimal("10"), Decimal("100")))
            availability = cross_venue_availability(conn)
        finally:
            conn.close()
        if "error" in result:
            print(f"Ошибка: {result['error']}", file=sys.stderr)
            return 2
        print(report_text(result, demo=False))
        print(cross_availability_text(availability))
        return 0

    # Демо по умолчанию.
    from .demo import demo_scan, demo_cross_venue_scan, DEMO_SIZES
    print(report_text(demo_scan(sizes or DEMO_SIZES), demo=True))
    print(cross_report_text(demo_cross_venue_scan()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
