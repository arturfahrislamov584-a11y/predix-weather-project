"""Измерение качества сравнения правил: пропущенные изменения и ложные тревоги.

Контролируемые кейсы (синтетические) с известной семантикой: движок должен
заметить каждое реальное изменение поля и не показать тревог там, где
ничего семантически не менялось. Отчёт показывает, сколько изменений пропустил
движок (false negatives) и сколько ложных тревог выдал (false positives),
отдельно для каждого кейса.

Кейсы — конструктивные, реальных данных не запрашивают. На реальных парах
(смена KBKF→KDEN) отчёт показывает только то, что нашлось, — метка «прошёл/не
прошёл» вычисляется только для кейсов с известной семантикой.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .compare import compare_versions

FIELD_NAMES = ["station", "source", "units", "rounding", "day_boundary", "conditions"]


@dataclass(frozen=True)
class BenchmarkCase:
    name: str
    description: str
    old_text: str
    new_text: str
    expected_semantic: set[str]
    expected_review: bool
    expected_review_kind: str | None = None  # "contradictory" | "unknown" | None (любое)

    def __post_init__(self):
        unknown = self.expected_semantic - set(FIELD_NAMES)
        if unknown:
            raise ValueError(f"неизвестные поля в expected_semantic: {sorted(unknown)}")


@dataclass
class BenchmarkCaseResult:
    case: BenchmarkCase
    detected_semantic: list[str]
    missed: list[str]
    false_alarms: list[str]
    review_items_count: int
    review_ok: bool
    passed: bool
    notes: list[str] = field(default_factory=list)


@dataclass
class BenchmarkReport:
    cases: list[BenchmarkCaseResult] = field(default_factory=list)

    @property
    def total_missed(self) -> int:
        return sum(len(c.missed) for c in self.cases)

    @property
    def total_false_alarms(self) -> int:
        return sum(len(c.false_alarms) for c in self.cases)

    @property
    def total_review_misses(self) -> int:
        return sum(1 for c in self.cases if not c.review_ok)

    @property
    def passed_cases(self) -> int:
        return sum(1 for c in self.cases if c.passed)

    @property
    def total_cases(self) -> int:
        return len(self.cases)

    @property
    def accuracy(self) -> float | None:
        """Доля точных кейсов (0.0 — 1.0)."""
        if not self.cases:
            return None
        return self.passed_cases / len(self.cases)

    def to_dict(self) -> dict:
        return {
            "total_cases": self.total_cases,
            "passed_cases": self.passed_cases,
            "accuracy": self.accuracy,
            "total_missed": self.total_missed,
            "total_false_alarms": self.total_false_alarms,
            "total_review_misses": self.total_review_misses,
            "cases": [
                {
                    "name": c.case.name,
                    "description": c.case.description,
                    "detected_semantic": c.detected_semantic,
                    "missed": c.missed,
                    "false_alarms": c.false_alarms,
                    "review_items_count": c.review_items_count,
                    "review_ok": c.review_ok,
                    "passed": c.passed,
                    "notes": c.notes,
                }
                for c in self.cases
            ],
        }


def _old_synthetic() -> str:
    return (
        "This market will resolve to the temperature range that contains the highest temperature recorded "
        "by NOAA at the Buckley Space Force Base Station in degrees Fahrenheit on 22 Oct '26.\n\n"
        "The resolution source for this market will be information from NOAA, specifically the highest reading "
        "under the \"Temp\" column for all times on this day, available here: "
        "https://www.weather.gov/wrh/timeseries?site=kbkf\n\n"
        "This market will resolve once the first data point for the following date has been published "
        "on the resolution source, or by 11:59 PM ET on the day following the observation date.\n\n"
        "The resolution source for this market measures temperatures to whole degrees Fahrenheit (eg, 21°F)."
    )


def _new_synthetic() -> str:
    return (
        "This market will resolve to the temperature range that contains the highest temperature reported at "
        "Denver International Airport (KDEN) on 23 Oct '26.\n\n"
        "The qualifying value is the highest temperature reported in the hourly temperature remark of any "
        "routine (METAR) observation for Denver International Airport (KDEN) on that date, in tenths of a degree "
        "Celsius as reported.\n\n"
        "Each market in this event states its range in whole degrees Fahrenheit. The qualifying value is converted "
        "using °F = °C × 9/5 + 32 and rounded to the nearest whole degree, with a value ending in exactly half "
        "rounded up to the next higher whole degree.\n\n"
        "An observation counts if its time stamp, converted to the station's local time (including any daylight-saving "
        "shift in effect), falls on the observation date.\n\n"
        "The resolution source for this market will be the routine observations for Denver International Airport "
        "(KDEN) published here:\n"
        "https://aviationweather.gov/api/data/metar?ids=KDEN&format=raw&date=2026-10-24T06:00:00Z&hours=27"
    )


def default_cases() -> list[BenchmarkCase]:
    old = _old_synthetic()
    new = _new_synthetic()
    return [
        BenchmarkCase(
            name="switch-denver-synthetic",
            description="Смена станции KBKF→KDEN: станция, источник, единицы, округление, границы суток и условия меняются",
            old_text=old,
            new_text=new,
            expected_semantic={"station", "source", "units", "rounding", "day_boundary", "conditions"},
            expected_review=False,
        ),
        BenchmarkCase(
            name="whitespace-only",
            description="Тот же текст с другими пробелами и переносами: семантических изменений не должно быть",
            old_text=old,
            new_text=" ".join(old.split()),
            expected_semantic=set(),
            expected_review=False,
        ),
        BenchmarkCase(
            name="contradiction-station",
            description="Текст с двумя кодами станции: смена станции не должна быть зафиксирована как семантическая",
            old_text=old,
            new_text=old + "\n\nThe market also references (KJFK) for correction purposes.\n",
            expected_semantic=set(),
            expected_review=True,
            expected_review_kind="contradictory",
        ),
        BenchmarkCase(
            name="missing-values",
            description="Текст без станции и источника: все поля неизвестны, изменений не должно быть",
            old_text=old,
            new_text="No station mentioned here. No resolution source either.",
            expected_semantic=set(),
            expected_review=True,
            expected_review_kind="unknown",
        ),
        BenchmarkCase(
            name="same-text",
            description="Один и тот же текст: изменений нет, замечаний нет",
            old_text=old,
            new_text=old,
            expected_semantic=set(),
            expected_review=False,
        ),
    ]


def run_benchmark(cases: list[BenchmarkCase] | None = None) -> BenchmarkReport:
    cases = cases or default_cases()
    report = BenchmarkReport()
    for case in cases:
        result = compare_versions(case.old_text, case.new_text,
                                  old_label="old", new_label="new")
        detected = sorted(c.field for c in result.semantic)
        expected = sorted(case.expected_semantic)
        missed = sorted(case.expected_semantic - set(detected))
        false_alarms = sorted(set(detected) - case.expected_semantic)

        review_items = result.review_items
        expected_review = case.expected_review
        has_review = bool(review_items)
        if expected_review:
            review_ok = has_review
            if case.expected_review_kind and has_review:
                kinds = {i.kind for i in review_items}
                if case.expected_review_kind == "contradictory":
                    review_ok = "contradictory" in kinds
                elif case.expected_review_kind == "unknown":
                    review_ok = "unknown" in kinds
        else:
            review_ok = not has_review

        passed = not missed and not false_alarms and review_ok
        notes = []
        if missed:
            notes.append(f"пропущены реальные изменения: {', '.join(missed)}")
        if false_alarms:
            notes.append(f"ложные тревоги: {', '.join(false_alarms)}")
        if not review_ok:
            notes.append("ожидалась очередь ручного рассмотрения, а её нет"
                         if expected_review else "очередь ручного рассмотрения не должна существовать")

        report.cases.append(BenchmarkCaseResult(
            case=case,
            detected_semantic=detected,
            missed=missed,
            false_alarms=false_alarms,
            review_items_count=len(review_items),
            review_ok=review_ok,
            passed=passed,
            notes=notes,
        ))
    return report


def render_benchmark(report: BenchmarkReport) -> str:
    lines: list[str] = []
    lines.append("# Измерение качества сравнения — пропущенные изменения и ложные тревоги")
    lines.append("")
    lines.append("Контролируемые синтетические кейсы (не данные): движок должен заметить каждый")
    lines.append("реальное изменение поля и не выдать тревог там, где ничего не изменилось.")
    lines.append("")
    lines.append("| Кейс | Пропущено | Ложные тревоги | На рассмотрение | Итог |")
    lines.append("|---|---:|---:|---:|---|")
    for c in report.cases:
        status = "✓" if c.passed else "✗"
        lines.append(f"| {c.case.name} | {len(c.missed)} | {len(c.false_alarms)} | "
                     f"{c.review_items_count} | {status} |")
    lines.append("")
    lines.append("## Итоги")
    lines.append("")
    lines.append(f"- Кейсов: **{report.total_cases}**, пройдено: **{report.passed_cases}**")
    lines.append(f"- Пропущенные изменения: **{report.total_missed}**")
    lines.append(f"- Ложные тревоги: **{report.total_false_alarms}**")
    lines.append(f"- Кейсы с ошибкой очереди ручного рассмотрения: **{report.total_review_misses}**")
    if report.accuracy is not None:
        lines.append(f"- Точность кейсов: **{report.accuracy * 100:.1f}%**")
    lines.append("")
    lines.append("## Детали пропущенных изменений и ложных тревог")
    lines.append("")
    any_detail = False
    for c in report.cases:
        if not c.missed and not c.false_alarms:
            continue
        any_detail = True
        lines.append(f"### {c.case.name}")
        for n in c.notes:
            lines.append(f"- {n}")
        lines.append("")
    if not any_detail:
        lines.append("- нет — ни одного пропуска и ни одной ложной тревоги")
    lines.append("")
    lines.append("Ограничение: кейсы синтетические. На реальных парах (напр. Denver KBKF→KDEN) движок")
    lines.append("показывает результат сравнения, но метка качества измеряется только на контрольных кейсах.")
    lines.append("")
    return "\n".join(lines)
