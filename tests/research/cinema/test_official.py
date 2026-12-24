"""Воспроизведение официального итога за уикенд по опубликованным дневным цифрам."""
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from predix.research.cinema.official import (
    DailyGross,
    OfficialLoadError,
    first_weekend_window,
    load_daily_gross,
    load_weekends,
    reproduce_weekends,
    reproduce_window_gross,
    weekend_window,
)

PKG_DIR = Path(__file__).resolve().parents[3] / "src" / "predix" / "research" / "cinema"

WIDE = date(2024, 6, 14)  # пятница, широкий выход Inside Out 2
DPW_WIDE = date(2024, 7, 26)  # пятница, широкий выход Deadpool & Wolverine
DUNE_WIDE = date(2024, 3, 1)  # пятница, широкий выход Dune: Part Two


def test_first_weekend_window_is_three_inclusive_days():
    start, end = first_weekend_window(WIDE)
    assert (start, end) == (date(2024, 6, 14), date(2024, 6, 16))


def test_opening_weekend_reproduced_exactly_from_daily_figures():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    start, end = first_weekend_window(WIDE)
    result = reproduce_window_gross(rows, start, end, Decimal("154,201,673".replace(",", "")))
    assert result.total == Decimal("154,201,673".replace(",", ""))
    assert result.matches is True
    assert result.variance == 0
    assert result.days_covered == 3
    assert result.days_missing == ()


def test_second_weekend_reproduced_exactly_from_daily_figures():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    start, end = date(2024, 6, 21), date(2024, 6, 23)
    result = reproduce_window_gross(rows, start, end, Decimal("101,210,550".replace(",", "")))
    assert result.total == Decimal("101,210,550".replace(",", ""))
    assert result.matches is True
    assert result.days_covered == 3


def test_window_endpoints_inclusive():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    borders = reproduce_window_gross(rows, date(2024, 6, 14), date(2024, 6, 14), None)
    assert borders.total == Decimal("63,558,115".replace(",", ""))
    assert borders.days_covered == 1
    assert borders.days_missing == ()


def test_window_missing_day_is_reported_not_filled_silently():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    # окно 21–23 июня, но 23-го в CSV нет
    reduced = [r for r in rows if r.date != date(2024, 6, 23)]
    result = reproduce_window_gross(reduced, date(2024, 6, 21), date(2024, 6, 23), None)
    assert result.days_missing == (date(2024, 6, 23),)
    assert result.days_covered == 2
    assert result.total == Decimal("30,593,873".replace(",", "")) + Decimal("38,819,111".replace(",", ""))


def test_window_variance_is_exact_by_default():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    result = reproduce_window_gross(rows, date(2024, 6, 14), date(2024, 6, 16), Decimal("200,000,000".replace(",", "")))
    assert result.matches is False
    assert result.variance == Decimal("154,201,673".replace(",", "")) - Decimal("200,000,000".replace(",", ""))


def test_no_expected_means_no_match_claim():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    result = reproduce_window_gross(rows, date(2024, 6, 14), date(2024, 6, 16), None)
    assert result.expected is None
    assert result.matches is None
    assert result.variance is None


def test_loader_reports_line_number_for_bad_date(tmp_path):
    csv_path = tmp_path / "daily.csv"
    csv_path.write_text(
        "date,gross_usd,theaters,source\n"
        "not-a-date,100,100,the-numbers\n",
        encoding="utf-8",
    )
    with pytest.raises(OfficialLoadError) as exc:
        load_daily_gross(csv_path)
    assert "line 2" in str(exc.value)


def test_loader_rejects_duplicate_dates(tmp_path):
    csv_path = tmp_path / "daily.csv"
    csv_path.write_text(
        "date,gross_usd,theaters,source\n"
        "2024-06-14,1000,4440,the-numbers\n"
        "2024-06-14,1200,4440,the-numbers\n",
        encoding="utf-8",
    )
    with pytest.raises(OfficialLoadError) as exc:
        load_daily_gross(csv_path)
    assert "duplicate date" in str(exc.value)


def test_loader_reports_wrong_columns(tmp_path):
    csv_path = tmp_path / "daily.csv"
    csv_path.write_text("date,gross_usd\n2024-06-14,1000\n", encoding="utf-8")
    with pytest.raises(OfficialLoadError) as exc:
        load_daily_gross(csv_path)
    assert "missing required columns" in str(exc.value)


def test_loaded_rows_are_sorted():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    assert [r.date for r in rows] == sorted(r.date for r in rows)
    assert rows[0].date == date(2024, 6, 14)
    assert rows[-1].date == date(2024, 10, 10)
    assert len(rows) == 119
    assert all(r.source == "the-numbers" for r in rows)


def test_weekend_window_shifts_by_seven_days():
    assert weekend_window(WIDE, 1) == (date(2024, 6, 14), date(2024, 6, 16))
    assert weekend_window(WIDE, 2) == (date(2024, 6, 21), date(2024, 6, 23))
    assert weekend_window(WIDE, 17) == (date(2024, 10, 4), date(2024, 10, 6))


def test_weekend_window_rejects_non_positive_week():
    with pytest.raises(ValueError):
        weekend_window(WIDE, 0)
    with pytest.raises(ValueError):
        weekend_window(WIDE, -1)


def test_all_seventeen_weekends_reproduced_exactly():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    weekends = load_weekends(PKG_DIR / "examples" / "official_weekends.csv")
    assert len(weekends) == 17
    results = reproduce_weekends(rows, weekends)
    assert len(results) == 17
    for weekend, result in results:
        assert result.days_missing == ()
        assert result.days_covered == 3
        assert result.matches is True, f"week {weekend.week}: {result.total} != {weekend.gross}"
        assert result.variance == 0
        assert result.total == weekend.gross
        # окно уикенда совпадает с формулой от даты широкого выхода
        assert (result.start, result.end) == weekend_window(WIDE, weekend.week)


def test_whole_run_sum_matches_official_domestic_total():
    rows = load_daily_gross(PKG_DIR / "examples" / "official_daily.csv")
    result = reproduce_window_gross(rows, rows[0].date, rows[-1].date, Decimal("652980194"))
    assert result.total == Decimal("652980194")
    assert result.matches is True
    assert result.days_covered == 119
    assert result.days_missing == ()


def test_weekends_loader_reports_bad_rows(tmp_path):
    csv_path = tmp_path / "weekends.csv"
    csv_path.write_text(
        "week,start_date,end_date,gross_usd,theaters,source\n"
        "0,2024-06-14,2024-06-16,100,4440,the-numbers\n"
        "x,2024-06-21,2024-06-23,100,4440,the-numbers\n"
        "2,2024-06-23,2024-06-21,100,4440,the-numbers\n"
        "3,2024-06-28,2024-06-30,abc,4440,the-numbers\n",
        encoding="utf-8",
    )
    with pytest.raises(OfficialLoadError) as exc:
        load_weekends(csv_path)
    msg = str(exc.value)
    assert "line 2: week" in msg
    assert "line 3: week" in msg
    assert "line 4: end_date" in msg
    assert "line 5: gross_usd" in msg


def test_weekends_loader_rejects_duplicate_week(tmp_path):
    csv_path = tmp_path / "weekends.csv"
    csv_path.write_text(
        "week,start_date,end_date,gross_usd,theaters,source\n"
        "1,2024-06-14,2024-06-16,100,4440,the-numbers\n"
        "1,2024-06-21,2024-06-23,200,4440,the-numbers\n",
        encoding="utf-8",
    )
    with pytest.raises(OfficialLoadError) as exc:
        load_weekends(csv_path)
    assert "duplicate week" in str(exc.value)


def test_weekends_loader_reports_wrong_columns(tmp_path):
    csv_path = tmp_path / "weekends.csv"
    csv_path.write_text("week,start_date\n1,2024-06-14\n", encoding="utf-8")
    with pytest.raises(OfficialLoadError) as exc:
        load_weekends(csv_path)
    assert "missing required columns" in str(exc.value)


def test_deadpool_wolverine_all_fifteen_weekends_reproduced_exactly():
    rows = load_daily_gross(PKG_DIR / "examples" / "deadpool_wolverine_daily.csv")
    weekends = load_weekends(PKG_DIR / "examples" / "deadpool_wolverine_weekends.csv")
    assert len(rows) == 105
    assert rows[0].date == date(2024, 7, 26)
    assert rows[-1].date == date(2024, 11, 7)
    assert len(weekends) == 15
    results = reproduce_weekends(rows, weekends)
    assert len(results) == 15
    assert results[0][1].total == Decimal("211435291")
    for weekend, result in results:
        assert result.days_missing == ()
        assert result.days_covered == 3
        assert result.matches is True, f"week {weekend.week}: {result.total} != {weekend.gross}"
        assert result.variance == 0
        assert result.total == weekend.gross
        assert (result.start, result.end) == weekend_window(DPW_WIDE, weekend.week)


def test_deadpool_wolverine_whole_run_sum_matches_official_domestic_total():
    rows = load_daily_gross(PKG_DIR / "examples" / "deadpool_wolverine_daily.csv")
    result = reproduce_window_gross(rows, rows[0].date, rows[-1].date, Decimal("636745858"))
    assert result.total == Decimal("636745858")
    assert result.matches is True
    assert result.days_covered == 105
    assert result.days_missing == ()


def test_dune_part_two_all_eleven_weekends_reproduced_exactly():
    rows = load_daily_gross(PKG_DIR / "examples" / "dune_part_two_daily.csv")
    weekends = load_weekends(PKG_DIR / "examples" / "dune_part_two_weekends.csv")
    assert len(rows) == 77
    assert rows[0].date == date(2024, 3, 1)
    assert rows[-1].date == date(2024, 5, 16)
    assert len(weekends) == 11
    results = reproduce_weekends(rows, weekends)
    assert len(results) == 11
    assert results[0][1].total == Decimal("82505391")
    for weekend, result in results:
        assert result.days_missing == ()
        assert result.days_covered == 3
        assert result.matches is True, f"week {weekend.week}: {result.total} != {weekend.gross}"
        assert result.variance == 0
        assert result.total == weekend.gross
        assert (result.start, result.end) == weekend_window(DUNE_WIDE, weekend.week)


def test_dune_part_two_daily_table_ends_below_header_domestic_total():
    """Дневная таблица Dune: Part Two заканчивается 2024-05-16 на $282 144 358,
    а заголовочный domestic на странице — $282 709 065; разница $564 707 не
    расшифрована на странице (вероятно, спецпоказ 2024-02-25 и/или превью вне
    дневной таблицы). Фиксируем это как факт, а не подгоняем."""
    rows = load_daily_gross(PKG_DIR / "examples" / "dune_part_two_daily.csv")
    result = reproduce_window_gross(rows, rows[0].date, rows[-1].date, Decimal("282144358"))
    assert result.total == Decimal("282144358")
    assert result.matches is True
    assert result.days_covered == 77
    assert result.days_missing == ()
    header_domestic = Decimal("282709065")
    assert header_domestic - result.total == Decimal("564707")
