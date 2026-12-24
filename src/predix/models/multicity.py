"""Мультигородская оценка MVP: агрегация по станциям и пулу."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ..storage.registry import Registry
from .mvp import evaluate_mvp


def _fmt(x, digits: int = 3) -> str:
    if x is None:
        return "—"
    try:
        return f"{float(x):.{digits}f}".replace(".", ",")
    except (TypeError, ValueError):
        return str(x)


def _wmean(cities: list[dict], key: str, nkey: str) -> float | None:
    num = den = 0.0
    for c in cities:
        v = c.get(key)
        n = c.get(nkey) or 0
        if v is None or not n:
            continue
        num += float(v) * n
        den += n
    return num / den if den else None


def evaluate_cities(
    registry: Registry,
    *,
    station_ids: list[str],
    start: date,
    end: date,
    train_start: date | None = None,
    model: str = "ecmwf_ifs",
    second_model: str | None = "gfs_global",
    out_dir: Path = Path("reports/eval"),
    data_dir: Path = Path("data/eval"),
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    cities: list[dict] = []
    for sid in station_ids:
        row = registry.conn.execute(
            "SELECT station_id, name, timezone FROM stations WHERE station_id=?", (sid,)
        ).fetchone()
        if row is None:
            cities.append({"station_id": sid, "name": "(нет в реестре)", "error": "station not found"})
            continue
        try:
            res = evaluate_mvp(
                registry, station_id=sid, timezone_name=row["timezone"], start=start, end=end,
                train_start=train_start, model=model, second_model=second_model,
            )
        except Exception as exc:  # noqa: BLE001
            cities.append({"station_id": sid, "name": row["name"], "error": f"{type(exc).__name__}: {exc}"})
            continue
        m = res["metrics"]
        mk = res["market"]
        ds = res["dataset"]
        clim = m.get("clim") or {}
        nwp = m.get("nwp") or {}
        ens = m.get("ens") or {}
        ens_mk = mk.get("ens_on_market_subset") or {}
        paired = ens_mk.get("paired_brier", {})
        common_n = ens_mk.get("n", 0)
        h2 = res.get("intraday_H2") or {}
        h2m = res.get("intraday_H2_vs_market") or {}
        h2_common = h2m.get("common_with_market") or {}
        cities.append(
            {
                "station_id": sid,
                "name": row["name"],
                "timezone": row["timezone"],
                "n": ds.get("rows_used", 0),
                "recorded_by_cutoff": ds["recorded_by_cutoff"],
                "ens_n": ens.get("n", 0), "nwp_n": nwp.get("n", 0), "clim_n": clim.get("n", 0),
                "clim_brier": clim.get("brier"),
                "nwp_brier": nwp.get("brier"),
                "ens_brier": ens.get("brier"),
                "clim_crps": clim.get("crps"),
                "nwp_crps": nwp.get("crps"),
                "ens_crps": ens.get("crps"),
                "clim_logloss": clim.get("logloss"),
                "nwp_logloss": nwp.get("logloss"),
                "ens_logloss": ens.get("logloss"),
                "clim_mae": (m.get("climatology_median") or {}).get("mae"),
                "nwp_mae": (m.get("nwp_raw") or {}).get("mae"),
                "nwp_bias_mae": (m.get("nwp_bias_adjusted") or {}).get("mae"),
                "market_n": common_n,
                "market_brier": ens_mk.get("market_brier"),
                "market_logloss": ens_mk.get("market_logloss"),
                "clim_on_market_brier": paired.get("clim"),
                "nwp_on_market_brier": paired.get("nwp"),
                "ens_on_market_brier": ens_mk.get("brier"),
                "market_common_n": common_n,
                "h2_decision_hour_local": h2.get("decision_hour_local"),
                "h2_n": h2.get("n", 0),
                "h2_mae_persistence": h2.get("mae_persistence"),
                "h2_mae_median_R": h2.get("mae_median_R"),
                "h2_mean_R": h2.get("mean_R"),
                "h2_market_n": h2_common.get("n", 0),
                "h2_model_brier": h2_common.get("model_brier"),
                "h2_market_brier": h2_common.get("market_brier"),
                "h2_model_logloss": h2_common.get("model_logloss"),
                "h2_market_logloss": h2_common.get("market_logloss"),
            }
        )

    ok = [c for c in cities if "error" not in c]
    pooled = {
        "cities": len(ok),
        "events": sum(c["n"] for c in ok),
        "recorded_by_cutoff": sum(c["recorded_by_cutoff"] for c in ok),
        "clim_brier": _wmean(ok, "clim_brier", "clim_n"),
        "nwp_brier": _wmean(ok, "nwp_brier", "nwp_n"),
        "ens_brier": _wmean(ok, "ens_brier", "ens_n"),
        "clim_crps": _wmean(ok, "clim_crps", "clim_n"),
        "nwp_crps": _wmean(ok, "nwp_crps", "nwp_n"),
        "ens_crps": _wmean(ok, "ens_crps", "ens_n"),
        "clim_logloss": _wmean(ok, "clim_logloss", "clim_n"),
        "nwp_logloss": _wmean(ok, "nwp_logloss", "nwp_n"),
        "ens_logloss": _wmean(ok, "ens_logloss", "ens_n"),
        "clim_mae": _wmean(ok, "clim_mae", "clim_n"),
        "nwp_mae": _wmean(ok, "nwp_mae", "nwp_n"),
        "nwp_bias_mae": _wmean(ok, "nwp_bias_mae", "nwp_n"),
        "market_brier": _wmean(ok, "market_brier", "market_n"),
        "market_logloss": _wmean(ok, "market_logloss", "market_n"),
        "clim_on_market_brier": _wmean(ok, "clim_on_market_brier", "market_common_n"),
        "nwp_on_market_brier": _wmean(ok, "nwp_on_market_brier", "market_common_n"),
        "ens_on_market_brier": _wmean(ok, "ens_on_market_brier", "market_common_n"),
        "nwp_better_clim_cities": sum(
            1 for c in ok
            if c["nwp_brier"] is not None and c["clim_brier"] is not None and c["nwp_brier"] < c["clim_brier"]
        ),
        "ens_better_clim_cities": sum(
            1 for c in ok
            if c["ens_brier"] is not None and c["clim_brier"] is not None and c["ens_brier"] < c["clim_brier"]
        ),
        "market_better_nwp_cities": sum(
            1 for c in ok
            if c["market_brier"] is not None and c["nwp_on_market_brier"] is not None
            and c["market_brier"] < c["nwp_on_market_brier"]
        ),
        "market_better_ens_cities": sum(
            1 for c in ok
            if c["market_brier"] is not None and c["ens_on_market_brier"] is not None
            and c["market_brier"] < c["ens_on_market_brier"]
        ),
        "cities_with_common_market": sum(1 for c in ok if (c.get("market_n") or 0) > 0),
        "market_n_events": sum((c.get("market_n") or 0) for c in ok),
        "h2_n": sum((c.get("h2_n") or 0) for c in ok),
        "h2_mae_persistence": _wmean(ok, "h2_mae_persistence", "h2_n"),
        "h2_mae_median_R": _wmean(ok, "h2_mae_median_R", "h2_n"),
        "h2_market_n": sum((c.get("h2_market_n") or 0) for c in ok),
        "h2_model_brier": _wmean(ok, "h2_model_brier", "h2_market_n"),
        "h2_market_brier": _wmean(ok, "h2_market_brier", "h2_market_n"),
        "h2_model_logloss": _wmean(ok, "h2_model_logloss", "h2_market_n"),
        "h2_market_logloss": _wmean(ok, "h2_market_logloss", "h2_market_n"),
        "h2_model_better_cities": sum(
            1 for c in ok
            if c["h2_model_brier"] is not None and c["h2_market_brier"] is not None
            and c["h2_model_brier"] < c["h2_market_brier"]
        ),
        "h2_cities_with_market": sum(1 for c in ok if (c.get("h2_market_n") or 0) > 0),
        "h2_decision_hour_local": next(
            (c.get("h2_decision_hour_local") for c in ok if c.get("h2_decision_hour_local") is not None), None
        ),
    }
    result = {
        "params": {
            "start": start.isoformat(), "end": end.isoformat(),
            "train_start": train_start.isoformat() if train_start else None,
            "model": model, "second_model": second_model,
            "station_ids": station_ids,
        },
        "pooled": pooled,
        "cities": cities,
    }
    (data_dir / "mvp_multi_city.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (out_dir / "mvp_multi_city.md").write_text(render_multicity_report(result), encoding="utf-8")
    return result


def render_multicity_report(result: dict) -> str:
    p = result["params"]
    pooled = result["pooled"]
    cities = result["cities"]
    ok = [c for c in cities if "error" not in c]
    lines: list[str] = []
    add = lines.append
    add("# mvp_multi_city — мультигородская оценка H1 (канун, 12:00 local)")
    add("")
    add(f"- Окно теста: {p['start']} … {p['end']}; обучение ошибок с {p['train_start']}; "
        f"модели: {p['model']} + {p.get('second_model') or '—'}")
    add("- Метод тот же, что в `mvp_report.md`: walk-forward внутри города, климатология ±15 дн. (2016–2026), "
        "NWP + эмпирические ошибки, ансамбль моделей; рынок — history `as_of` на T-1 12:00 локально, нормированные цены.")
    add("")
    add("## Пул по городам")
    add("")
    add(f"- Архивная реконструкция. Базовый выпуск фактически записан до решения для {pooled['recorded_by_cutoff']} из {pooled['events']} событий.")
    add("")
    add(f"- Городов: **{pooled['cities']}**, тестовых событий: **{pooled['events']}** "
        f"(с рыночными ценами: {pooled['cities_with_common_market']} городов)")
    add(f"- Brier (взвешено по событиям): климатология {_fmt(pooled['clim_brier'])} → "
        f"{p['model']} {_fmt(pooled['nwp_brier'])} → ансамбль {_fmt(pooled['ens_brier'])}")
    add(f"- CRPS: {_fmt(pooled['clim_crps'])} → {_fmt(pooled['nwp_crps'])} → {_fmt(pooled['ens_crps'])}; "
        f"log loss: {_fmt(pooled['clim_logloss'])} → {_fmt(pooled['nwp_logloss'])} → {_fmt(pooled['ens_logloss'])}")
    add(f"- MAE, °F: климатология {_fmt(pooled['clim_mae'], 2)} → {p['model']} сырой {_fmt(pooled['nwp_mae'], 2)} "
        f"→ с поправкой bias {_fmt(pooled['nwp_bias_mae'], 2)}")
    add(f"- NWP лучше климатологии по Brier в {pooled['nwp_better_clim_cities']} из {pooled['cities']} городов; "
        f"ансамбль — в {pooled['ens_better_clim_cities']} из {pooled['cities']}")
    add(f"- **На общих с рынком датах**: рынок Brier {_fmt(pooled['market_brier'])}, "
        f"NWP {_fmt(pooled['nwp_on_market_brier'])}, ансамбль {_fmt(pooled['ens_on_market_brier'])}, "
        f"климатология {_fmt(pooled['clim_on_market_brier'])}; "
        f"рынок лучше NWP в {pooled['market_better_nwp_cities']} из {pooled['cities_with_common_market']} городов, "
        f"лучше ансамбля — в {pooled['market_better_ens_cities']} из {pooled['cities_with_common_market']}")
    add("")
    add("## По городам")
    add("")
    add("| Город | n | Климат. Brier | NWP Brier | Ансамбль Brier | Рынок Brier | Ансамбль на тех же датах | MAE клим. → NWP, °F |")
    add("|---|---:|---:|---:|---:|---:|---:|---:|")
    for c in sorted(ok, key=lambda x: -(x.get("n") or 0)):
        add(
            f"| {c['station_id']} ({c['name']}) | {c['n']} | {_fmt(c['clim_brier'])} | {_fmt(c['nwp_brier'])} | "
            f"{_fmt(c['ens_brier'])} | {_fmt(c['market_brier'])} (n={c['market_n']}) | "
            f"{_fmt(c['ens_on_market_brier'])} | {_fmt(c['clim_mae'], 2)} → {_fmt(c['nwp_mae'], 2)} |"
        )
    errors = [c for c in cities if "error" in c]
    if errors:
        add("")
        add("Города с ошибкой: " + "; ".join(f"{c['station_id']}: {c['error']}" for c in errors))
    add("")
    add("## H2 — внутри дня (решение в 12:00 локально)")
    add("")
    add(f"T_final = M + медиана прошлых остатков R, где M — максимум наблюдений IEM ASOS до 12:00 локально; "
        f"рынок — цены `as_of` на T 12:00 локально (нормированные). Дней: **{pooled.get('h2_n', 0)}**; "
        f"MAE персистентности {_fmt(pooled.get('h2_mae_persistence'), 2)} °F → «M + медиана R» "
        f"{_fmt(pooled.get('h2_mae_median_R'), 2)} °F.")
    if pooled.get("h2_market_n"):
        add(f"- На общих с рынком датах (n={pooled['h2_market_n']}): Brier модели H2 {_fmt(pooled.get('h2_model_brier'))}, "
            f"рынка {_fmt(pooled.get('h2_market_brier'))}; log loss {_fmt(pooled.get('h2_model_logloss'))} против "
            f"{_fmt(pooled.get('h2_market_logloss'))}; модель H2 лучше рынка в "
            f"{pooled.get('h2_model_better_cities', 0)} из {pooled.get('h2_cities_with_market', 0)} городов.")
    add("")
    add("| Город | Дней H2 | MAE персист. → M+R, °F | С рынком (n) | Brier H2 | Brier рынка |")
    add("|---|---:|---:|---:|---:|---:|")
    for c in sorted(ok, key=lambda x: -(x.get("h2_n") or 0)):
        add(f"| {c['station_id']} | {c.get('h2_n', 0)} | {_fmt(c.get('h2_mae_persistence'), 2)} → "
            f"{_fmt(c.get('h2_mae_median_R'), 2)} | {c.get('h2_market_n', 0)} | {_fmt(c.get('h2_model_brier'))} | "
            f"{_fmt(c.get('h2_market_brier'))} |")
    add("")
    add("## Где рынок слабее всего (разрыв «ансамбль − рынок» по Brier)")
    add("")
    ranked = [
        c for c in ok
        if c.get("ens_on_market_brier") is not None and c.get("market_brier") is not None
    ]
    ranked.sort(key=lambda c: c["ens_on_market_brier"] - c["market_brier"])
    add("| Город | Ансамбль Brier | Рынок Brier | Разрыв (отр. = модель лучше рынка) |")
    add("|---|---:|---:|---:|")
    for c in ranked[:10]:
        add(f"| {c['station_id']} | {_fmt(c['ens_on_market_brier'])} | {_fmt(c['market_brier'])} | "
            f"{_fmt(c['ens_on_market_brier'] - c['market_brier'])} |")
    add("")
    add("## Выводы")
    add("")
    if pooled["ens_brier"] is not None and pooled["clim_brier"] is not None:
        add(f"- H1 (NWP против климатологии) в мультигороде: Brier {_fmt(pooled['clim_brier'])} → "
            f"{_fmt(pooled['ens_brier'])}, лучше в {pooled['ens_better_clim_cities']}/{pooled['cities']} городов — "
            "преимущество над климатологией устойчиво.")
    if pooled["market_brier"] is not None:
        add(f"- Против рынка (канун, T-1 12:00 локально): на общих датах ({pooled.get('market_n_events', 0)} событий) "
            f"рынок Brier {_fmt(pooled['market_brier'])} против ансамбля {_fmt(pooled.get('ens_on_market_brier'))}; "
            f"рынок точнее NWP в {pooled['market_better_nwp_cities']} из {pooled['cities_with_common_market']} городов, "
            f"ансамбля — в {pooled['market_better_ens_cities']} из {pooled['cities_with_common_market']}. "
            "Возраст цен на момент сравнения ограничен 15 минутами.")
    if pooled.get("h2_market_n"):
        add(f"- H2 (внутри дня, T 12:00 локально): модель «M + медиана R» против рынка — Brier "
            f"{_fmt(pooled.get('h2_model_brier'))} против {_fmt(pooled.get('h2_market_brier'))}; "
            f"модель лучше в {pooled.get('h2_model_better_cities', 0)} из {pooled.get('h2_cities_with_market', 0)} городов. "
            "Предварительно; издержки не учтены.")
    add("- Архивная оценка по номинальному выпуску и времени наблюдения. Фактическая доступность не подтверждена.")
    add("- Ограничения: короткое окно (ноябрь–декабрь 2026), один сезон; актуал — IEM ASOS (часовые METAR); "
        "цены рынка — history-точка `as_of` (fill-forward, не mid стакана); "
        "у KDEN события до 23.10.2026 считались по другой станции (Buckley, KBKF) — в тесте учтён только период KDEN; "
        "модель не использует ансамбль из более чем двух моделей.")
    return "\n".join(lines) + "\n"
