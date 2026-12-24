"""Модель события и загрузка локальных отчётов (идемпотентно, только чтение).

Читает:
- data/decisions/decision-*.json — бумажные заявки (виртуальные, не отправлены);
- data/decisions/reconcile.json — статус расчёта;
- reports/eval/timing.json — архивные оценки (eval, без момента решения);
- data/predix.db (только чтение через SQLite URI mode=ro) — станция события.

Все внешние строки экранируются перед вставкой в HTML.
"""
from __future__ import annotations

import html
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
TIMEZONE = "UTC"
# Архивные оценки показываются в отдельном режиме и по умолчанию усечены.
DEFAULT_ARCHIVE_LIMIT = 50


# ---------------------------------------------------------------------------
# Форматирование
# ---------------------------------------------------------------------------

def esc(value: Any) -> str:
    """Экранирование внешнего текста для HTML (включая кавычки атрибутов)."""
    return html.escape(str(value), quote=True)


def fmt_money(value: Any, digits: int = 2) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if v != v:  # NaN
        return "—"
    s = f"{v:,.{digits}f}"
    return "$" + s.replace(",", " ").replace(".", ",")


def fmt_prob(value: Any, digits: int = 1) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if v != v:
        return "—"
    return f"{v * 100:.{digits}f}%".replace(".", ",")


def fmt_price(value: Any) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if v != v:
        return "—"
    return f"${v:.4f}".replace(".", ",")


def fmt_dt(value: Any) -> str:
    """Отображение ISO-времени без изменений (UTC)."""
    if not value:
        return "—"
    return str(value)


def fmt_snapshot(value: Any) -> str:
    """Короткая дата среза: «YYYY-MM-DD HH:MM UTC»; при отказе — как есть."""
    if not value:
        return "—"
    text = str(value)
    try:
        if len(text) >= 16:
            return f"{text[:10]} {text[11:16]} UTC"
    except Exception:
        pass
    return text


# ---------------------------------------------------------------------------
# Модель события
# ---------------------------------------------------------------------------

@dataclass
class DashboardEvent:
    uid: str
    kind: str                # paper | archive | demo
    station: str | None
    event_id: str
    event_slug: str | None
    day: str | None          # YYYY-MM-DD
    title: str
    status: str              # FILLED | PENDING | REJECTED | ARCHIVE
    status_label: str
    price: float | None      # VWAP (бумага) или цена выбранного момента (архив)
    price_note: str | None
    volume: float | None     # шт филл (бумага); None у архива
    pnl: float | None        # PnL выбранного момента (архив); None у бумаги/демо
    hit: bool | None         # архив: исход выиграл
    source_file: str
    source_label: str
    decision_at: str | None
    settlement: str | None
    forecast: dict | None
    reject_reason: str | None
    completeness_present: int
    completeness_total: int
    fields_missing: list[str]
    note: str | None
    selected_moment: str | None = None

    # ------------------------------------------------------------------
    @property
    def completeness_share(self) -> float | None:
        if not self.completeness_total:
            return None
        return self.completeness_present / self.completeness_total

    @property
    def kind_label(self) -> str:
        return {
            "paper": "Бумажная",
            "archive": "Архивная",
            "demo": "Демо",
        }.get(self.kind, self.kind)

    @property
    def search_text(self) -> str:
        return " ".join(
            str(x) for x in (self.uid, self.station, self.event_id, self.event_slug, self.day, self.title) if x
        ).lower()

    def to_dict(self) -> dict:
        return {
            "uid": self.uid,
            "kind": self.kind,
            "kind_label": self.kind_label,
            "station": self.station,
            "event_id": self.event_id,
            "event_slug": self.event_slug,
            "day": self.day,
            "title": self.title,
            "status": self.status,
            "status_label": self.status_label,
            "price": self.price,
            "price_note": self.price_note,
            "volume": self.volume,
            "pnl": self.pnl,
            "hit": self.hit,
            "source_file": self.source_file,
            "source_label": self.source_label,
            "decision_at": self.decision_at,
            "settlement": self.settlement,
            "forecast": self.forecast,
            "reject_reason": self.reject_reason,
            "completeness_present": self.completeness_present,
            "completeness_total": self.completeness_total,
            "completeness_share": self.completeness_share,
            "fields_missing": self.fields_missing,
            "note": self.note,
            "selected_moment": self.selected_moment,
            "search_text": self.search_text,
        }


def count_fields(present: list[bool], total: int, missing: list[str]) -> tuple[int, int]:
    """Сколько полей заполнено из общего числа."""
    present_count = sum(1 for p in present if p)
    return present_count, total


# ---------------------------------------------------------------------------
# Загрузка бумажных заявок
# ---------------------------------------------------------------------------

def load_reconcile(root: Path) -> dict:
    rc_path = root / "data" / "decisions" / "reconcile.json"
    if not rc_path.exists():
        return {}
    try:
        data = json.loads(rc_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    items = {}
    for item in data.get("items", []):
        if item.get("decision_id"):
            items[item["decision_id"]] = item
    return items


def lookup_station(root: Path, event_id: str) -> str | None:
    """Станция события из реестра (только чтение). None при отсутствии/ошибке."""
    db = root / "data" / "predix.db"
    if not db.exists():
        return None
    try:
        uri = "file:" + str(db.resolve()).replace("\\", "/") + "?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        row = con.execute(
            "SELECT station_id FROM events WHERE event_id=?", (event_id,)
        ).fetchone()
        con.close()
        return row[0] if row else None
    except Exception:
        return None


def _decision_to_event(decision: dict, rel_file: str, settlement: dict | None) -> DashboardEvent:
    event_id = decision.get("event_id")
    order = decision.get("order") or {}
    chosen_row = next(
        (r for r in (decision.get("rows") or []) if r.get("outcome_id") == decision.get("chosen_outcome_id")),
        None,
    )
    forecast = decision.get("forecast") or {}
    station = lookup_station(REPO_ROOT, event_id) if event_id else None

    vwap = order.get("vwap")
    try:
        price = float(vwap) if vwap is not None else None
    except (TypeError, ValueError):
        price = None

    volume: float | None = None
    try:
        if order.get("filled") is not None:
            volume = float(order["filled"])
    except (TypeError, ValueError):
        volume = None

    prob = chosen_row.get("prob") if chosen_row else None
    forecast_block = {
        "run_time": forecast.get("run_time"),
        "T": forecast.get("T"),
        "T2": forecast.get("T2"),
        "day": forecast.get("day"),
        "label": (chosen_row or {}).get("label"),
        "prob": prob,
        "errors_n": forecast.get("errors_n"),
    } if forecast or chosen_row else None

    fields = [
        bool(rel_file),
        bool(decision.get("decision_at")),
        station is not None,
        forecast_block is not None,
        price is not None,
        volume is not None,
        bool(order.get("status")),
        settlement is not None,
    ]
    present, total = count_fields(fields, 8, [])

    missing: list[str] = []
    if not rel_file: missing.append("source")
    if not decision.get("decision_at"): missing.append("время решения")
    if station is None: missing.append("станция")
    if forecast_block is None or not forecast_block.get("run_time"): missing.append("прогноз")
    if price is None: missing.append("цена")
    if volume is None: missing.append("объём")
    if not order.get("status"): missing.append("статус")
    if settlement is None: missing.append("расчёт")

    settlement_status = None
    if settlement:
        settlement_status = settlement.get("settlement_status")

    return DashboardEvent(
        uid=str(decision.get("decision_id") or rel_file),
        kind="paper",
        station=station,
        event_id=str(event_id or ""),
        event_slug=decision.get("event_slug"),
        day=(forecast.get("day") if forecast else None) or "",
        title=decision.get("event_slug") or str(event_id or ""),
        status=str(order.get("status") or "UNKNOWN"),
        status_label=str(order.get("status") or "UNKNOWN"),
        price=price,
        price_note="VWAP",
        volume=volume,
        pnl=None,
        hit=None,
        source_file=rel_file,
        source_label="Бумажная запись (виртуальная заявка, не отправлена)",
        decision_at=decision.get("decision_at"),
        settlement=settlement_status,
        forecast=forecast_block,
        reject_reason=None,
        completeness_present=present,
        completeness_total=total,
        fields_missing=missing,
        note=None,
    )


def load_paper_events(root: Path) -> list[DashboardEvent]:
    decisions_dir = root / "data" / "decisions"
    if not decisions_dir.exists():
        return []
    reconcile = load_reconcile(root)
    root_path = REPO_ROOT
    events: list[DashboardEvent] = []
    for path in sorted(decisions_dir.glob("decision-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        rel = path.relative_to(root_path).as_posix()
        decision_id = data.get("decision_id")
        settlement = reconcile.get(decision_id) if decision_id else None
        # Найдём оставшиеся поля расчёта по order_id
        if settlement is None:
            order_id = (data.get("order") or {}).get("order_id")
            if order_id:
                for item in load_reconcile(root).values():
                    if item.get("order_id") == order_id:
                        settlement = item
                        break
        events.append(_decision_to_event(data, rel, settlement))
    return events


# ---------------------------------------------------------------------------
# Загрузка архивных оценок
# ---------------------------------------------------------------------------

def load_archive_events(root: Path, limit: int | None = None) -> list[DashboardEvent]:
    timing_path = root / "reports" / "eval" / "timing.json"
    if not timing_path.exists():
        return []
    try:
        data = json.loads(timing_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    windows = data.get("windows") or []
    events: list[DashboardEvent] = []
    rel_file = timing_path.relative_to(REPO_ROOT).as_posix() if timing_path.is_relative_to(REPO_ROOT) else str(timing_path)
    for station_id, block in (data.get("stations") or {}).items():
        selected = block.get("selected")
        try:
            idx = windows.index(selected) if selected else 2
        except ValueError:
            idx = 2
        for row in block.get("rows") or []:
            prices = row.get("prices") or []
            pnls = row.get("pnl") or []
            price = prices[idx] if idx < len(prices) else None
            pnl = pnls[idx] if idx < len(pnls) else None
            try:
                price = float(price) if price is not None else None
            except (TypeError, ValueError):
                price = None
            try:
                pnl = float(pnl) if pnl is not None else None
            except (TypeError, ValueError):
                pnl = None
            try:
                hit = bool(row.get("hit"))
            except Exception:
                hit = None
            fields = [price is not None, hit is not None]
            missing: list[str] = []
            if price is None: missing.append("цена")
            if hit is None: missing.append("исход")
            # Архивные записи не содержат момента решения, прогноза и объёма
            missing += ["время решения", "прогноз", "объём"]
            present_count = sum(fields)
            total = 7
            events.append(DashboardEvent(
                uid=f"archive:{station_id}:{row.get('day')}:{row.get('outcome')}",
                kind="archive",
                station=station_id,
                event_id=str(row.get("event") or ""),
                event_slug=None,
                day=row.get("day"),
                title=f"{station_id} · {row.get('day')}",
                status="ARCHIVE",
                status_label="Архивная оценка",
                price=price,
                price_note="цена момента",
                volume=None,
                pnl=pnl,
                hit=hit,
                source_file=rel_file,
                source_label="Архивный отчёт оценки (eval), не факт",
                decision_at=None,
                settlement=None,
                forecast=None,
                reject_reason=None,
                completeness_present=present_count,
                completeness_total=total,
                fields_missing=missing,
                note=None,
                selected_moment=selected,
            ))
    if limit is not None:
        events = events[-limit:] if limit > 0 else []
    return events


# ---------------------------------------------------------------------------
# Сборка страницы
# ---------------------------------------------------------------------------

def build_payload(
    root: Path | None = None,
    *,
    demo: bool = True,
    include_archive: bool = True,
    archive_limit: int | None = None,
) -> dict:
    """Собрать payload страницы из локальных источников (только чтение)."""
    root = Path(root).resolve() if root else REPO_ROOT
    paper = load_paper_events(root)
    archive_total = 0
    archive: list[DashboardEvent] = []
    if include_archive:
        all_archive = load_archive_events(root, limit=None)
        archive_total = len(all_archive)
        if archive_limit is None:
            archive = all_archive
        else:
            archive = all_archive[-archive_limit:] if archive_limit > 0 else []
    demo_events: list[DashboardEvent] = []
    if demo:
        from .demo import demo_failure
        demo_events = [demo_failure()]
    events = paper + demo_events + archive

    snapshot_candidates: list[str] = []
    for ev in events:
        ts = ev.decision_at or ev.day
        if ts:
            snapshot_candidates.append(ts)
    # Из reconcile брать created_at как свидетельство среза
    rc_path = root / "data" / "decisions" / "reconcile.json"
    if rc_path.exists():
        try:
            rc = json.loads(rc_path.read_text(encoding="utf-8"))
            ts = rc.get("created_at")
            if ts:
                snapshot_candidates.append(ts)
        except Exception:
            pass
    snapshot_at = max(snapshot_candidates) if snapshot_candidates else None

    source_files: list[str] = []
    for f in ("data/decisions/decision-*.json", "data/decisions/reconcile.json", "reports/eval/timing.json"):
        pattern = root / f
        if any(pattern.parent.glob(pattern.name)):
            source_files.append(f)

    real_count = len(paper)
    archive_count = len(archive)
    demo_count = len(demo_events)

    return {
        "meta": {
            "title": "Predix Weather · Панель события и журнала отказов",
            "snapshot_at": snapshot_at,
            "snapshot_source": "data/decisions/reconcile.json / decision-*.json" if paper else (
                "reports/eval/timing.json" if archive else "демо"
            ),
            "demo_present": demo_count > 0,
            "real_count": real_count,
            "archive_count": archive_count,
            "archive_total": archive_total,
            "archive_limit": archive_limit,
            "archive_truncated": include_archive and archive_limit is not None and archive_total > archive_count,
            "demo_count": demo_count,
            "total_events": len(events),
            "source_files": source_files,
        },
        "events": [ev.to_dict() for ev in events],
    }
