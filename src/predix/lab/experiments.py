from __future__ import annotations

import json

from ..storage.registry import Registry, utc_now


def _dump(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def add_experiment(
    registry: Registry,
    *,
    hypothesis: str,
    primary_metric: str | None = None,
    baseline_model: str | None = None,
    period: str | None = None,
    stations=None,
    horizons=None,
    data_versions=None,
    features=None,
    params=None,
    seed: int | None = None,
    success_criterion: str | None = None,
    viewed_periods=None,
    variants_viewed: int | None = None,
    metrics=None,
    errors: str | None = None,
    decision: str | None = None,
    notes: str | None = None,
    experiment_id: str | None = None,
) -> str:
    """Записать попытку в журнал Predix Lab (начиная с первой, до сравнения моделей)."""
    exp_id = experiment_id or registry.next_experiment_id()
    record = {
        "experiment_id": exp_id,
        "created_at": utc_now(),
        "hypothesis": hypothesis,
        "primary_metric": primary_metric,
        "baseline_model": baseline_model,
        "period": period,
        "stations": _dump(stations),
        "horizons": _dump(horizons),
        "data_versions": _dump(data_versions),
        "features": _dump(features),
        "params_json": _dump(params),
        "seed": seed,
        "success_criterion": success_criterion,
        "viewed_periods": _dump(viewed_periods),
        "variants_viewed": variants_viewed,
        "metrics_json": _dump(metrics),
        "errors": errors,
        "decision": decision,
        "notes": notes,
    }
    return registry.add_experiment(record)
