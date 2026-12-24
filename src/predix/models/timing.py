"""Архивный эксперимент. Выбор времени по прошлому периоду и оценка подгонки."""
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import mean

from ..audit.timeutil import iso_utc
from ..execution.costs import taker_fee, validate_probabilities
from ..ingestion.shadow import DEFAULT_MOMENTS, moment_datetimes
from .mvp import evaluate_mvp

WINDOWS = DEFAULT_MOMENTS
STAKE = Decimal("10")


def estimate(price, rate, hit):
    price = Decimal(str(price))
    if not Decimal("0.10") <= price < 1:
        return None
    qty = STAKE / price
    return float((qty if hit else Decimal(0)) - STAKE - taker_fee(qty, price, Decimal(str(rate))))


def panel(registry, row, zone):
    probs = row["ens"]["probs"]
    if validate_probabilities(probs) or probs.count(max(probs)) != 1:
        return None
    pick = probs.index(max(probs))
    oid = row["outcome_ids"][pick]
    hit = pick == row["winner_idx"]
    quotes = registry.conn.execute("""
        SELECT p.as_of,p.price,o.fee_rate,o.fees_enabled,p.ts
        FROM market_price_points p JOIN outcomes o USING(event_id,outcome_id)
        WHERE p.event_id=? AND p.outcome_id=? AND unixepoch(p.as_of)-p.ts BETWEEN 0 AND 900
        AND p.price IS NOT NULL
    """, (row["event_id"], oid)).fetchall()
    by_time = {q["as_of"]: q for q in quotes}
    prices, returns = [], []
    for moment in moment_datetimes(date.fromisoformat(row["day"]), zone, WINDOWS):
        q = by_time.get(iso_utc(moment))
        if q is None or q["fees_enabled"] is None or (q["fees_enabled"] and q["fee_rate"] is None):
            return None
        prices.append(float(q["price"]))
        returns.append(estimate(q["price"], q["fee_rate"] if q["fees_enabled"] else 0, hit))
    return dict(day=row["day"], event=row["event_id"], outcome=oid, hit=hit, prices=prices, pnl=returns)


def total(values):
    return sum(x for x in values if x is not None)


def best(rows):
    # Identical cash budget per opportunity. A skipped purchase earns zero.
    return max(range(len(WINDOWS)), key=lambda i: total(r["pnl"][i] for r in rows))


def split(rows, test):
    # D-1 is still in progress when deciding on the first test event.
    cutoff = (test - timedelta(days=1)).isoformat()
    return [r for r in rows if r["day"] < cutoff], [r for r in rows if r["day"] >= test.isoformat()]


def run(registry, start, test, end, stations, output=Path("reports/eval")):
    if not start < test <= end:
        raise ValueError("Expected start < test <= end")
    history = start - timedelta(days=73)
    pooled = {k: [] for k in (*WINDOWS, "По прошлому периоду", "Задним числом")}
    scores, records, cities = [], {}, []
    for sid in dict.fromkeys(stations):
        zone = registry.conn.execute("SELECT timezone FROM stations WHERE station_id=?", (sid,)).fetchone()[0]
        args = dict(station_id=sid, timezone_name=zone, start=start, end=end,
                    train_start=history, second_model="gfs_global")
        baseline = evaluate_mvp(registry, **args)["results"]
        rolling = {r["event_id"]: r["ens"]["brier"] for r in
                   evaluate_mvp(registry, **args, error_days=45)["results"] if "ens" in r}
        rows, paired = [], []
        for r in baseline:
            if "ens" not in r:
                continue
            if r["day"] >= test.isoformat() and r["event_id"] in rolling:
                paired.append((r["ens"]["brier"], rolling[r["event_id"]]))
            item = panel(registry, r, zone)
            if item:
                rows.append(item)
        scores.extend(paired)
        train, check = split(rows, test)
        choice = best(train) if len(train) >= 10 else None
        oracle = best(check) if check else None
        selected = WINDOWS[choice] if choice is not None else "пропуск"
        records[sid] = dict(selected=selected, rows=rows, brier_pairs=paired)
        pnl = None
        if choice is not None and check:
            for i, name in enumerate(WINDOWS):
                pooled[name].extend(r["pnl"][i] for r in check)
            vals = [r["pnl"][choice] for r in check]
            pooled["По прошлому периоду"].extend(vals)
            pooled["Задним числом"].extend(r["pnl"][oracle] for r in check)
            pnl = total(vals)
        delta = mean(a-b for a,b in paired) if paired else None
        cities.append((sid,len(train),len(check),selected,pnl,len(paired),delta))

    def number(x, places=2):
        return "—" if x is None else f"{x:.{places}f}".replace(".", ",")

    lines = ["# Когда сравнивать цены и как часто обновлять поправку", "",
             f"Выбор окна с {start} до {test - timedelta(days=2)} включительно. Проверка с {test} по {end}.",
             "Последний день перед проверкой исключён из подбора. Для выбора нужно минимум 10 событий на станцию.",
             "", "## Время покупки YES", "",
             f"Общая выборка — {len(pooled[WINDOWS[0]])} событий. Во всех окнах один и тот же исход по ансамблю накануне в полдень.",
             "Время местное. При равенстве максимальных вероятностей событие исключено. Требуются четыре цены не старше 15 минут.",
             "Условная покупка на $10 по цене не ниже $0,10 и строго ниже $1. Вне диапазона пропуск с нулевым результатом.",
             "Выбор по сумме результата после комиссии. При равенстве берём раннее окно. Строка задним числом использует ответы проверочного периода.",
             "", "| Окно | Покупок | Прибыльных | Результат, $ | На сумму покупок |",
             "|---|---:|---:|---:|---:|"]
    for name, vals in pooled.items():
        n = sum(x is not None for x in vals)
        roi = number(100*total(vals)/(n*float(STAKE)))+"%" if n else "—"
        lines.append(f"| {name} | {n} | {sum(x is not None and x>0 for x in vals)} | {number(total(vals) if n else None)} | {roi} |")
    lines += ["", "## Поправка на ошибку модели", "",
              f"На {len(scores)} общих событиях проверки сравниваем Brier ансамбля. Чем меньше, тем лучше."]
    if scores:
        lines.append(f"Вся история с {history} — {number(mean(a for a,b in scores),4)}. Последние 45 завершённых суток — {number(mean(b for a,b in scores),4)}.")
    lines += ["Положительная разница означает преимущество 45 суток. Этот расчёт не требует котировок.",
              "", "| Станция | Подбор | Проверка | Выбранное окно | Результат, $ | Пар Brier | Разница Brier |",
              "|---|---:|---:|---|---:|---:|---:|"]
    for sid,n,m,w,p,k,d in cities:
        lines.append(f"| {sid} | {n} | {m} | {w} | {number(p)} | {k} | {number(d,4)} |")
    lines += ["", "## Ограничения", "",
              "Архивная реконструкция. Время публикации прогнозов неизвестно. Цены истории не гарантируют исполнение заявки.",
              "Комиссия по ставке контракта сверх $10. Спред, глубина и проскальзывание неизвестны. Нет проверки доступного капитала.",
              "Отбор по наличию всех четырёх цен известен лишь задним числом. Период уже изучался, это исследование, а не финальный тест.",
              "Модель не обновляется между окнами. Эксперимент изолирует изменение цены и не воспроизводит закрытого бота."]
    output.mkdir(parents=True, exist_ok=True)
    (output/"timing.md").write_text("\n".join(lines)+"\n",encoding="utf8")
    (output/"timing.json").write_text(json.dumps(dict(start=str(start), test=str(test), end=str(end),
        windows=WINDOWS, stations=records), ensure_ascii=False, indent=2),encoding="utf8")

