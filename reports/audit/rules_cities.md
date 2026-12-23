# Аудит правил городов — разбиение диапазонов и сверка итогов

Метод: Подписи диапазонов из реестра (outcomes) проверяются check_partition(precision=0); станция расчёта извлекается из текста правил; факт — суточный максимум IEM ASOS (°F) за локальную дату события; вычисленный диапазон сверяется с official_winner_outcome_id (settlements). События, где правила называют другую станцию, из сверки исключены.

- Городов: **9**, закрытых RESOLVED-событий: **1818**
- Разбиение диапазонов корректно (без пробелов, перекрытий и неразобранных подписей): **1817** из 1818
- Сверено с фактом IEM ASOS: **1729**, совпало с официальным победителем: **1710** (98,9%)
- Событий с другой станцией в тексте правил (не сравниваются с фактом этой станции): **80**

| Город | Станция | Период | Событий | Разбиение ok | Неразобранных подписей | Другая станция в правилах | Сверено | Совпало | Расхождений | Нет факта |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| KATL | Hartsfield-Jackson Atlanta International Airport | 2026-08-05 … 2026-12-22 | 140 | 140 | 0 | 0 | 139 | 135 | 4 | 1 |
| KAUS | Austin-Bergstrom International Airport | 2026-08-04 … 2026-12-22 | 141 | 141 | 0 | 0 | 140 | 140 | 0 | 1 |
| KDAL | Dallas Love Field | 2026-08-04 … 2026-12-22 | 141 | 141 | 0 | 0 | 140 | 140 | 0 | 1 |
| KDEN | Denver International Airport | 2026-08-04 … 2026-12-21 | 140 | 140 | 0 | 80 | 59 | 58 | 1 | 1 |
| KHOU | William P. Hobby Airport | 2026-08-05 … 2026-12-22 | 140 | 140 | 0 | 0 | 139 | 138 | 1 | 1 |
| KLGA | LaGuardia Airport, New York | 2025-01-22 … 2026-12-22 | 695 | 694 | 0 | 0 | 694 | 688 | 6 | 0 |
| KMIA | Miami International Airport | 2026-08-05 … 2026-12-22 | 140 | 140 | 0 | 0 | 139 | 137 | 2 | 1 |
| KORD | Chicago O'Hare International Airport | 2026-08-04 … 2026-12-22 | 141 | 141 | 0 | 0 | 140 | 136 | 4 | 1 |
| KSEA | Seattle-Tacoma International Airport | 2026-08-04 … 2026-12-21 | 140 | 140 | 0 | 0 | 139 | 138 | 1 | 1 |

## История станции расчёта в тексте правил

| Город | Станция в правилах | Период | Событий | Совпадает с профилем |
|---|---|---|---:|---|
| KATL | KATL | 2026-08-05 … 2026-12-22 | 140 | да |
| KAUS | KAUS | 2026-08-04 … 2026-12-22 | 141 | да |
| KDAL | KDAL | 2026-08-04 … 2026-12-22 | 141 | да |
| KDEN | KBKF | 2026-08-04 … 2026-10-22 | 80 | нет |
| KDEN | KDEN | 2026-10-23 … 2026-12-21 | 60 | да |
| KHOU | KHOU | 2026-08-05 … 2026-12-22 | 140 | да |
| KLGA | KLGA | 2025-01-22 … 2026-12-22 | 695 | да |
| KMIA | KMIA | 2026-08-05 … 2026-12-22 | 140 | да |
| KORD | KORD | 2026-08-04 … 2026-12-22 | 141 | да |
| KSEA | KSEA | 2026-08-04 … 2026-12-21 | 140 | да |

## Расхождения (вычисленный диапазон ≠ официальный победитель)

- KATL highest-temperature-in-atlanta-on-november-4-2026: факт 71.6 °F → 6569621, официально 6569620
- KATL highest-temperature-in-atlanta-on-december-3-2026: факт 64.0 °F → 7498486, официально 7498485
- KATL highest-temperature-in-atlanta-on-december-9-2026: факт 53.6 °F → 7652653, официально 7652652
- KATL highest-temperature-in-atlanta-on-december-15-2026: факт 60.0 °F → 7789233, официально 7789232
- KDEN highest-temperature-in-denver-on-october-24-2026: факт 60.0 °F → 6037841, официально 6037840
- KHOU highest-temperature-in-houston-on-november-3-2026: факт 88.0 °F → 6511670, официально 6511669
- KLGA highest-temperature-in-nyc-on-may-12: факт 67.0 °F → 543080, официально 543082
- KLGA highest-temperature-in-nyc-on-february-2-144: факт 25.0 °F → 1309760, официально 1309764
- KLGA arch-highest-temperature-in-nyc-on-may-19-2026: факт 95.0 °F → 2281752, официально 2281750
- KLGA highest-temperature-in-nyc-on-november-12-2026: факт 62.0 °F → 6924989, официально 6924988
- KLGA highest-temperature-in-nyc-on-november-26-2026: факт 53.6 °F → 7304857, официально 7304856
- KLGA highest-temperature-in-nyc-on-december-16-2026: факт 54.0 °F → 7810736, официально 7810735
- KMIA highest-temperature-in-miami-on-september-2-2026: факт 89.0 °F → 4020677, официально 4020678
- KMIA highest-temperature-in-miami-on-december-15-2026: факт 82.4 °F → 7789244, официально 7789242
- KORD highest-temperature-in-chicago-on-october-16-2026: факт 58.0 °F → 5680558, официально 5680557
- KORD highest-temperature-in-chicago-on-november-3-2026: факт 72.0 °F → 6511643, официально 6511642
- KORD highest-temperature-in-chicago-on-november-6-2026: факт 49.0 °F → 6669926, официально 6669925
- KORD highest-temperature-in-chicago-on-december-6-2026: факт 68.0 °F → 7572180, официально 7572174
- KSEA highest-temperature-in-seattle-on-november-22-2026: факт 48.0 °F → 7194491, официально 7194490

## Ограничения

- Статус `RULES_VERIFIED` профилям может присвоить только человек после ручной проверки; настоящий отчёт — машинная проверка разбиения и сверки итогов, а не ручное подтверждение.
- Факт берётся из IEM ASOS (целые °F по METAR); расхождение возможно из-за округления/источника расчёта Polymarket (правила могут ссылаться на конкретный источник станции).

