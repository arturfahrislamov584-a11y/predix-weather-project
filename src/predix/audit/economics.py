from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .config import AuditConfig
from .timeutil import fmt_num, iso_utc

FIXED_COST_LOW = 7.0
FIXED_COST_HIGH = 28.0
FIXED_COST_NOMINAL = 20.0


def _median(values: list[float]) -> float | None:
    vals = sorted(values)
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    if n % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2


def _active_ranges(snapshot: dict) -> list[dict]:
    """Диапазоны с обеими сторонами и заметной ценой ask (0,05–0,95 $)."""
    out = []
    for r in snapshot.get("ranges", []):
        yes = r.get("yes") or {}
        if yes.get("best_bid") is None or yes.get("best_ask") is None:
            continue
        ask = float(yes["best_ask"])
        if 0.05 <= ask <= 0.95:
            out.append(r)
    return out


def run_economics_audit(cfg: AuditConfig, out_dir: Path, data_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    supply_path = data_dir / "supply.json"
    if not supply_path.exists():
        raise FileNotFoundError(f"{supply_path} not found: run `predix audit supply` first")
    supply = json.loads(supply_path.read_text(encoding="utf-8"))
    settlements_path = data_dir / "settlements.json"
    summary = (
        json.loads(settlements_path.read_text(encoding="utf-8"))
        if settlements_path.exists()
        else {}
    )

    vol = supply["volume"]["event_volume"]
    tm = supply["timing"]
    snap = supply.get("active_snapshot") or {}
    agg = snap.get("aggregate") or {}
    ranges = snap.get("ranges", [])
    active = _active_ranges(snap)

    delays = tm["resolution_delay_hours_after_end"]
    delay = (summary.get("resolution_delay_h") or {}).get("mean") or delays.get("median") or 0.0
    lockup_hours = 19.0 + delay  # T-1 12:00 локально → endDate 12:00Z → закрытие

    costs_100 = []
    depths = []
    for r in active:
        yes = r["yes"]
        buy = (yes.get("buy") or {}).get("100")
        if buy and float(buy["filled"]) == 100.0 and buy.get("cost"):
            costs_100.append(float(buy["cost"]))
        depths.append(
            (r["label"], float(yes.get("ask_depth_5c", 0) or 0), float(yes.get("best_ask")))
        )
    med_cost_100 = _median(costs_100)
    min_cost_100 = min(costs_100) if costs_100 else None
    max_cost_100 = max(costs_100) if costs_100 else None
    main_depth = max(depths, key=lambda x: x[1]) if depths else None
    main_notional = (main_depth[1] * main_depth[2]) if main_depth else None
    med_spread = agg.get("median_spread")
    depth_sum = agg.get("ask_depth_5c_sum")

    lines: list[str] = []
    add = lines.append
    add("# economics — экономика инфраструктуры и объёма (этап 0, автоотчёт)")
    add("")
    add(f"- Дата и время расчёта (UTC): {iso_utc(datetime.now(timezone.utc))}")
    add("- Статус: предварительная оценка по итогам пробного аудита; не прогноз доходности.")
    add("")
    add("## 1. Постоянные затраты в месяц (допущения)")
    add("")
    add("| Статья | Низкая оценка, $/мес | Высокая оценка, $/мес | Комментарий |")
    add("|---|---:|---:|---|")
    add("| Сервер / машина | 6 | 20 | VPS или существующий рабочий ПК; зависит от размещения и аптайма |")
    add("| Хранение и резервные копии | 1 | 5 | растёт с записью стаканов; в пробе сырые ответы уже в `data/raw/` |")
    add("| Трафик / прокси | 0 | 3 | при потоковой записи стаканов — больше |")
    add("| Данные/подписки | 0 | 0 | кандидаты этапа 0 — бесплатные тарифы; коммерческие условия Open-Meteo и др. проверить |")
    add("| Сопровождение | — | — | 4–8 ч/мес ручного труда, в денежную оценку не включено |")
    add(f"| **Итого (номинал для расчётов: ${FIXED_COST_NOMINAL:.0f}/мес)** | {FIXED_COST_LOW:.0f} | {FIXED_COST_HIGH:.0f} | нижняя граница без учёта труда |")
    add("")
    add("## 2. Измеренные входные данные")
    add("")
    add(f"- Объём закрытого события (сумма диапазонов): медиана ${fmt_num(vol.get('median'), 0)}, "
        f"p25–p75 ${fmt_num(vol.get('p25'), 0)}–${fmt_num(vol.get('p75'), 0)}, среднее ${fmt_num(vol.get('mean'), 0)}")
    add(f"- Активное событие `{snap.get('slug', '—')}`: медианный спред {fmt_num(med_spread, 4)} $; "
        f"суммарная глубина ask YES в пределах +5¢: {fmt_num(depth_sum, 1)} шт; "
        f"диапазонов с обеими сторонами: {agg.get('n_both_sides', '—')} из {agg.get('n_ranges', '—')}")
    add(f"- «Активные» диапазоны (обе стороны, ask в $0,05–0,95): {len(active)} из {len(ranges)}; "
        f"стоимость покупки 100 шт в один такой диапазон: медиана "
        f"{('$' + fmt_num(med_cost_100, 2)) if med_cost_100 is not None else '—'}"
        f" (min {('$' + fmt_num(min_cost_100, 2)) if min_cost_100 is not None else '—'}, "
        f"max {('$' + fmt_num(max_cost_100, 2)) if max_cost_100 is not None else '—'})")
    if main_depth:
        add(f"- Основной диапазон по глубине: {main_depth[0]}, ask {fmt_num(main_depth[2], 4)} $, "
            f"глубина ask ≤+5¢ {fmt_num(main_depth[1], 1)} шт → ориентировочно до "
            f"${fmt_num(main_notional, 0)} нотионала по цене не выше +5¢ к лучшему ask")
    add(f"- Задержка закрытия после endDate: в выборке из {summary.get('sample_size', '—')} событий "
        f"среднее {fmt_num(delay, 2)} ч; оценка срока блокировки капитала от T-1 12:00 локально: "
        f"~{fmt_num(lockup_hours, 1)} ч")
    add("")
    add("## 3. Сценарии доступного оборота и требуемого результата")
    add("")
    add("Формула: требуемый средний чистый результат на $1 оборота = постоянные затраты / месячный оборот. "
        "Оборот ограничен капиталом и сроком блокировки (T ≤ K × 720 / L), а также доступной глубиной.")
    add("")
    add("**Оценка по капиталу** (L ≈ 40 ч, позиции не перекрываются по одному капиталу):")
    add("")
    add("| Капитал K, $ | Предельный месячный оборот K×720/L, $ | Требуемый чистый результат на $1 оборота при $20/мес |")
    add("|---:|---:|---:|")
    for k in (200, 500, 1000):
        turnover = k * 720 / max(lockup_hours, 1)
        need = FIXED_COST_NOMINAL / turnover
        add(f"| {k} | {fmt_num(turnover, 0)} | {fmt_num(need * 100, 2)}% |")
    add("")
    add("**Оценка по глубине** (позиция в одном «активном» диапазоне на событие, ~30 событий/мес):")
    add("")
    add("| Ориентир позиции на событие | Оборот в месяц, $ | Требуемый чистый результат на $1 оборота при $20/мес |")
    add("|---|---:|---:|")
    if med_cost_100 is not None:
        turnover_med = med_cost_100 * 30
        add(f"| 100 шт, медиана (${fmt_num(med_cost_100, 2)}) | {fmt_num(turnover_med, 0)} | "
            f"{fmt_num(FIXED_COST_NOMINAL / turnover_med * 100, 2)}% |")
    if max_cost_100 is not None:
        turnover_max = max_cost_100 * 30
        add(f"| 100 шт, максимум (${fmt_num(max_cost_100, 2)}) | {fmt_num(turnover_max, 0)} | "
            f"{fmt_num(FIXED_COST_NOMINAL / turnover_max * 100, 2)}% |")
    if main_notional is not None:
        turnover_depth = main_notional * 30
        add(f"| вся глубина основного диапазона ≤+5¢ (${fmt_num(main_notional, 0)}) | "
            f"{fmt_num(turnover_depth, 0)} | {fmt_num(FIXED_COST_NOMINAL / turnover_depth * 100, 3)}% |")
    add("")
    if med_cost_100 is not None:
        add(f"Иными словами, при позиции ~${fmt_num(med_cost_100, 2)} на событие и 30 событиях в месяц для "
            f"покрытия $20/мес нужен средний чистый результат ≈ ${fmt_num(FIXED_COST_NOMINAL / 30, 2)} на событие, "
            f"то есть {fmt_num(FIXED_COST_NOMINAL / (med_cost_100 * 30) * 100, 2)}% от позиции. "
            f"С учётом медианного спреда {fmt_num((med_spread or 0) * 100, 2)}¢ на долю и комиссии тейкера "
            "это требует измеримого устойчивого преимущества, которое ещё не проверено.")
    add("")
    add("Затраты исполнения, которые надо вычесть до сравнения с порогом: спред (медиана "
        f"~{fmt_num((med_spread or 0) * 100, 2)}¢ на долю), комиссия тейкера погодных рынков "
        "(feesEnabled=true, rate=0.01, takerOnly=true — формулу подтвердить), проскальзывание по уровням.")
    add("")
    add("## 4. Ограничения")
    add("")
    add("- Оценки ёмкости основаны на одном снимке стакана активного события и агрегатах Gamma; ликвидность меняется со временем.")
    add("- Ни один лучший день не экстраполируется на месяц; месячный результат зависит от числа активных событий и реального преимущества.")
    add("- Постоянные затраты — допущения, не счета; труд не оценён в деньгах. Сценарий «преимущество не обнаружено» (нулевой доход) допустим.")
    add("- Коммерческое использование источников данных и бюджеты выше — отдельное решение после исследования.")
    path = out_dir / "economics.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
