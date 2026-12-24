from __future__ import annotations

from datetime import date
from pathlib import Path

import click

from . import __version__
from .domain.calendar import day_length_hours, settlement_day_bounds
from .rules.loader import load_profile
from .rules.mapping import MappingError, ProfileBlocked, map_value_to_outcome


@click.group()
@click.version_option(__version__, prog_name="predix")
def main() -> None:
    """Predix Weather — CLI исследовательского контура."""


@main.group()
def rules() -> None:
    """Работа с профилями правил расчёта."""


@rules.command("validate")
@click.option("--profile", "profile_path", type=click.Path(exists=True, path_type=Path), required=True)
def rules_validate(profile_path: Path) -> None:
    """Проверить YAML-профиль: статус правил и полноту разбиения диапазонов."""
    loaded = load_profile(profile_path)
    p = loaded.profile
    click.echo(f"profile: {p.profile_id} v{p.version} station={p.station_id} status={p.status.value}")
    if loaded.partition_issues:
        for issue in loaded.partition_issues:
            click.echo(f"BLOCKED: {issue}")
    else:
        click.echo("partition: ok")
    for warning in loaded.warnings:
        click.echo(f"WARNING: {warning}")
    click.echo(f"decision_ready: {str(loaded.decision_ready).lower()}")
    if loaded.blocked:
        raise SystemExit(1)


@rules.command("map")
@click.option("--profile", "profile_path", type=click.Path(exists=True, path_type=Path), required=True)
@click.option("--value", required=True, help="Итоговое значение, например 58 или 58.4")
@click.option("--unit", default=None, help="Единица значения (F или C); по умолчанию единица профиля")
def rules_map(profile_path: Path, value: str, unit: str | None) -> None:
    """Перевести итоговое значение в диапазон профиля."""
    loaded = load_profile(profile_path)
    try:
        outcome = map_value_to_outcome(value, loaded.profile, unit=unit)
    except (MappingError, ProfileBlocked) as exc:
        click.echo(f"error: {exc}")
        raise SystemExit(2) from None
    click.echo(f"{outcome.label} [{outcome.outcome_id}]")


@main.group()
def calendar() -> None:
    """Расчётные сутки станций."""


@calendar.command("day")
@click.option("--tz", "tz_name", required=True, help="IANA-часовой пояс, например America/New_York")
@click.option("--date", "day", required=True, type=click.DateTime(formats=["%Y-%m-%d"]))
def calendar_day(tz_name: str, day) -> None:
    """Показать границы локальных расчётных суток в UTC."""
    local_date: date = day.date()
    start, end = settlement_day_bounds(local_date, tz_name)
    hours = day_length_hours(local_date, tz_name)
    click.echo(f"start_utc: {start.isoformat().replace('+00:00', 'Z')}")
    click.echo(f"end_utc:   {end.isoformat().replace('+00:00', 'Z')}")
    click.echo(f"length_h:  {hours}")


@main.group()
def audit() -> None:
    """Аудит этапа 0: рынки, итоги, источники, экономика."""


_AUDIT_CONFIG = click.Path(exists=True, path_type=Path)


def _audit_setup(config_path: Path):
    from .audit.config import load_audit_config
    from .audit.http import HttpClient

    cfg = load_audit_config(config_path)
    return cfg, HttpClient(raw_dir=Path("data/raw"))


@audit.command("supply")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
def audit_supply(config_path: Path) -> None:
    """Инвентаризация рынков: события, диапазоны, время, объём, снимок стакана."""
    from .audit.supply import run_supply_audit

    cfg, client = _audit_setup(config_path)
    path = run_supply_audit(client, cfg, Path("reports/audit"), Path("data/audit"))
    click.echo(f"written: {path}")


@audit.command("settlements")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
def audit_settlements(config_path: Path) -> None:
    """Сверка итогов выборки закрытых событий с IEM ASOS и NCEI."""
    from .audit.http import HttpClient
    from .audit.settlements import run_settlement_audit

    cfg, client = _audit_setup(config_path)
    iem_client = HttpClient(
        raw_dir=Path("data/raw"), min_interval=cfg.iem_min_interval_s, retries=3, backoff=3.0
    )
    path = run_settlement_audit(client, iem_client, cfg, Path("reports/audit"), Path("data/audit"))
    click.echo(f"written: {path}")


@audit.command("sources")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
def audit_sources(config_path: Path) -> None:
    """Проверка погодных и рыночных источников, запись CSV."""
    from .audit.sources import run_sources_audit

    cfg, client = _audit_setup(config_path)
    paths = run_sources_audit(client, cfg, Path("reports/audit"), Path("data/audit"))
    for path in paths:
        click.echo(f"written: {path}")


@audit.command("economics")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
def audit_economics(config_path: Path) -> None:
    """Оценка постоянных затрат и требуемого оборота."""
    from .audit.config import load_audit_config
    from .audit.economics import run_economics_audit

    cfg = load_audit_config(config_path)
    path = run_economics_audit(cfg, Path("reports/audit"), Path("data/audit"))
    click.echo(f"written: {path}")


@audit.command("rules")
@click.option("--stations", "stations_s", default=None,
              help="station_id через запятую (по умолчанию — все станции реестра)")
@click.option("--db", "db_path", type=click.Path(path_type=Path),
              default=Path("data/predix.db"), show_default=True)
def audit_rules_cmd(stations_s: str | None, db_path: Path) -> None:
    """Аудит правил городов: полнота разбиения диапазонов и сверка итогов с IEM ASOS."""
    import json as _json

    from .audit.rules_audit import run_rules_audit
    from .storage.registry import Registry

    registry = Registry(db_path)
    station_ids = [s.strip() for s in stations_s.split(",") if s.strip()] if stations_s else None
    result = run_rules_audit(registry, station_ids=station_ids)
    click.echo("written: reports/audit/rules_cities.md")
    click.echo(_json.dumps(result["totals"], ensure_ascii=False, default=str))
    registry.close()


@audit.command("all")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
def audit_all(config_path: Path) -> None:
    """Полный аудит этапа 0: supply → settlements → sources → economics."""
    from .audit.economics import run_economics_audit
    from .audit.http import HttpClient
    from .audit.settlements import run_settlement_audit
    from .audit.sources import run_sources_audit
    from .audit.supply import run_supply_audit

    cfg, client = _audit_setup(config_path)
    out_dir, data_dir = Path("reports/audit"), Path("data/audit")
    click.echo("supply…")
    click.echo(f"written: {run_supply_audit(client, cfg, out_dir, data_dir)}")
    click.echo("settlements…")
    iem_client = HttpClient(
        raw_dir=Path("data/raw"), min_interval=cfg.iem_min_interval_s, retries=3, backoff=3.0
    )
    click.echo(f"written: {run_settlement_audit(client, iem_client, cfg, out_dir, data_dir)}")
    click.echo("sources…")
    for path in run_sources_audit(client, cfg, out_dir, data_dir):
        click.echo(f"written: {path}")
    click.echo("economics…")
    click.echo(f"written: {run_economics_audit(cfg, out_dir, data_dir)}")


_DB_PATH = click.Path(path_type=Path)


@main.group()
def db() -> None:
    """Локальный реестр этапа 1 (SQLite, миграции из migrations/sqlite)."""


@db.command("init")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def db_init(db_path: Path) -> None:
    """Применить миграции и создать файл реестра."""
    from .storage.registry import Registry

    registry = Registry(db_path)
    click.echo(f"registry ready: {registry.db_path}")
    registry.close()


@db.command("summary")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def db_summary(db_path: Path) -> None:
    """Показать число записей по таблицам реестра."""
    from .storage.registry import Registry

    registry = Registry(db_path)
    for table, count in registry.counts().items():
        click.echo(f"{table}: {count}")
    registry.close()


@main.group()
def ingest() -> None:
    """Сбор данных в реестр (идемпотентно)."""


@ingest.command("contracts")
@click.option("--series-id", type=int, default=10005, show_default=True)
@click.option("--station", "station_path", type=_AUDIT_CONFIG,
              default=Path("configs/stations/klga.yaml"), show_default=True)
@click.option("--profile", "profile_path", type=_AUDIT_CONFIG,
              default=None, help="YAML профиля; без него — авто-шаблон по станции и единице")
@click.option("--unit", default="F", show_default=True, help="Единица авто-профиля: F или C")
@click.option("--limit", type=int, default=None, help="Ограничить число закрытых событий")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_contracts_cmd(
    series_id: int, station_path: Path, profile_path: Path | None, unit: str,
    limit: int | None, db_path: Path,
) -> None:
    """Загрузить контракты серии Polymarket в реестр."""
    import json as _json
    from decimal import Decimal as _Decimal

    from .audit.http import HttpClient
    from .domain.models import Outcome, ResolutionProfile
    from .ingestion.contracts import ingest_contracts
    from .rules.loader import load_profile, load_station
    from .storage.registry import Registry

    station = load_station(station_path)
    if profile_path is not None:
        profile = load_profile(profile_path).profile
    else:
        split = _Decimal(50) if unit == "F" else _Decimal(20)
        outcomes = [
            Outcome(
                outcome_id="le_split", label=f"≤{split}", lower=None, upper=split,
                lower_inclusive=False, upper_inclusive=True, unit=unit, sort_order=1,
            ),
            Outcome(
                outcome_id="gt_split", label=f">{split}", lower=split, upper=None,
                lower_inclusive=False, upper_inclusive=False, unit=unit, sort_order=2,
            ),
        ]
        profile = ResolutionProfile(
            profile_id=f"{station.station_id}_daily_max_{unit.lower()}", version=1,
            station_id=station.station_id,
            product="auto template daily max (не проверялось)", unit=unit, precision=0,
            outcomes=outcomes,
        )
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"))
    counts = ingest_contracts(
        client, registry, station=station, profile=profile, series_id=series_id, max_events=limit
    )
    click.echo(_json.dumps(counts, ensure_ascii=False))
    registry.close()


@ingest.command("observations")
@click.option("--start", "start_s", required=True, help="Начало периода, локальная дата YYYY-MM-DD")
@click.option("--end", "end_s", required=True, help="Конец периода (включительно), YYYY-MM-DD")
@click.option("--station", "station_path", type=_AUDIT_CONFIG, default=None,
              help="YAML станции; иначе — станция из configs/audit.yaml")
@click.option("--iem-station", default=None, help="Код IEM (например AUS, LGA)")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_observations_cmd(
    start_s: str, end_s: str, station_path: Path | None, iem_station: str | None,
    config_path: Path, db_path: Path
) -> None:
    """Загрузить наблюдения IEM ASOS (tmpf) за локальные даты в реестр."""
    import json as _json
    from datetime import date as _date

    from .audit.config import load_audit_config
    from .audit.http import HttpClient
    from .ingestion.observations import ingest_observations
    from .rules.loader import load_station
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    if station_path is not None:
        st = load_station(station_path)
        station_id, tz_name = st.station_id, st.timezone
        code = iem_station or st.external_ids.get("iem") or cfg.iem_station
    else:
        station_id, tz_name = cfg.station_id, cfg.timezone
        code = iem_station or cfg.iem_station
    registry = Registry(db_path)
    client = HttpClient(
        raw_dir=Path("data/raw"), timeout=120.0, min_interval=cfg.iem_min_interval_s,
        retries=3, backoff=3.0,
    )
    counts = ingest_observations(
        registry,
        client,
        station_code=code,
        station_id=station_id,
        timezone_name=tz_name,
        start=_date.fromisoformat(start_s),
        end=_date.fromisoformat(end_s),
    )
    click.echo(_json.dumps(counts, ensure_ascii=False))
    registry.close()


@ingest.command("forecast")
@click.option("--run", "run_str", required=True, help="UTC-инициализация выпуска, например 2026-12-21T00:00")
@click.option("--model", default="ecmwf_ifs", show_default=True)
@click.option("--forecast-days", type=int, default=3, show_default=True)
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_forecast_cmd(
    run_str: str, model: str, forecast_days: int, config_path: Path, db_path: Path
) -> None:
    """Загрузить один отдельный выпуск Open-Meteo Single Runs в реестр."""
    import json as _json

    from .audit.config import load_audit_config
    from .audit.http import HttpClient
    from .ingestion.forecasts import ingest_forecast_run
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"))
    counts = ingest_forecast_run(
        registry,
        client,
        latitude=cfg.latitude,
        longitude=cfg.longitude,
        run=run_str,
        timezone_name=cfg.timezone,
        model=model,
        forecast_days=forecast_days,
    )
    click.echo(_json.dumps(counts, ensure_ascii=False))
    registry.close()


@main.group()
def lab() -> None:
    """Журнал исследований Predix Lab."""


@lab.command("add")
@click.option("--hypothesis", required=True)
@click.option("--metric", "primary_metric", default=None)
@click.option("--baseline", "baseline_model", default=None)
@click.option("--period", default=None)
@click.option("--success-criterion", "success_criterion", default=None)
@click.option("--decision", default=None)
@click.option("--notes", default=None)
@click.option("--seed", type=int, default=None)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def lab_add(
    hypothesis: str,
    primary_metric: str | None,
    baseline_model: str | None,
    period: str | None,
    success_criterion: str | None,
    decision: str | None,
    notes: str | None,
    seed: int | None,
    db_path: Path,
) -> None:
    """Записать попытку в журнал (до первого сравнения моделей)."""
    from .lab.experiments import add_experiment
    from .storage.registry import Registry

    registry = Registry(db_path)
    exp_id = add_experiment(
        registry,
        hypothesis=hypothesis,
        primary_metric=primary_metric,
        baseline_model=baseline_model,
        period=period,
        success_criterion=success_criterion,
        decision=decision,
        notes=notes,
        seed=seed,
    )
    click.echo(exp_id)
    registry.close()


@lab.command("list")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def lab_list(db_path: Path) -> None:
    """Показать записи журнала экспериментов."""
    from .storage.registry import Registry

    registry = Registry(db_path)
    for row in registry.list_experiments():
        click.echo(
            f"{row['experiment_id']} | {row['created_at']} | {row['decision'] or '—'} | "
            f"{row['hypothesis']}"
        )
    registry.close()


@ingest.command("daily-actuals")
@click.option("--start", "start_s", required=True, help="Начало (локальные даты), YYYY-MM-DD")
@click.option("--end", "end_s", required=True, help="Конец (включительно), YYYY-MM-DD")
@click.option("--station", "station_path", type=_AUDIT_CONFIG, default=None,
              help="YAML станции; иначе — станция из configs/audit.yaml")
@click.option("--iem-station", default=None, help="Код IEM (например AUS, LGA, EGLC)")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_daily_actuals_cmd(
    start_s: str, end_s: str, station_path: Path | None, iem_station: str | None,
    config_path: Path, db_path: Path,
) -> None:
    """Рассчитать и сохранить суточные максимумы °F по IEM ASOS за период."""
    import json as _json
    from datetime import date as _date

    from .audit.config import load_audit_config
    from .audit.http import HttpClient
    from .ingestion.observations import ingest_daily_actuals
    from .rules.loader import load_station
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    if station_path is not None:
        st = load_station(station_path)
        station_id, tz_name = st.station_id, st.timezone
        code = iem_station or st.external_ids.get("iem") or cfg.iem_station
    else:
        station_id, tz_name = cfg.station_id, cfg.timezone
        code = iem_station or cfg.iem_station
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"), timeout=120.0, retries=3, backoff=3.0)
    counts = ingest_daily_actuals(
        registry, client, station_code=code, station_id=station_id,
        timezone_name=tz_name, start=_date.fromisoformat(start_s), end=_date.fromisoformat(end_s),
    )
    click.echo(_json.dumps(counts, ensure_ascii=False))
    registry.close()


@ingest.command("forecast-eve")
@click.option("--start", "start_s", required=True, help="Первая локальная дата события, YYYY-MM-DD")
@click.option("--end", "end_s", required=True, help="Последняя локальная дата события, YYYY-MM-DD")
@click.option("--model", default="ecmwf_ifs", show_default=True)
@click.option("--run-hour", type=int, default=12, show_default=True,
              help="Час UTC выпуска накануне (12 = run D-1 12:00 UTC)")
@click.option("--station", "station_path", type=_AUDIT_CONFIG, default=None,
              help="YAML станции (координаты и пояс); иначе — geometry из configs/audit.yaml")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_forecast_eve_cmd(
    start_s: str, end_s: str, model: str, run_hour: int, station_path: Path | None,
    config_path: Path, db_path: Path,
) -> None:
    """Загрузить выпуски «накануне» (run D-1 run_hour UTC) для дат событий [start, end]."""
    import json as _json
    from datetime import date as _date

    from .audit.config import load_audit_config
    from .audit.http import HttpClient
    from .ingestion.forecasts import ingest_eve_forecasts
    from .rules.loader import load_station
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    if station_path is not None:
        st = load_station(station_path)
        lat, lon, tz_name = st.latitude, st.longitude, st.timezone
    else:
        lat, lon, tz_name = cfg.latitude, cfg.longitude, cfg.timezone
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"))
    counts = ingest_eve_forecasts(
        registry, client, latitude=lat, longitude=lon,
        timezone_name=tz_name, start=_date.fromisoformat(start_s),
        end=_date.fromisoformat(end_s), model=model, run_hour=run_hour,
    )
    click.echo(_json.dumps(counts, ensure_ascii=False))
    registry.close()


@ingest.command("market")
@click.option("--trades-limit", type=int, default=200, show_default=True)
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_market_cmd(trades_limit: int, config_path: Path, db_path: Path) -> None:
    """Снять текущий стакан YES/NO и сделки торгующегося события серии."""
    import json as _json

    from .audit.config import load_audit_config
    from .audit.http import HttpClient
    from .ingestion.markets import ingest_market_snapshot
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"))
    counts = ingest_market_snapshot(client, registry, series_id=cfg.series_id, trades_limit=trades_limit)
    click.echo(_json.dumps(counts, ensure_ascii=False))
    registry.close()


@ingest.command("prices")
@click.option("--events", "n_events", type=int, default=12, show_default=True)
@click.option("--decision-hour", type=int, default=12, show_default=True,
              help="Час локального момента решения (по умолчанию T-1 12:00)")
@click.option("--offset-days", type=int, default=-1, show_default=True)
@click.option("--station-id", default=None, help="Станция (по умолчанию из configs/audit.yaml)")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_prices_cmd(
    n_events: int, decision_hour: int, offset_days: int, station_id: str | None,
    config_path: Path, db_path: Path,
) -> None:
    """Запросить цены YES-токенов всех диапазонов на момент решения (history as_of)."""
    import json as _json

    from .audit.config import load_audit_config
    from .audit.http import HttpClient
    from .ingestion.markets import ingest_prices_for_closed
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"))
    counts = ingest_prices_for_closed(
        client, registry, station_id=station_id or cfg.station_id, n_events=n_events,
        decision_hour_local=decision_hour, decision_offset_days=offset_days,
    )
    click.echo(_json.dumps(counts, ensure_ascii=False))
    registry.close()


@ingest.command("series")
@click.option("--csv", "csv_path", type=_DB_PATH,
              default=Path("reports/landscape/weather_series.csv"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def ingest_series_cmd(csv_path: Path, db_path: Path) -> None:
    """Загрузить реестр погодных серий Polymarket из CSV (series_id, slug, kind, …)."""
    import csv as _csv
    import json as _json

    from .storage.registry import Registry

    rows = list(_csv.DictReader(csv_path.open(encoding="utf-8-sig")))
    payload = []
    for r in rows:
        slug = r.get("slug") or ""
        city = slug.split("-daily-")[0].replace("-", " ") if "-daily-" in slug else slug
        payload.append(
            {
                "series_id": r.get("series_id"),
                "slug": slug,
                "title": r.get("title"),
                "kind": r.get("kind"),
                "city": city or None,
                "active": 1 if str(r.get("active")).lower() == "true" else 0,
                "recurrence": r.get("recurrence"),
                "volume24hr": float(r["volume24hr"]) if r.get("volume24hr") else None,
                "checked_at": r.get("checked_at"),
            }
        )
    registry = Registry(db_path)
    n = registry.upsert_weather_series(payload)
    click.echo(_json.dumps({"series": n}, ensure_ascii=False))
    registry.close()


@main.group()
def job() -> None:
    """Задания с ключом повторного запуска."""


@job.command("daily")
@click.option("--date", "date_s", default=None,
              help="Локальная дата YYYY-MM-DD (по умолчанию сегодня по поясу станции)")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--station", "station_path", type=_AUDIT_CONFIG,
              default=Path("configs/stations/klga.yaml"), show_default=True)
@click.option("--profile", "profile_path", type=_AUDIT_CONFIG,
              default=Path("configs/resolution_profiles/klga_daily_max_v1.example.yaml"),
              show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def job_daily_cmd(
    date_s: str | None, config_path: Path, station_path: Path, profile_path: Path, db_path: Path
) -> None:
    """Ежедневное задание: контракты → наблюдения за вчера → выпуск накануне → снимок стакана.

    Ключ повторного запуска — локальная дата; повторный запуск после success пропускается.
    """
    import json as _json
    from datetime import date as _date
    from datetime import datetime as _dt
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from .audit.config import load_audit_config
    from .audit.http import HttpClient
    from .ingestion.contracts import ingest_contracts
    from .ingestion.forecasts import ingest_eve_forecasts
    from .ingestion.markets import ingest_market_snapshot
    from .ingestion.observations import ingest_observations
    from .rules.loader import load_profile, load_station
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    tz = ZoneInfo(cfg.timezone)
    day = _date.fromisoformat(date_s) if date_s else _dt.now(tz).date()
    run_key = day.isoformat()
    registry = Registry(db_path)
    prev = registry.get_job_run("daily", run_key)
    if prev and prev["status"] == "success":
        click.echo(_json.dumps({"status": "skipped", "run_key": run_key,
                                "reason": "already success"}, ensure_ascii=False))
        registry.close()
        return
    registry.start_job("daily", run_key)
    counters: dict = {}
    errors: list[str] = []
    try:
        station = load_station(station_path)
        profile = load_profile(profile_path).profile
        client = HttpClient(raw_dir=Path("data/raw"))
        counters["contracts"] = ingest_contracts(
            client, registry, station=station, profile=profile,
            series_id=cfg.series_id, max_events=20,
        )
        yesterday = day - timedelta(days=1)
        iem_client = HttpClient(
            raw_dir=Path("data/raw"), min_interval=cfg.iem_min_interval_s, retries=3, backoff=3.0
        )
        counters["observations"] = ingest_observations(
            registry, iem_client, station_code=cfg.iem_station, station_id=cfg.station_id,
            timezone_name=cfg.timezone, start=yesterday, end=yesterday,
        )
        counters["forecast_eve"] = ingest_eve_forecasts(
            registry, client, latitude=cfg.latitude, longitude=cfg.longitude,
            timezone_name=cfg.timezone, start=day, end=day, model="ecmwf_ifs", run_hour=12,
        )
        counters["market"] = ingest_market_snapshot(client, registry, series_id=cfg.series_id)
        status = "success"
    except Exception as exc:  # noqa: BLE001 - фиксируем сбой задания в job_runs
        status = "failed"
        errors.append(f"{type(exc).__name__}: {exc}")
    registry.finish_job("daily", run_key, status, counters, "; ".join(errors) or None)
    click.echo(_json.dumps({"status": status, "run_key": run_key, "counters": counters,
                            "errors": errors}, ensure_ascii=False, default=str))
    registry.close()


@job.command("intraday")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/shadow.yaml"), show_default=True)
@click.option("--now", "now_s", default=None,
              help="Момент UTC для повтора, например 2026-12-23T12:05:00Z (по умолчанию сейчас)")
@click.option("--observations/--no-observations", default=True, show_default=True,
              help="Писать наблюдения IEM ASOS за текущие сутки по станциям")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def job_intraday_cmd(
    config_path: Path, now_s: str | None, observations: bool, db_path: Path
) -> None:
    """Теневой режим: BBO (top-N) каждые 5 минут, полный стакан каждые 30 минут и у моментов
    решения, сделки, наблюдения IEM ASOS; обновляет открытые события серий."""
    import json as _json
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    from .audit.http import HttpClient
    from .audit.timeutil import parse_utc
    from .ingestion.shadow import load_shadow_config, run_intraday
    from .storage.registry import Registry

    cfg = load_shadow_config(config_path)
    if now_s is not None:
        now = parse_utc(now_s)
        if now is None:
            raise click.BadParameter(f"не удалось разобрать --now: {now_s}")
    else:
        now = _dt.now(_tz.utc)
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"), timeout=30.0, retries=2, backoff=2.0)
    iem_client = HttpClient(
        raw_dir=Path("data/raw"), timeout=15.0, retries=0, min_interval=1.2
    )
    result = run_intraday(
        registry, client, cfg, now=now, iem_client=iem_client, collect_observations=observations,
    )
    click.echo(_json.dumps(result, ensure_ascii=False, default=str))
    registry.close()
    if result["status"] in ("partial", "failed"):
        raise click.ClickException("Intraday collection incomplete")


@job.command("prices")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/shadow.yaml"), show_default=True)
@click.option("--now", "now_s", default=None,
              help="Момент UTC для повтора, например 2026-12-23T17:05:00Z (по умолчанию сейчас)")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def job_prices_cmd(config_path: Path, now_s: str | None, db_path: Path) -> None:
    """Теневой режим: цены as_of на моменты T-1 12:00, T-1 18:00, T 08:00, T 12:00 (локально)."""
    import json as _json
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    from .audit.http import HttpClient
    from .audit.timeutil import parse_utc
    from .ingestion.shadow import load_shadow_config, run_prices_job
    from .storage.registry import Registry

    cfg = load_shadow_config(config_path)
    if now_s is not None:
        now = parse_utc(now_s)
        if now is None:
            raise click.BadParameter(f"не удалось разобрать --now: {now_s}")
    else:
        now = _dt.now(_tz.utc)
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"), timeout=30.0, retries=2, backoff=2.0)
    result = run_prices_job(registry, client, cfg, now=now)
    click.echo(_json.dumps(result, ensure_ascii=False, default=str))
    registry.close()


@job.command("daily-cities")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/shadow.yaml"), show_default=True)
@click.option("--date", "date_s", default=None,
              help="Локальная дата YYYY-MM-DD (по умолчанию сегодня по поясу станции)")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def job_daily_cities_cmd(config_path: Path, date_s: str | None, db_path: Path) -> None:
    """Ежедневное обслуживание всех станций теневого режима: контракты и итоги, наблюдения и
    суточные факты за вчера, выпуски ECMWF+GFS «накануне» на сегодня."""
    import json as _json
    from datetime import date as _date

    from .audit.http import HttpClient
    from .ingestion.shadow import load_shadow_config, run_daily_shadow
    from .storage.registry import Registry

    cfg = load_shadow_config(config_path)
    day = _date.fromisoformat(date_s) if date_s else None
    registry = Registry(db_path)
    client = HttpClient(raw_dir=Path("data/raw"), timeout=30.0, retries=2, backoff=2.0)
    iem_client = HttpClient(
        raw_dir=Path("data/raw"), timeout=150.0, retries=4, backoff=3.0, min_interval=2.0
    )
    result = run_daily_shadow(registry, client, iem_client, cfg, day=day)
    click.echo(_json.dumps(result, ensure_ascii=False, default=str))
    registry.close()


@job.command("status")
@click.option("--limit", type=int, default=10, show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def job_status_cmd(limit: int, db_path: Path) -> None:
    """Последние запуски заданий и алерты теневого режима."""
    from .storage.registry import Registry

    registry = Registry(db_path)
    for row in registry.list_job_runs(limit=limit):
        click.echo(
            f"{row['started_at']} | {row['job_name']} | {row['run_key']} | {row['status']} | "
            f"{row['counters_json'] or ''} | {row['error'] or ''}"
        )
    alerts = registry.list_job_alerts(limit=limit)
    if alerts:
        click.echo("--- alerts")
        for a in alerts:
            click.echo(f"{a['created_at']} | {a['job_name']} | {a['kind']} | {a['message']}")
    registry.close()


@main.group()
def evaluate() -> None:
    """Оценка моделей и проверка гипотез."""


@evaluate.command("mvp")
@click.option("--start", "start_s", required=True, help="Начало тестового окна, YYYY-MM-DD")
@click.option("--end", "end_s", required=True, help="Конец тестового окна, YYYY-MM-DD")
@click.option("--train-start", "train_start_s", default=None,
              help="Начало периода обучения ошибок NWP (по умолчанию = --start)")
@click.option("--model", default="ecmwf_ifs", show_default=True)
@click.option("--second-model", "second_model", default=None,
              help="Вторая модель для ансамбля, например gfs_global")
@click.option("--run-hour", type=int, default=12, show_default=True)
@click.option("--clim-window", type=int, default=15, show_default=True)
@click.option("--min-train", type=int, default=10, show_default=True)
@click.option("--station", "station_path", type=_AUDIT_CONFIG, default=None,
              help="YAML станции; иначе — станция из configs/audit.yaml")
@click.option("--config", "config_path", type=_AUDIT_CONFIG,
              default=Path("configs/audit.yaml"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def evaluate_mvp_cmd(
    start_s: str, end_s: str, train_start_s: str | None, model: str, second_model: str | None,
    run_hour: int, clim_window: int, min_train: int, station_path: Path | None,
    config_path: Path, db_path: Path,
) -> None:
    """Погодный MVP: климатология, NWP + ошибки, сравнение с рынком, проверка H1/H2."""
    import json as _json
    from datetime import date as _date

    from .audit.config import load_audit_config
    from .models.mvp import run_mvp_evaluation
    from .rules.loader import load_station
    from .storage.registry import Registry

    cfg = load_audit_config(config_path)
    if station_path is not None:
        st = load_station(station_path)
        station_id, tz_name = st.station_id, st.timezone
    else:
        station_id, tz_name = cfg.station_id, cfg.timezone
    registry = Registry(db_path)
    result = run_mvp_evaluation(
        registry, station_id=station_id, timezone_name=tz_name,
        start=_date.fromisoformat(start_s), end=_date.fromisoformat(end_s),
        train_start=_date.fromisoformat(train_start_s) if train_start_s else None,
        out_dir=Path("reports/eval"), data_dir=Path("data/eval"), model=model,
        second_model=second_model, run_hour=run_hour, clim_half_window=clim_window,
        min_train=min_train,
    )
    click.echo("written: reports/eval/mvp_report.md")
    m = result["metrics"]
    click.echo(_json.dumps({
        "rows": result["dataset"]["rows_used"],
        "clim_brier": m["clim"]["brier"], "nwp_brier": m["nwp"]["brier"],
        "clim_crps": m["clim"]["crps"], "nwp_crps": m["nwp"]["crps"],
        "market_events": result["market"].get("n_events"),
    }, ensure_ascii=False, default=str))
    registry.close()


@evaluate.command("cities")
@click.option("--stations", "stations_s",
              default="KAUS,KDAL,KORD,KMIA,KSEA,KDEN,KATL,KHOU,KLGA", show_default=True,
              help="Список station_id через запятую")
@click.option("--start", "start_s", required=True)
@click.option("--end", "end_s", required=True)
@click.option("--train-start", "train_start_s", default=None)
@click.option("--model", default="ecmwf_ifs", show_default=True)
@click.option("--second-model", "second_model", default="gfs_global", show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def evaluate_cities_cmd(
    stations_s: str, start_s: str, end_s: str, train_start_s: str | None,
    model: str, second_model: str, db_path: Path,
) -> None:
    """Мультигородская оценка H1: пул и срезы по городам."""
    import json as _json
    from datetime import date as _date

    from .models.multicity import evaluate_cities
    from .storage.registry import Registry

    registry = Registry(db_path)
    result = evaluate_cities(
        registry,
        station_ids=[s.strip() for s in stations_s.split(",") if s.strip()],
        start=_date.fromisoformat(start_s), end=_date.fromisoformat(end_s),
        train_start=_date.fromisoformat(train_start_s) if train_start_s else None,
        model=model, second_model=second_model,
    )
    click.echo("written: reports/eval/mvp_multi_city.md")
    click.echo(_json.dumps(result["pooled"], ensure_ascii=False, default=str))
    registry.close()


_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_RISK_CONFIG = _REPO_ROOT / "configs" / "go_no_go.yaml"


@main.command("decide")
@click.option("--event-slug", default=None, help="Slug события Polymarket")
@click.option("--event-id", default=None, help="event_id в реестре (polymarket:<id>)")
@click.option("--decision-at", default=None, help="Момент решения UTC, по умолчанию сейчас")
@click.option("--size", type=int, default=100, show_default=True)
@click.option("--bankroll", type=float, default=500.0, show_default=True)
@click.option("--min-edge", type=float, default=0.05, show_default=True)
@click.option("--min-ev", type=float, default=5.0, show_default=True,
              help="Минимальный EV на заявку, $ (go_no_go: edge.min_ev_usd_per_order = 5.0)")
@click.option("--risk-config", "risk_config", type=_DB_PATH, default=_DEFAULT_RISK_CONFIG,
              show_default=True,
              help="Путь к go_no_go.yaml; по умолчанию — configs/go_no_go.yaml от корня репозитория "
                   "(не от текущего каталога), чтобы риск-лимиты не отключались молча")
@click.option("--limit-price", type=float, default=None)
@click.option("--allow-partial/--no-allow-partial", default=True, show_default=True)
@click.option("--side", type=click.Choice(["auto", "YES", "NO"], case_sensitive=False),
              default="auto", show_default=True, help="Сторона: auto (лучший EV), YES или NO")
@click.option("--require-verified-rules/--allow-unverified-research", default=True,
              help="Требовать статус RULES_VERIFIED у профиля правил (иначе RULES_NOT_VERIFIED)")
@click.option("--second-model", default="gfs_global", show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def decide_cmd(
    event_slug: str | None, event_id: str | None, decision_at: str | None, size: int,
    bankroll: float, min_edge: float, min_ev: float, risk_config: Path,
    limit_price: float | None,
    allow_partial: bool, side: str, require_verified_rules: bool, second_model: str,
    db_path: Path,
) -> None:
    """Решение по событию: вероятности модели против стакана YES/NO, EV, риск-лимиты, бумажная заявка."""
    import json as _json

    from .execution.paper import run_decide
    from .storage.registry import Registry

    if not event_slug and not event_id:
        raise click.UsageError("нужен --event-slug или --event-id")
    if not risk_config.exists():
        raise click.ClickException(f"risk config not found: {risk_config}")
    registry = Registry(db_path)
    if event_id is None:
        row = registry.conn.execute(
            "SELECT event_id FROM events WHERE slug=?", (event_slug,)
        ).fetchone()
        if row is None:
            registry.close()
            raise click.ClickException(f"event not found by slug: {event_slug}")
        event_id = row["event_id"]
    payload = run_decide(
        registry, event_id=event_id, decision_at=decision_at, size=size,
        bankroll=bankroll, min_edge=min_edge, min_ev=min_ev,
        limit_price=limit_price, allow_partial=allow_partial, side=side,
        require_verified_rules=require_verified_rules, second_model=second_model,
        risk_config=risk_config,
    )
    click.echo(_json.dumps({
        "decision_id": payload["decision_id"],
        "status": payload["status"],
        "reasons": payload["reasons"],
        "prob_source": payload["prob_source"],
        "chosen_outcome_id": payload["chosen_outcome_id"],
        "chosen_side": payload.get("chosen_side"),
        "inputs_hash": payload.get("inputs_hash"),
        "order": payload.get("order"),
        "report": payload.get("report_path"),
        "reused": payload.get("reused", False),
    }, ensure_ascii=False, default=str))
    registry.close()


@main.command("reconcile")
@click.option("--out", "out_path", type=_DB_PATH, default=Path("reports/decisions/reconcile.md"),
              show_default=True, help="Markdown-сводка")
@click.option("--data", "data_dir", type=_DB_PATH, default=Path("data/decisions"), show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def reconcile_cmd(out_path: Path, data_dir: Path, db_path: Path) -> None:
    """Сверка бумажных заявок с расчётами событий: SETTLEMENT в ledger, сводка VOID/DISPUTED/MISSING."""
    import json as _json

    from .execution.reconcile import run_reconcile
    from .storage.registry import Registry

    registry = Registry(db_path)
    result = run_reconcile(registry, out_dir=out_path.parent, data_dir=data_dir)
    click.echo("written: " + str(out_path))
    click.echo(_json.dumps(result["counters"], ensure_ascii=False, default=str))
    registry.close()


@main.command("decisions")
@click.option("--limit", type=int, default=10, show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def decisions_cmd(limit: int, db_path: Path) -> None:
    """Показать последние решения (бумажная торговля)."""
    from .storage.registry import Registry

    registry = Registry(db_path)
    for row in registry.list_decisions(limit):
        click.echo(
            f"{row['decision_id']} | {row['status']} | {row['reasons_json']} | ev={row['ev']}"
        )
    registry.close()


@main.command("dashboard")
@click.option("--out", "out_path", type=_DB_PATH, default=Path("reports/dashboard.html"),
              show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def dashboard_cmd(out_path: Path, db_path: Path) -> None:
    """Собрать автономный HTML-дашборд исследования (аудит, MVP, решение)."""
    from .reporting.dashboard import write_dashboard

    path = write_dashboard(out_path, data_dir=Path("data"), db_path=db_path)
    click.echo(f"written: {path}")


@evaluate.command("h3")
@click.option("--start", "start_s", required=True, help="Начало окна (UTC), YYYY-MM-DD")
@click.option("--end", "end_s", required=True, help="Конец окна (UTC), YYYY-MM-DD (включительно)")
@click.option("--window-min", type=click.IntRange(min=1), default=30, show_default=True, help="Окно реакции, минуты")
@click.option("--max-lag-min", type=click.IntRange(min=0), default=60, show_default=True,
              help="Максимальная задержка появления наблюдения в системе, минуты")
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"), show_default=True)
def evaluate_h3_cmd(start_s: str, end_s: str, window_min: int, max_lag_min: int, db_path: Path) -> None:
    """H3: реакция цен на новые наблюдения METAR (задержка/проскальзывание), предварительно."""
    import json as _json
    from datetime import date as _date

    from .models.h3 import run_h3_evaluation
    from .storage.registry import Registry

    registry = Registry(db_path)
    res = run_h3_evaluation(
        registry, start=_date.fromisoformat(start_s), end=_date.fromisoformat(end_s),
        window_minutes=window_min, max_lag_minutes=max_lag_min,
        out_dir=Path("reports/eval"), data_dir=Path("data/eval"),
    )
    click.echo("written: reports/eval/h3.md")
    click.echo(_json.dumps(res["summary"], ensure_ascii=False, default=str))
    registry.close()


@evaluate.command("timing")
@click.option("--start", default="2026-11-01", show_default=True)
@click.option("--test", default="2026-12-01", show_default=True)
@click.option("--end", default="2026-12-21", show_default=True)
@click.option("--db", "db_path", type=_DB_PATH, default=Path("data/predix.db"))
def evaluate_timing(start, test, end, db_path):
    """Проверка выбора времени по городам и поправки за 45 дней."""
    from datetime import date
    from .models.timing import run
    from .ingestion.shadow import load_shadow_config
    from .storage.registry import Registry

    stations = [s.station.station_id for s in load_shadow_config("configs/shadow.yaml").series]
    reg = Registry(db_path)
    try:
        run(reg, date.fromisoformat(start), date.fromisoformat(test), date.fromisoformat(end), stations)
    finally:
        reg.close()
    click.echo("reports/eval/timing.md")
