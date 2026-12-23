# Архитектура v2 — мультигородской погодный конвейер

- Дата: 2026-12-23. Заменяет/дополняет архитектуру v1 (монолит этапов 0–3, один город KLGA).
- Связанные документы: `docs/work-plan-v2.md`, `reports/PROJECT_OVERVIEW.md`,
  `reports/landscape/market_landscape.md`, исходное ТЗ `PREDIX_WEATHER_SPEC.md` (v0.2).

## 1. Цели и границы

- Обслуживать **128 погодных серий Polymarket** (59 max, 51 min, 10 rain, 5 climate, 3 hurricane), начиная с топ-10 городов.
- Хранить сырьё и историю так, чтобы любое решение воспроизводилось по сохранённым входам и версиям.
- Разделять: погодная модель (не видит цены) / рыночные данные / исполнение (бумажное до отдельного решения).
- SQLite локально сейчас; PostgreSQL — при переходе к многопроцессной записи/большим объёмам (порт по миграциям).
- Вне границ: реальные заявки, ключи, маркет-мейкинг, Kalshi (API из РФ 403).

## 2. Принципы

1. **Модульный монолит + CLI/планировщик**: пакеты `predix.*`, общие модели и реестр; задания идемпотентны по
   `(job_name, run_key)`.
2. **Content-addressed сырьё**: `data/raw/<категория>/<sha256[:16]>.<ext>` + `.meta.json`, без перезаписи;
   в реестре `raw_objects` ссылается на файл.
3. **Версионируемые неизменяемые профили правил**: `(profile_id, version)`; изменение текста правил меняет
   хеш → `REVIEW_REQUIRED`; `RULES_VERIFIED` — только вручную.
4. **Дисциплина времени**: `decision_at`, `ready_at ≤ decision_at`, выбор последнего доступного выпуска
   (fallback D-1 → D-2), отсечение устаревших снимков (`DATA_STALE`), половина суток в UTC, расчётные сутки — IANA-зона города.
5. **Идемпотентность и ревизии**: повторный сбор не создаёт дублей; исправление наблюдения — новая ревизия,
   `first_seen_at` прежней сохраняется; решение неизменяемо.
6. **Модель не видит цен; исполнение не видит будущего**: вероятности — из погодных данных; EV/edge — из стакана
   на момент решения; для рыночного ориентира нормализованные середины не используются для исполнения.

## 3. Компоненты

```
┌───────────────────────────── Источники ─────────────────────────────┐
│ Polymarket Gamma / CLOB / data-api v2 (события, правила, книги,     │
│ цены, сделки) · Open-Meteo Single Runs/Ensemble (ECMWF, GFS, …) ·   │
│ IEM ASOS · NCEI · Aviation Weather METAR · NWS · Meteostat         │
└───────────────┬─────────────────────────────────────────────────────┘
                │ HTTP (audit.http.HttpClient: таймауты, ретраи, паузы, raw)
                ▼
┌──────────────────────────── Ingest (predix.ingestion) ──────────────┐
│ contracts · observations · daily_actuals · forecasts (eve/batch) ·  │
│ markets (book snapshots, trades) · prices (as_of) · series discover │
└───────────────┬─────────────────────────────────────────────────────┘
                ▼
┌──────────────────────────── Реестр (predix.storage) ────────────────┐
│ SQLite data/predix.db (миграции 0001–0003 + 0004+): stations,      │
│ resolution_profiles, weather_series, events, outcomes, settlements,│
│ forecast_runs/values, observations, daily_actuals, market_*,        │
│ decisions, paper_orders, paper_fills, ledger, experiments, job_runs │
└───────┬───────────────────────┬───────────────────────┬─────────────┘
        ▼                       ▼                       ▼
┌────────────────┐   ┌─────────────────────┐   ┌──────────────────────┐
│ Модели/оценка  │   │ Исполнение (paper)  │   │ Отчётность           │
│ predix.models  │   │ predix.execution    │   │ predix.reporting     │
│ климатология,  │   │ VWAP, fees, EV,     │   │ dashboard.html,      │
│ NWP+ошибки,    │   │ портфель, лимиты,   │   │ daily report, lab    │
│ ансамбль, H2,  │   │ решения, ledger,    │   │ experiments          │
│ метрики, пул   │   │ reconcile           │   │                      │
└────────────────┘   └─────────────────────┘   └──────────────────────┘
```

Пакеты (текущие → целевые):

| Пакет | Сейчас | Добавить в v2 |
|---|---|---|
| `domain` | Station, ResolutionProfile, Outcome, units, calendar | City/Series-модель, `kind` (max/min/rain), профили °C, парсер подписей °C |
| `rules` | partition/mapping/loader (°F) | обобщение precision/округления для °C и половинных диапазонов |
| `audit` | Polymarket/IEM/NCEI/Open-Meteo/… + этап 0 | `audit series` (128 серий), `audit rules --city`, пробы источников по странам |
| `storage` | Registry, миграции 0001–0003 | миграция 0004: `weather_series`, `forecast_runs` с `location_key`, `bbo`, политика ретенции |
| `ingestion` | contracts/observations/daily_actuals/forecasts/markets | параметризация городом; батч по городам; pacing по квотам; `prices` по расписанию |
| `models` | `mvp.py` (KLGA, max) | мультигородской датасет, min/max, пул/срезы, калибровка, пре-регистрация |
| `execution` | YES-покупка, ledger, `decide` | NO, портфель, закрытие, `reconcile` (SETTLEMENT), T09–T12, стресс-тесты |
| `reporting` | dashboard.html | мультигородской дашборд, ежедневная сводка, рейтинг городов |
| `lab` | experiments | те же + фиксация go/no-go и отложенного периода |

## 4. Модель данных (изменения)

### 4.1. Новые/изменённые таблицы (миграция `0004+`)

- `weather_series` — реестр погодных серий Polymarket:
  `series_id PK, slug, title, kind (daily_max_temp|daily_min_temp|rain|climate|hurricane), city, station_id,
  profile_id, active, recurrence, volume24hr_seen, checked_at`.
- `stations` — расширить: `country`, `wmo`, `icao` (внешние id уже в `external_ids_json`), `unit` не нужен (в профиле).
- `resolution_profiles` — уже поддерживает unit/precision/rounding/aggregation (`max|min`); добавить при необходимости
  `kind` и `label_format`; каждый город и тип — своя версия.
- `forecast_runs` — **ключ города**: сейчас PK `(source, model, run_time, product)` без локации; в v2
  `location_key` (например `KLGA` или `lat,lon`) входит в PK (новая таблица + перенос данных), `product` = `hourly temperature_2m`.
  `forecast_values` уже содержит `point` — оставить, `point` = `location_key`.
- `daily_actuals` — уже по `station_id, date`; для новых городов грузить историю 2016–2026.
- `observations` — уже по `station_id, source, observed_at, variable, revision`.
- `market_snapshots` — разделить уровни хранения:
  - полные книги (текущий формат, JSON; сжатие) — реже/по окнам;
  - новая `books_bbo` (event_id, outcome_id, token_id, side, fetched_at, best_bid, best_ask, bid_size, ask_size, spread) —
    каждые 5 минут, лёгкая.
- `market_price_points`, `market_trades` — без изменений (уже строчные по токенам).
- `decisions`, `paper_orders`, `paper_fills`, `ledger` — добавить связь со стратегией/городом; reconcile-операции
  (`SETTLEMENT`, `VOID`, `DISPUTED`).
- `job_runs` — оставить; run_key = `job + local_date + entity` (город/серия/событие).

### 4.2. Ключи и идемпотентность

- Событие: `polymarket:<venue_event_id>`; диапазон: `(event_id, market_id)`; профиль: `(profile_id, version)`.
- Наблюдение: `(station_id, source, observed_at, variable, revision)`; прогноз: `(source, model, location_key, run_time,
  point, variable, valid_time)`; снимок: `(event_id, token_id, fetched_at)`; решение: `event_id|strategy|decision_at`.
- Повторный запуск с тем же ключом и содержимым — `unchanged`/`0`; изменённое содержимое — `updated` (кроме профилей:
  новая версия).

## 5. Потоки данных и расписание заданий

| Задание | Периодичность | Что делает | Ключ повтора |
|---|---|---|---|
| `discover_series` | раз в неделю / по требованию | список серий/городов из Gamma, обновление `weather_series` | `series_week` |
| `discover_contracts` | 1 раз/сутки + перед решением | события/диапазоны/итоги по активным городам | `contracts_<date>` |
| `poll_forecast_runs` | окна после 00/06/12/18 UTC (задержка 4–6 ч) | отдельные выпуски ECMWF/GFS по городам; пропуск уже загруженных | `forecast_<model>_<run>` |
| `poll_observations` | 5–10 мин в светлое время города | NWS latest / Aviation Weather METAR по станциям | `obs_<station>_<slot>` |
| `snapshot_books_bbo` | каждые 5 мин | BBO по всем активным weather-событиям (все диапазоны, YES/NO) | `bbo_<slot>` |
| `snapshot_books_full` | 15–30 мин + окна вокруг решения/расчёта | полные книги для активных диапазонов | `book_<slot>` |
| `ingest_trades` | 1–5 мин | поток сделок по condition_id активных событий | `trades_<slot>` |
| `ingest_prices_asof` | T-1 12:00, T-1 18:00, T 08:00, T 12:00 local | history `as_of` по всем диапазонам для оценки и H2 | `prices_<event>_<asof>` |
| `decide` | в моменты решения (paper) | вероятности модели против стакана, EV, лимиты | `decision_id` |
| `reconcile` | после расчёта события | итог → `SETTLEMENT` в ledger, PnL, сводка статусов | `reconcile_<event>` |
| `daily_report` | 1 раз/сутки | сводка, dashboard, журнал | `report_<date>` |

Планировщик: на старте — Windows Task Scheduler / `predix job`-цикл; при масштабировании — отдельный процесс/контейнер.
Все задания пишут `job_runs` и не выполняются повторно после `success` с тем же ключом.

## 6. Хранилище и объёмы

- **SQLite (WAL)** — текущий локальный реестр; достаточно для этапов 1–3 (десятки тысяч событий, миллионы строк).
  Переход на **PostgreSQL** — когда появляется многопроцессная запись или > ~10–20 млн строк (порт миграций + слой репозиториев).
- **Сырьё**: `data/raw` (content-addressed), растёт от `polls`; добавить ретенцию на тяжёлые полные книги (сжатие gzip/zstd,
  удаление старых полных книг после агрегации в BBO, если не нужны для replay).
- **Оценка объёма мультигорода**: ~90–130 активных событий/сутки (59 max + 51 min + rain), ~11 диапазонов × 2 стороны
  → ~2,5–3 тыс. токенов; BBO каждые 5 мин = ~0,8 млн строк/сутки (~десятки МБ в SQLite, допустимо; при росте — Parquet-партиции
  по датам); полные книги — только по окнам/реже, иначе объём неконтролируем.
- **Партиционирование/архив**: ежемесячные выгрузки `market_*` и `observations` в Parquet (DuckDB) —
  по мере роста; сырьё остаётся в `data/raw`.

## 7. Модели и оценка

- **Единый датасет** на город/серию/kind: актуал (суточный max/min по локальным суткам), прогноз (макс/мин по часовым
  шагам выпуска в локальных сутках), рыночные цены на момент решения, исход (официальный диапазон).
- **Модели**: климатология (±15 дней, прошлые годы), NWP + эмпирические ошибки (walk-forward), ансамбль моделей
  (ECMWF IFS, GFS, ICON…), при необходимости — поправка bias по станции/сезону; H2: `M + R`.
- **Калибровка и метрики**: MAE/RMSE, CRPS, multiclass Brier, log loss, калибровка по бинам; блоки «город × месяц»;
  пул и срезы; нули/отсечки фиксируются заранее.
- **Пре-регистрация**: `configs/go_no_go.yaml` — критерии и отложенный период; код оценки не подбирает параметры на тесте.
- **Рынок**: `as_of`-точки на T-1 12:00 (и внутридневные для H2); нормализованные цены — только ориентир.
- **Рейтинг городов**: по разрыву «модель ↔ рынок» и ликвидности — куда идти с симулятором и H3.

## 8. Исполнение и бумажный контур

- Стадии: `NO_TRADE` (с причинами `RULES_NOT_VERIFIED`, `DATA_STALE`, `BOOK_MISSING/GAP`, `INSUFFICIENT_DEPTH`,
  `NO_EDGE`, `MODEL_DISTRIBUTION_INVALID`) → `PAPER_ORDER` → `FILLED/PARTIAL/NOT_FILLED` → `SETTLED` (после reconcile).
- Стоимость: проход по уровням ask (VWAP), комиссия тейкера `C×rate×p×(1−p)` из `feeSchedule` рынка, проскальзывание;
  для портфеля — сценарии по всем исходам, EV, худший убыток.
- Лимиты: размер на диапазон/событие/город/банк; проверка устаревания снимка (по умолчанию 2 ч); запрет повторной
  заявки; при `UNKNOWN` — сверка до повтора.
- `ledger`: `DEPOSIT`, `BUY`, `FEE`, `SETTLEMENT`, `ADJUST`; баланс восстанавливается из журнала.
- Реальный пилот — только после этапов 4–5, отдельным решением, с проверкой доступа/бюджета/аварийной остановки.

## 9. Наблюдаемость и качество данных

- Проверки: свежесть снимка, разрывы книги, хеш текста правил, полнота выпусков (доля дней с прогнозом),
  пропуски наблюдений, дубли дат, аномалии периодов (`startDate > endDate`, задержки > 72 ч).
- `job_runs` + логи; сводка в `daily_report`; `dashboard.html` и JSON-метрики.
- Аудит источников (`weather_sources.csv`, `market_sources.csv`) обновлять при каждом изменении API/условий.

## 10. Безопасность и доступ

- Публичные API без ключей; ключи/кошельки не используются до отдельного решения и не хранятся в репозитории.
- Kalshi/сторонние площадки из РФ — 403; использовать только при легальном доступе. Wunderground — вручную.
- Условия лицензий источников (Open-Meteo — некоммерческое использование и др.) фиксировать при масштабировании.
- Комплаенс РФ: без обхода блокировок; данные и решения — исследовательские, не инвестиционная рекомендация.

## 11. Миграция с v1 (чек-лист)

1. `0004`: `weather_series`; новая `forecast_runs` с `location_key` (перенос 248 выпусков KLGA), `books_bbo`.
2. Параметризовать `ingest forecast-eve` / `audit` координатами города (сейчас берутся из `configs/audit.yaml` — KLGA).
3. `event_model_probabilities`, `evaluate_mvp`, `run_decide`, `dashboard` — принимать `city/series` (профиль, станция, tz).
4. `rules`: парсер подписей и конвертация для °C; тесты T01/T02 на °C и дробные границы.
5. `reconcile` + `SETTLEMENT` в ledger; тесты T09–T12.
6. Планировщик: `job daily`/`job intraday`/`job reconcile`; ретенция сырья и полных книг.
7. Дашборд: мультигородская таблица (город × модель/рынок), рейтинг городов, paper-позиции.

## 12. Определение готовности (Definition of Done) по этапам

- **Спринт 1**: 10 городов, `RULES_VERIFIED`, `decision_ready=true`, тесты °C/°F и разбиений зелёные.
- **Спринт 2**: ≥95% покрытие «город × день» актуалами и прогнозами за 2026-08-20…now.
- **Спринт 3**: отчёт `mvp_multi_city.md` с пулом и срезами; рейтинг городов; вывод по H1/H2 на широкой выборке.
- **Спринт 4**: T05–T12 зелёные; paper-цикл с reconcile и PnL воспроизводится из журнала.
- **Спринт 5**: 7 дней непрерывной записи без пропусков; сводка/дашборд обновляются автоматически.
- **Спринт 6**: отчёт H3 + итоговый тест на отложенном периоде; go/no-go решение зафиксировано.
