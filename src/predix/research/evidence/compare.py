"""Сравнение двух версий текста правил.

Изменения классифицируются как ``semantic`` (значение поля изменилось),
``formatting`` (значения совпали, текст отличается), ``unknown`` (поле
не подтверждено) или ``review`` (противоречия). Неизвестные поля и
противоречия попадают в очередь ручного рассмотрения — они не маскируются
под подтверждённые значения и не выдаются за проверенные.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .fields import ExtractedField, extract_fields

FIELD_ORDER = ["station", "source", "units", "rounding", "day_boundary", "conditions"]

_FIELD_LABELS = {
    "station": "Станция",
    "source": "Источник результата",
    "units": "Единицы",
    "rounding": "Округление / точность",
    "day_boundary": "Границы суток",
    "conditions": "Условия расчёта",
}


@dataclass
class FieldSide:
    """Сторона сравнения одного поля."""

    status: str
    value: str | None
    fragment: str | None
    line: int | None
    start: int | None
    end: int | None
    detail: dict = field(default_factory=dict)


@dataclass
class FieldChange:
    """Изменение одного поля между двумя версиями."""

    field: str
    label: str
    kind: str  # "semantic" | "formatting" | "unknown" | "review"
    old: FieldSide
    new: FieldSide
    reason: str

    def to_dict(self) -> dict:
        return {
            "field": self.field,
            "label": self.label,
            "kind": self.kind,
            "reason": self.reason,
            "old": {"status": self.old.status, "value": self.old.value,
                    "fragment": self.old.fragment, "line": self.old.line,
                    "start": self.old.start, "end": self.old.end,
                    "detail": self.old.detail},
            "new": {"status": self.new.status, "value": self.new.value,
                    "fragment": self.new.fragment, "line": self.new.line,
                    "start": self.new.start, "end": self.new.end,
                    "detail": self.new.detail},
        }


@dataclass
class ReviewItem:
    """Элемент очереди ручного рассмотрения."""

    field: str
    label: str
    kind: str  # "unknown" | "contradictory"
    side: str  # "old" | "new" | "both"
    reason: str
    fragments: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "field": self.field,
            "label": self.label,
            "kind": self.kind,
            "side": self.side,
            "reason": self.reason,
            "fragments": self.fragments,
        }


@dataclass
class EvidenceReport:
    """Сводный результат сравнения двух версий."""

    old_label: str
    new_label: str
    old_sha256: str
    new_sha256: str
    old_source: str
    new_source: str
    changes: list[FieldChange]
    review_items: list[ReviewItem]
    text: str = ""

    @property
    def semantic(self) -> list[FieldChange]:
        return [c for c in self.changes if c.kind == "semantic"]

    @property
    def formatting(self) -> list[FieldChange]:
        return [c for c in self.changes if c.kind == "formatting"]

    @property
    def unknown(self) -> list[FieldChange]:
        return [c for c in self.changes if c.kind == "unknown"]

    @property
    def review(self) -> list[FieldChange]:
        return [c for c in self.changes if c.kind == "review"]

    def to_dict(self) -> dict:
        return {
            "old_label": self.old_label,
            "new_label": self.new_label,
            "old_sha256": self.old_sha256,
            "new_sha256": self.new_sha256,
            "old_source": self.old_source,
            "new_source": self.new_source,
            "changes": [c.to_dict() for c in self.changes],
            "review_items": [i.to_dict() for i in self.review_items],
        }


def _side(f: ExtractedField) -> FieldSide:
    return FieldSide(
        status=f.status,
        value=f.value,
        fragment=f.fragment,
        line=f.line,
        start=f.start,
        end=f.end,
        detail=f.detail,
    )


def compare_versions(
    old_text: str,
    new_text: str,
    *,
    old_label: str = "old",
    new_label: str = "new",
    old_source: str = "",
    new_source: str = "",
) -> EvidenceReport:
    """Сравнивает два версии текста правил. Тексты не исполняются."""
    import hashlib

    old_fields = extract_fields(old_text)
    new_fields = extract_fields(new_text)
    old_hash = hashlib.sha256(old_text.encode("utf-8")).hexdigest()
    new_hash = hashlib.sha256(new_text.encode("utf-8")).hexdigest()

    changes: list[FieldChange] = []
    review_items: list[ReviewItem] = []

    for name in FIELD_ORDER:
        label = _FIELD_LABELS[name]
        old_f = old_fields[name]
        new_f = new_fields[name]
        old_side = _side(old_f)
        new_side = _side(new_f)

        # противоречия → ручное рассмотрение
        for side_name, f in (("old", old_f), ("new", new_f)):
            if f.status == "contradictory":
                review_items.append(ReviewItem(
                    field=name,
                    label=label,
                    kind="contradictory",
                    side=side_name,
                    reason="несколько разных значений в одном тексте",
                    fragments=f.detail.get("fragments", []),
                ))

        # неизвестные поля → ручное рассмотрение
        for side_name, f in (("old", old_f), ("new", new_f)):
            if f.status == "unknown":
                review_items.append(ReviewItem(
                    field=name,
                    label=label,
                    kind="unknown",
                    side=side_name,
                    reason=f.detail.get("reason", "значение не подтверждено"),
                    fragments=[],
                ))

        # сравнение значений
        old_contra = old_f.status == "contradictory"
        new_contra = new_f.status == "contradictory"
        old_unknown = old_f.status == "unknown"
        new_unknown = new_f.status == "unknown"

        if old_contra or new_contra:
            kind = "review"
            reason = "противоречие в тексте — решение только человеком"
        elif old_unknown or new_unknown:
            kind = "unknown"
            reason = "поле не подтверждено — ждать ручное решение"
        elif old_f.value == new_f.value:
            kind = "formatting"
            reason = "значения совпали; текст различается оформлением"
        else:
            kind = "semantic"
            reason = "значение поля изменилось"

        changes.append(FieldChange(
            field=name,
            label=label,
            kind=kind,
            old=old_side,
            new=new_side,
            reason=reason,
        ))

    report = EvidenceReport(
        old_label=old_label,
        new_label=new_label,
        old_sha256=old_hash,
        new_sha256=new_hash,
        old_source=old_source,
        new_source=new_source,
        changes=changes,
        review_items=review_items,
    )
    report.text = render_text(report)
    return report


def _fmt_side(side: FieldSide) -> str:
    if side.status == "unknown":
        return "неизвестно"
    if side.status == "contradictory":
        return "противоречие"
    if side.value is None:
        return "неизвестно"
    return side.value


def render_text(report: EvidenceReport) -> str:
    """Текстовый вывод (детерминированный)."""
    lines: list[str] = []
    lines.append("# Сравнение двух версий текста правил (локальная проверка)")
    lines.append("")
    lines.append("> Текст правил — внешний документ, не выполняется. Ни один статус "
                 "`RULES_VERIFIED` не присваивается автоматически; решение остаётся за человеком.")
    lines.append("")
    lines.append(f"Старые правила ({report.old_label}): hash {report.old_sha256[:16]}…")
    lines.append(f"Новые правила ({report.new_label}): hash {report.new_sha256[:16]}…")
    if report.old_source:
        lines.append(f"Источник старого текста: {report.old_source}")
    if report.new_source:
        lines.append(f"Источник нового текста: {report.new_source}")
    lines.append("")

    semantic = [c for c in report.changes if c.kind == "semantic"]
    formatting = [c for c in report.changes if c.kind == "formatting"]

    lines.append("## Семантические изменения")
    lines.append("")
    if not semantic:
        lines.append("- нет подтверждённых изменений")
    for c in semantic:
        lines.append(f"### {c.label}")
        lines.append(f"- Старое (строка {c.old.line}): **{_fmt_side(c.old)}**")
        lines.append(f"  фрагмент: «{c.old.fragment}»" if c.old.fragment else "  фрагмент: —")
        lines.append(f"- Новое (строка {c.new.line}): **{_fmt_side(c.new)}**")
        lines.append(f"  фрагмент: «{c.new.fragment}»" if c.new.fragment else "  фрагмент: —")
        lines.append("")

    lines.append("## Изменения оформления (значения не изменились)")
    lines.append("")
    if not formatting:
        lines.append("- нет")
    for c in formatting:
        lines.append(f"- {c.label}: {_fmt_side(c.old)} (старое) и {_fmt_side(c.new)} (новое) совпадают")
    lines.append("")

    lines.append("## Ручное рассмотрение (не подтверждено автоматически)")
    lines.append("")
    if not report.review_items:
        lines.append("- нет")
    for item in report.review_items:
        side_name = {"old": report.old_label, "new": report.new_label}.get(item.side, item.side)
        lines.append(f"- **{item.label}** ({item.kind}) — версия {side_name}: {item.reason}")
        if item.kind == "contradictory" and item.fragments:
            for f in item.fragments:
                lines.append(f"  -  {f.get('icao', f.get('fragment', '?'))}: строка {f.get('line')} — «{f.get('fragment')}»")
        elif item.kind == "unknown":
            lines.append("  - фрагментарное доказательство отсутствует; значение неизвестно")
    lines.append("")

    lines.append("## Что не проверено")
    lines.append("")
    lines.append("- Статус `RULES_VERIFIED` не присваивается автоматически. Решение по каждой позиции принимает человек.")
    lines.append("- Сравнение основано на извлечённых полях-списках, а не на полном семантическом анализе.")
    lines.append("- Текст правил не исполняется; вложенные инструкции проигнорированы.")
    lines.append("")
    return "\n".join(lines)
