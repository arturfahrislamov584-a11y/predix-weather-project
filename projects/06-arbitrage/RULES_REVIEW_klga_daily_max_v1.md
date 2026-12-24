# Лист ручной проверки правил — профиль `klga_daily_max v1`

**Дата подготовки:** 2026-12-24 · **Статус профиля в БД:** `RULES_PARSED`
(`label_validation=UNVALIDATED`)

> **Важно:** этот лист — материал для проверки человеком. Статус `RULES_VERIFIED`
> **не выставлен** и не может быть выставлен скриптом/агентом: решение принимает
> человек, подтверждая источник и формулировки. База `data/predix.db` только
> читалась (`mode=ro`), ничего не записано.

## 1. Профиль из `resolution_profiles` (как записано в БД)

| Поле | Значение |
|---|---|
| `profile_id` / `version` | `klga_daily_max` / `1` |
| `station_id` | `KLGA` (LaGuardia Airport) |
| `product` | «суточный максимум температуры по данным станции KLGA (уточнить продукт и источник при аудите)» — **текст-заглушка** |
| `unit` | `F` |
| `precision` | `0` |
| `rounding` | `None` (**не задано**; правило округления есть только в тексте правил события) |
| `aggregation` | `max` |
| `day_boundary` | `local_midnight` |
| `status` | `RULES_PARSED` |
| `label_validation` | `UNVALIDATED` |
| `rules_url` | `https://polymarket.com/event/highest-temperature-in-nyc-on-february-19-2026` (ссылка на февральское событие, не на проверяемый шаблон) |
| `rules_text` / `rules_text_sha256` | `None` / `None` (**текст правил не сохранён**) |
| `verified_by` | `None` |
| `effective_from` / `effective_to` | `None` / `None` |
| `created_at` / `updated_at` | `2026-12-23T06:24:05Z` / `2026-12-23T06:24:05Z` |

### Исходы в `profile_json` (3 диапазона)

| `outcome_id` | `label` | `lower` | `upper` | Нижняя включительно | Верхняя включительно |
|---|---|---|---|---|---|
| `le_57` | ≤57°F | — | 57 | нет | да |
| `58_59` | 58–59°F | 58 | 59 | да | да |
| `ge_60` | ≥60°F | 60 | — | да | нет |

**Расхождение:** в событиях профиля фактически по **11** диапазонов с другой
сеткой (см. раздел 2). Профиль с 3 исходами не совпадает с событием; сканер
отмечает это предупреждением `(stale profile)` и проверяет матрицу по исходам
самого события.

## 2. События профиля и фактические сетки диапазонов

| Event id | Дата | `end_at` | Закрыто | `rules_hash` | Диапазоны (крайние) | Кол-во |
|---|---|---|---|---|---|---|
| `polymarket:1595649` | 23.12.2026 | `2026-12-23T12:00:00Z` | да | `3c3e4376d6763e06` | ≤51°F … ≥70°F | 11 |
| `polymarket:1600771` | 24.12.2026 | `2026-12-24T12:00:00Z` | нет | `5011dff9527202e3` | ≤55°F … ≥74°F | 11 |
| `polymarket:1606113` | 25.12.2026 | `2026-12-25T12:00:00Z` | нет | `924485dfda1b207d` | ≤45°F … ≥64°F | 11 |
| `polymarket:1610910` | 26.12.2026 | `2026-12-26T12:00:00Z` | нет | `19c48147cfd8c680` | ≤37°F … ≥56°F | 11 |

Наблюдения:

- Сетка всегда 11 диапазонов вида `≤L`, затем пары `(L+1…L+2)`, …, `(L+17…L+18)`,
  затем `≥L+19` (для 23.12: L=51; 24.12: L=55; 25.12: L=45; 26.12: L=37).
  Нужно подтвердить, что это правило построения сетки, а не совпадение.
- После замены даты (`NN Mon 'YY`) и даты в METAR-URL на плейсхолдеры тексты
  правил четырёх событий совпадают полностью
  (`sha256=31d8a9019d1c3dc8…`, длина 4370). `rules_hash` в событии различается,
  потому что включает дату и URL.
- В старых событиях (например, 15–18.12.2026) подписи имеют другой формат
  (`38-39°F` вместо `38°F to 39°F`); числовые границы при этом те же.
- Ни один профиль в БД сейчас не имеет статуса `RULES_VERIFIED`
  (`verified_by=None` у всех 11 профилей).

## 3. Фрагменты правил Polymarket (дословно из события `polymarket:1595649`)

Источник: поле `description` события `polymarket:1595649` в `data/predix.db`
(чтение `mode=ro`). Шаблон совпадает с событиями 22–26.12 после замены дат/URL.

**Предмет рынка:**

> This market will resolve to the temperature range that contains the highest
> temperature reported at LaGuardia Airport (KLGA) on 23 Dec '26.

**Наблюдение и источник (METAR, SPECI исключён):**

> The qualifying value is the highest temperature reported in the hourly
> temperature remark of any routine (METAR) observation for LaGuardia Airport
> (KLGA) on that date, in tenths of a degree Celsius as reported. A report whose
> line begins with SPECI is a special observation and does not count. Every
> other report is routine, including one issued off the nominal hour and one
> that carries no METAR or SPECI label.

**Разбор T-группы:**

> The hourly temperature remark is the group beginning with the letter T
> followed by exactly eight digits. After the T, one digit for sign (0 positive,
> 1 negative) and three for tenths of a degree Celsius give the temperature;
> the following four are the dew point and are not used. T01390133 is 13.9°C;
> T10171022 is −1.7°C.

**Запасной вариант (температура в теле сводки, целые °C):**

> If a routine observation does not carry the hourly temperature remark, the
> temperature group in the body of that observation governs for that
> observation, in whole degrees Celsius as reported. It appears as temperature
> and dew point separated by a slash, with M marking a negative value: 18/12 is
> 18°C; M11/M17 is −11°C. An observation that reports no temperature in either
> place is disregarded.

**Перевод в °F и округление (half-up):**

> Each market in this event states its range in whole degrees Fahrenheit. The
> qualifying value is converted using °F = °C × 9/5 + 32 and rounded to the
> nearest whole degree, with a value ending in exactly half rounded up to the
> next higher whole degree, and that whole Fahrenheit value determines which
> range contains it. For example, 18.3°C is 64.94°F and counts as 65°F; 17.8°C
> is 64.04°F and counts as 64°F; 19°C is 66.2°F and counts as 66°F; −22.5°C is
> exactly −8.5°F and counts as −8°F.

**Дата наблюдения — локальное время станции (с DST):**

> An observation counts if its time stamp, converted to the station's local time
> (including any daylight-saving shift in effect), falls on the observation
> date.

**Срок расчёта:**

> This market will resolve at the issuance of the first METAR observation for
> the station on the day following the observation date or by 11:59 PM ET on
> the day following the observation date, whichever comes first. Resolution is
> determined from the observations the resolution source shows for the
> observation date.

**Запасной источник и крайний нижний диапазон:**

> In the event that the Aviation Weather Center has published no routine
> observation reporting a temperature for the observation date by 11:59 PM ET
> on the day following the observation date, the Weather Underground Daily
> Observations table will be used as the resolution source. In the event that
> neither source has published data sufficient to determine a temperature for
> the observation date by 11:59 PM ET on the day following the observation
> date, this market will resolve to the lowest bracket.

**Исправления (COR) и окно изменений:**

> The report the resolution source shows for a given observation time is the
> one that counts, whether or not it is marked as a correction (COR). Changes
> to observations within this market's timeframe will be considered until the
> first datapoint for the following date has been published, after which any
> alterations will not be considered. Where the first routine observation for
> the following date is published before that deadline, resolution is
> determined from a read taken after it. Where it is not, resolution is
> determined from a read taken at that deadline.

**Техническая/операционная ошибка источника:**

> In the case that the Resolution Source publishes data, sufficient to settle a
> Market, that is clearly erroneous and the result of technical or operational
> error, or of unauthorized interference with the Resolution Source or its
> data, the Market may remain open for a period of up to seven (7) calendar
> days (ET) from the time of the original release, in anticipation of a
> correction by the Resolution Source. If the Resolution Source publishes a
> corrected value within that period, that value will be eligible for
> resolution. If no corrected value is published within that period, Polymarket
> will issue a Clarification to determine whether the originally published
> value may be eligible for resolution, or whether other action is required to
> preserve the orderly functioning of the Market.

**Ссылка на источник (для 23.12.2026):**

> The resolution source for this market will be the routine observations for
> LaGuardia Airport (KLGA) published here:
> https://aviationweather.gov/api/data/metar?ids=KLGA&format=raw&date=2026-12-24T08:00:00Z&hours=30

Дополнительно в тексте есть ссылка на инструкцию:
`https://polymarket-upload.s3.us-east-2.amazonaws.com/market_products/Weather/How+to+Read+the+METAR+Report.pdf`.

## 4. Чек-лист ручной проверки (заполняет человек)

### A. Источник и измерения

- [ ] Станция — именно **KLGA (LaGuardia)**, не другой аэропорт NYC.
- [ ] Учитываются только **routine METAR**; `SPECI` исключён; внеурочные и без
      метки METAR/SPECI считаются routine — подтверждено по первоисточнику.
- [ ] Основное значение — **hourly temperature remark** (T-группа, 8 цифр:
      знак + десятые °C), хвост — точка росы (не используется).
- [ ] Запасное значение — температура в теле сводки (целые °C, `M` = минус);
      сводка без температуры игнорируется.
- [ ] Проверено на 2–3 фактических METAR KLGA (например, за 23.12.2026):
      разбор T-группы и запасного варианта совпадает с правилами.
- [ ] Время наблюдения переводится в **локальное время станции с учётом DST**
      и относится к дате наблюдения.

### B. Перевод единиц и округление

- [ ] Формула `°F = °C × 9/5 + 32` подтверждена.
- [ ] Округление до целого °F: ровно половина — **вверх**; проверены примеры
      из правил: 18.3°C→65°F, 17.8°C→64°F, 19°C→66°F, −22.5°C→−8°F.
- [ ] В профиле `rounding=None` — нужно явно зафиксировать правило half-up
      (или подтвердить, что оно берётся только из текста правил).
- [ ] Границы диапазонов включительные/исключительные соответствуют подписям:
      нижний край `≤L` (верх включительно), пары `L+1…L+2` (обе включительно),
      верхний край `≥L+19` (низ включительно).
- [ ] Сетка из 11 диапазонов для даты подтверждена; зафиксировано правило
      построения сетки (сдвиг нижней границы L по дате/прогнозу).

### C. Срок расчёта, исправления и запасные варианты

- [ ] Расчёт: первое METAR-наблюдение следующего дня **или** 23:59 ET
      следующего дня — что раньше; проверено на дате события.
- [ ] Исправления/COR: учитывается отчёт, показанный источником на момент
      чтения; изменения принимаются до первой точки следующего дня.
- [ ] Запасной источник — **Weather Underground Daily Observations**, если AWC
      не дал routine-наблюдений с температурой к сроку.
- [ ] Если данных нет ни у одного источника — расчёт по **самому нижнему
      диапазону** (нижний край сетки).
- [ ] Техническая/операционная ошибка источника: рынок может оставаться
      открытым до 7 календарных дней (ET) до исправления/Clarification;
      зафиксировано, как это влияет на сценарий «спор/неопределённость».
- [ ] Отдельно проверено, есть ли в правилах явная формулировка об отмене
      (void)/аннулировании события: в тексте есть только запасной расчёт по
      нижнему диапазону и Clarification — решение по трактовке отмены записать.

### D. Соответствие профиля и событий

- [ ] `aggregation=max`, `day_boundary=local_midnight`, `unit=F`, `precision=0`
      подтверждены текстом правил.
- [ ] Поле `product` (заглушка «уточнить продукт и источник при аудите»)
      заменено подтверждённым описанием продукта и источника.
- [ ] Профиль с 3 исходами (`le_57`, `58_59`, `ge_60`) **не совпадает** с
      событиями (11 диапазонов, сетка зависит от даты) — решено, как исправлять:
      новая версия профиля / шаблон сетки / только по событиям.
- [ ] `rules_url` указывает на февральское событие; `rules_text` и
      `rules_text_sha256` пусты — решено, откуда сохранять эталонный текст
      правил и его хеш (с учётом дат/URL в тексте).
- [ ] Различия подписей (`38-39°F` в старых vs `38°F to 39°F` в новых)
      не влияют на разбор: используются числовые границы, не строки.
- [ ] Нет ли в текстах других дат содержательных отличий от проверенного
      шаблона (выборочно сравнить нормализованные тексты).

### E. Решение человека (заполняется только вручную)

| Поле | Значение (заполняет человек) |
|---|---|
| Проверил (ФИО) | ____________________ |
| Дата проверки | ____________________ |
| Подтверждающие источники/выписки | ____________________ |
| Версия профиля после правок | ____________________ |
| Итоговый статус | `RULES_VERIFIED` / оставить `RULES_PARSED` / `DISCOVERED` (нужное выбрать) |
| `label_validation` после проверки | `VALIDATED` / оставить `UNVALIDATED` |
| Комментарий/оговорки | ____________________ |

**Недопустимо:** выставлять `RULES_VERIFIED` по результату автоматического
прогона без ручной подписи проверяющего. До решения статус остаётся
`RULES_PARSED`, а сканер не сравнивает стоимость с выплатой.

## 5. Как воспроизвести факты из листа (только чтение)

```powershell
# сканер покажет блокировку по правилам RULES_PARSED и закрытым исходам
.\.venv\Scripts\python.exe -m predix.research.arbitrage --db data/predix.db --event polymarket:1595649

# тесты направления
.\.venv\Scripts\python.exe -m pytest tests/research/arbitrage -q
```

Отчёт исследования: `reports/research/arbitrage/README.md`.
