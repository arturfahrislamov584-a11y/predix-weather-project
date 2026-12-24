# Predix Weather

[Карта всех проектов](projects/README.md) · [Общая архитектура](projects/ARCHITECTURE.md) · [План разработки](projects/ROADMAP.md) · [Идеи](projects/INBOX.md)

Исследовательский контур для оценки погодных рынков Polymarket по ТЗ `PREDIX_WEATHER_SPEC.md` (v0.2). Цель на текущем этапе — фундамент домена и правил, на который будут навешиваться сбор данных, симулятор и отчёты. Реальные заявки и торговые ключи вне границ проекта.

## Ключевые документы

- `docs/work-plan-v2.md` — новый план работ v2 (мультигородской конвейер: спринты 0–6, приёмка, бюджет, риски).
- `docs/architecture-v2.md` — архитектура v2 (модель данных и миграция 0004+, потоки, расписание заданий, объёмы, чек-лист миграции).
- `reports/PROJECT_OVERVIEW.md` — единый сводный обзор: что найдено и проанализировано, этапы 0–3, метрики,
  вердикты по гипотезам, дорожная карта, карта файлов.
- `reports/landscape/market_landscape.md` + `weather_series.csv` — разведка рынков предсказаний
  (Polymarket: 128 погодных серий, 59 городов на max и 51 на min; категории; Kalshi и другие площадки).
- `reports/dashboard.html` — автономный HTML-дашборд; `reports/audit/`, `reports/eval/`, `reports/decisions/` — отчёты.
- `reports/eval/mvp_multi_city.md` — мультигородской пилот (9 станций США, 451 событие): климатология → ECMWF+GFS →
  ансамбль против рынка. В архивной реконструкции для 357 событий есть прогноз ансамбля и цены всех исходов не старше 15 минут.
  На этих датах рынок точнее во всех 9 городах. Время доступности архивных прогнозов не подтверждено.
- [H3](reports/eval/h3.md) сравнивает движение нормированных котировок от момента получения METAR
  на окнах 15, 30, 60, 180, 300, 900 и 1800 секунд. Для сравнения нужны обе стороны временного окна.
  Пятиминутный планировщик не обеспечивает секундную частоту.
- Задание `job prices` в течение часа до местного полудня запрашивает ECMWF и GFS на завтра.
  Повторно проверяет пропущенные исходы. Время записи каждого шага прогноза хранится в `forecast_values.ingested_at`.
- Симулятор по умолчанию требует `RULES_VERIFIED`. Для отдельного исследовательского запуска
  есть `--allow-unverified-research`. Он не обходит `REVIEW_REQUIRED`.
- `reports/audit/rules_cities.md` — аудит правил городов (9 станций, 1818 закрытых событий): разбиение диапазонов
  корректно в 1817, сверка вычисленного победителя с официальным — 1711 из 1729 (99,0%); у KDEN до 23.10.2026
  правила называли другую станцию (Buckley, KBKF) — найдено аудитом.
- `configs/go_no_go.yaml` — зафиксированные критерии go/no-go (edge, выборка, риск, полнота данных, вердикты);
  `configs/shadow.yaml` — что и как часто пишет теневой режим.
- `site/index.html` — сайт-презентация проекта (автономный HTML, ~49 КБ): ландшафт рынка, аудит, интерактивный
  мультигородской MVP-проводник (метрики/поиск/сортировка), бумажное решение, план и данные. Сборка:
  `.venv\\Scripts\\python.exe scripts\\build_site.py`. **Опубликован:** https://arturfahrislamov584-a11y.github.io/predix-weather/
  (репозиторий https://github.com/arturfahrislamov584-a11y/predix-weather; повторная публикация —
  `docs/deploy-github-pages.md` и `scripts/deploy_github_pages.ps1`).

## Что уже реализовано

Этап 1 (фундамент):

- `src/predix/domain` — станции (`Station`), профили расчёта (`ResolutionProfile`, `Outcome`), точные единицы температуры (`units.py`), расчётные сутки с учётом переходов времени (`calendar.py`).
- `src/predix/rules` — загрузка YAML-профилей, проверка хеша текста правил (изменение текста → `REVIEW_REQUIRED`), проверка полноты разбиения диапазонов (пробелы/перекрытия блокируют решение), `map_value_to_outcome`.
- `src/predix/labels` — запись итога события (`RESOLVED`, `DISPUTED`, `AMBIGUOUS`, `MISSING`), сверка вычисленного диапазона с официальным победителем.
- `configs/` — кандидат станции KLGA и шаблон профиля диапазонов (не проверенные правила).
- CLI `predix` с командами `rules validate`, `rules map`, `calendar day`.
- Тесты этапа 0/1: покрыты T01 (границы диапазонов, блокировка при пробеле/перекрытии) и T02 (отрицательные и дробные границы, однократная конвертация, весенние/осенние переходы времени).

## Этап 0 — аудит (реализован)

Команды `predix audit` собирают материалы этапа 0 в `reports/audit/` на живых публичных данных
(сырые ответы с хешами — в `data/raw/`, промежуточные сводки — в `data/audit/`):

```powershell
.\.venv\Scripts\predix.exe audit supply       # market_supply.md: события, диапазоны, объём, снимок стакана, история цен
.\.venv\Scripts\predix.exe audit settlements  # settlement_audit.md/.csv: сверка итогов 40 событий с IEM ASOS и NCEI
.\.venv\Scripts\predix.exe audit sources      # weather_sources.csv, market_sources.csv: проверка источников
.\.venv\Scripts\predix.exe audit economics    # economics.md: постоянные затраты и требуемый оборот
.\.venv\Scripts\predix.exe audit all          # всё последовательно
```

Конфигурация аудита — `configs/audit.yaml` (период, пояс, критерии, моменты решения, сетка объёмов).
Итоговое решение по этапу 0 — `reports/audit/decision.md`.

Результаты первого прогона (2026-12-22 UTC): 695 закрытых событий NYC за 2025-01-22 … 2026-12-21,
6048 диапазонов; медиана объёма события ≈ $78 тыс.; живой стакан активного события — 9 из 11
диапазонов с обеими сторонами, медианный спред 0,9¢; истории L2-стакана нет (только снимок `/book`),
история цен 3h/12h постоянна, 1m ≥7 дней; Wunderground из РФ недоступен (403); сверка итогов:
IEM ASOS 35/38, NCEI 21/25; политика и планирование — в `decision.md`.

## Этап 1 — реестр и сбор (реализован)

Локальный реестр на SQLite (`data/predix.db`, миграции — `migrations/sqlite/0001_init.sql`;
схема переносима на PostgreSQL отдельным портом — сервер БД в этом окружении не установлен).
Таблицы: `stations`, `resolution_profiles` (версии неизменяемы), `events`, `outcomes`,
`settlements`, `raw_objects` (сырьё по SHA-256), `forecast_runs`/`forecast_values`,
`observations` (ревизии при исправлении), `experiments` (журнал Predix Lab).

```powershell
.\.venv\Scripts\predix.exe db init                 # применить миграции
.\.venv\Scripts\predix.exe db summary              # число записей по таблицам

.\.venv\Scripts\predix.exe ingest contracts --series-id 10005           # события/диапазоны/итоги из Gamma
.\.venv\Scripts\predix.exe ingest observations --start 2026-12-18 --end 2026-12-21   # IEM ASOS tmpf
.\.venv\Scripts\predix.exe ingest forecast --run 2026-12-21T00:00 --model ecmwf_ifs   # Open-Meteo Single Runs

.\.venv\Scripts\predix.exe lab add --hypothesis "..." --metric CRPS --baseline climatology --decision PLANNED
.\.venv\Scripts\predix.exe lab list
```

Идемпотентность: повторный `ingest contracts` возвращает `unchanged`, повторный `ingest forecast` — `values_new: 0`,
повторные наблюдения — `unchanged`; исправленное значение создаёт новую ревизию, `first_seen_at` прежней не меняется.
Первый прогон (2026-12-23 UTC+5): 698 событий (695 закрытых + 3 открытых), 6081 диапазон, 696 итогов,
97 наблюдений IEM, 72 значения ECMWF IFS за выпуск 2026-12-21T00:00, журнал открыт записью `exp-0001`.

## Этап 1 (продолжение) — рыночные данные, суточные факты, задания

```powershell
.\.venv\Scripts\predix.exe ingest daily-actuals --start 2016-01-01 --end 2026-12-21   # суточные максимумы IEM (климатология)
.\.venv\Scripts\predix.exe ingest forecast-eve --start 2026-08-20 --end 2026-12-21    # отдельные выпуски D-1 12:00 UTC
.\.venv\Scripts\predix.exe ingest market                                              # снимок /book YES+NO и сделки торгующегося события
.\.venv\Scripts\predix.exe ingest prices --events 12                                  # цены history as_of на T-1 12:00 для закрытых событий
.\.venv\Scripts\predix.exe job daily --date 2026-12-23                                # ежедневное задание (повтор после success пропускается)
```

Таблицы миграции `0002`: `market_snapshots`, `market_price_points`, `market_trades`, `daily_actuals`, `job_runs`.
Первый прогон: 4007 суточных максимумов (2016–2026), 3354 наблюдения, 126 выпусков ECMWF IFS (6072 значения),
132 точки цен, 44 снимка стакана, 169 сделок; `job daily` при повторе вернул `skipped`.

## Этап 2 — погодный MVP и проверка гипотез (реализован, предварительно)

```powershell
.\.venv\Scripts\predix.exe ingest forecast-eve --start 2026-08-20 --end 2026-12-21 --model gfs_global   # вторая модель для ансамбля
.\.venv\Scripts\predix.exe ingest prices --events 15 --decision-hour 12 --offset-days 0                 # внутридневные цены H2
.\.venv\Scripts\predix.exe evaluate mvp --start 2026-11-01 --end 2026-12-21 --train-start 2026-08-20 --second-model gfs_global
```

Отчёт: `reports/eval/mvp_report.md` (метрики — `data/eval/mvp_eval.json`). Walk-forward на 50 событиях KLGA:
климатология (окно ±15 дн., 2016–2026) против ECMWF IFS и GFS (run D-1 12:00 UTC), среднее моделей (ансамбль двух моделей)
с эмпирическим распределением ошибок; сравнение с рынком на общих датах; H2 через `T_final = M + R` против рыночных цен 12:00 local.

Актуальные метрики KLGA приведены в [отчёте MVP](reports/eval/mvp_report.md).
Для каждого сравнения используйте строки с общими датами.
Записи в журнале: `exp-0002` (базовый MVP), `exp-0003` (ансамбль + H2 против рынка).

## Этап 3 — симулятор исполнения и бумажное решение (реализован)

- `src/predix/execution/`: проход по уровням ask (VWAP), комиссия тейкера `C × rate × p × (1 − p)`,
  полная стоимость, EV, сценарная оценка портфеля YES по всем исходам, худший убыток, валидация распределения.
- Приёмочные проверки T05–T08 — в `tests/unit/test_execution.py` (включая точные числа T06–T08 из ТЗ).
- Миграция `0003`: `decisions`, `paper_orders`, `paper_fills`, `ledger`. Решение неизменяемо и идемпотентно
  (повтор с тем же ключом возвращает прежнее), баланс восстанавливается из журнала проводок.
- Команда `predix decide --event-slug <slug> [--size 100 --bankroll 500 --min-edge 0.05 --min-ev 0.50]`
  → `reports/decisions/decision-<slug>-<дата>.md`; `predix decisions` — список решений.
- Первый живой прогон (2026-12-23, событие `highest-temperature-in-nyc-on-december-24-2026`): **PAPER_ORDER**
  по ансамблю ECMWF+GFS — 100 YES диапазона 60–61 °F по VWAP $0,0794 (стоимость $7,94 + комиссия $0,07 = $8,02),
  EV $31,65 при p = 0,397, исполнение FILLED по 6 уровням; баланс после $491,98. Запись в журнале: `exp-0004`.

## Теневой режим (спринт 5) и аудит правил

Запись данных не восстанавливается задним числом, поэтому теневой режим запущен 23.12.2026 и работает по расписанию
Планировщика Windows (задачи `PredixWeather-Intraday` каждые 5 минут, `PredixWeather-Prices` каждые 10 минут,
`PredixWeather-Daily` раз в сутки в 06:00; режим «только при входе в систему»):

```powershell
.\.venv\Scripts\predix.exe job intraday      # BBO top-5 каждые 5 мин, полный стакан каждые 30 мин и у моментов решения,
                                             # сделки, наблюдения IEM ASOS за текущие сутки, обновление открытых событий
.\.venv\Scripts\predix.exe job prices        # цены as_of в моменты T-1 12:00, T-1 18:00, T 08:00, T 12:00 (локально)
.\.venv\Scripts\predix.exe job daily-cities  # 9 городов: контракты/итоги, наблюдения и суточные факты за вчера, ECMWF+GFS
.\.venv\Scripts\predix.exe job status        # последние запуски job_runs и алерты missed_run/failed_run
powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1          # зарегистрировать задачи
powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1 -Remove  # снять задачи
```

- Миграция `0005`: `market_snapshots.snapshot_kind` (`bbo`/`full`) и таблица алертов `job_alerts`.
- Идемпотентность по 5-минутному слоту (`job_runs`, ключ `YYYY-MM-DDTHH:MMZ`); при пропуске успешного запуска
  дольше порога пишется алерт `missed_run` (при старте задания — один на эпизод).
- Логи: `data/logs/intraday.log`, `prices.log`, `daily_cities.log`.
- Докачка истории: `scripts/backfill_prices.py` — цены `as_of` на 4 момента решения по всем закрытым событиям
  ноября–декабря (414 событий, 17 303 новые точки); `ingest observations --station ... --start ... --end ...` —
  почасовые наблюдения по станциям.

Аудит правил городов:

```powershell
.\.venv\Scripts\predix.exe audit rules       # → reports/audit/rules_cities.md + data/audit/rules_cities.json
```

## Симулятор v2 и reconcile (спринт 4)

```powershell
.\.venv\Scripts\predix.exe decide --event-slug highest-temperature-in-nyc-on-december-24-2026 --side auto
.\.venv\Scripts\predix.exe decide --event-slug <slug> --require-verified-rules
.\.venv\Scripts\predix.exe reconcile    # → reports/decisions/reconcile.md + data/decisions/reconcile.json
```

- `run_decide`: выбор стороны YES/NO (`--side auto|YES|NO`); цена NO берётся из книги NO-токена
  (`evaluate_buy_no`, дополнение вероятности 1−p); лимит полной стоимости на событие — из
  `configs/go_no_go.yaml` (`risk.max_loss_per_event_pct_of_bankroll`, 2% банка → `RISK_LIMIT_EXCEEDED`);
  проверки T09 до расчёта: `TOKEN_CHANGED`, `BOOK_GAP`, `RULES_REVIEW_REQUIRED` / `RULES_NOT_FOUND` /
  `RULES_NOT_VERIFIED` (при `--require-verified-rules`), `DATA_STALE`; `inputs_hash` в payload — хеш входов
  для воспроизводимости (T12); повтор после сбоя между списанием и фиксацией не списывает дважды (T10).
- `predix reconcile`: для RESOLVED-событий — выплата по позиции (YES платит, если выиграл его диапазон;
  NO — если не выиграл), запись `SETTLEMENT` в ledger идемпотентно; VOID/DISPUTED/MISSING/AMBIGUOUS
  фиксируются в `order_settlements` и в сводке без выплаты и без «выдуманного возврата»; PENDING перепроверяется.
- Миграция `0006_simulator_v2.sql` (таблица `order_settlements`). Тесты T09–T12 — `tests/unit/test_simulator_v2.py`;
  всего **79 passed**. Живой reconcile 2026-12-23: 1 заявка (YES 60–61°F, 100 шт) — `PENDING`, баланс $491,98.

## Дашборд

```powershell
.\.venv\Scripts\predix.exe dashboard        # → reports/dashboard.html (автономный HTML, без внешних ресурсов)
```

Дашборд собирает из реальных данных: итоги аудита (рынок, объём, ликвидность, сверка итогов), метрики погодного MVP
с диаграммами, живое бумажное решение по диапазонам, статус гипотез H1–H3 и команды воспроизведения.

## Быстрый старт

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\predix.exe --help
```

Примеры:

```powershell
.\.venv\Scripts\predix.exe rules validate --profile configs\resolution_profiles\klga_daily_max_v1.example.yaml
.\.venv\Scripts\predix.exe rules map --profile configs\resolution_profiles\klga_daily_max_v1.example.yaml --value 58
.\.venv\Scripts\predix.exe calendar day --tz America/New_York --date 2026-11-01
```

## Что дальше

- Теневой режим: накопить 7+ дней записи без пропусков (сейчас задачи работают, алерты `missed_run` пишутся при паузах).
- Симулятор v2 и `predix reconcile`: NO, портфели, `SETTLEMENT` в ledger, T09–T12 и стресс-тесты (спринт 4 плана v2).
- Международные города (°C: London, Paris, Tokyo, Shanghai, Seoul, Singapore, Wellington и др.) — парсер подписей и профили.
- Серии дневного минимума и дождя; больше моделей (ICON и др.); 2–3 месяца записи → H3 и итоговый тест на отложенном
  периоде по зафиксированным в `configs/go_no_go.yaml` критериям.

## Проверка гипотез из публичных материалов Predix

[Разбор канала](reports/landscape/predix_channel.md) и [результаты по станциям](reports/eval/timing.md).
Команда `predix evaluate timing --start 2026-11-01 --test 2026-12-01 --end 2026-12-21`
использует локальный реестр и список станций из configs/shadow.yaml. Записывает timing.md и timing.json в reports/eval.
