# Интеграция диагностики сбора данных (00 «Общая платформа»)

Локальная версия — `src/predix/research/health/`, запускается отдельно и не меняет действующие пайплайны.

## Минимальное изменение (интерфейс)

1. `python -m predix.research.health` — CLI-диагностика; параметры: `--db`, `--config`, `--go-no-go`, `--start`, `--end`, `--demo`, `--json`, `--out`.
2. При интеграции в расписание (Windows Task Scheduler рядом с `shadow_intraday.vbs`): добавить задачу вроде `Predix health check`, запускающую
   `.\.venv\Scripts\python.exe -m predix.research.health --out reports/research/health/latest.md`
   на интервале после завершения дневного задания; без записи в базу (чтение `mode=ro`).
3. Не добавлять запись туда же, куда пишет shadow — отдельная read-only диагностика.
4. Алерты/разрывы из отчёта можно передать в операторское уведомление (не email/Telegram без отдельного согласования).

## Минимальное изменение для своевременности прогноза к T-1 18:00 (реализовано 2026-12-24, раунд 2)

Факты (подробно — `reports/research/health/README.md`, данные `data/predix.db` только для чтения):
- `PredixWeather-Daily` по `scripts/schedule_shadow_mode.ps1` — ежедневно 06:00 местного (01:00Z), но ПК ночью выключен; с `-StartWhenAvailable` задача выполняется при пробуждении: `daily-cities` фактически пишет в 08:06–08:54Z (≈09:00 UTC, 13:06–13:54 местного).
- Этот утренний запуск пишет выпуск «накануне» на **текущий** локальный день D (`run_daily_shadow` → `ingest_eve_forecasts(start=today_local, end=today_local, run_hour=12)`), т.е. уже после момента решения T-1 18:00 (23:00Z–02:00Z накануне, лаг 474–594 мин). Только расписанием это не исправить: без правки кода `daily-cities` не умеет писать выпуск на завтра.
- Запись до решения делает только блок в `src/predix/ingestion/shadow.py::run_prices_job` (цель `local.date()+1`). Ранее был жёсткий `local.hour == 11`: для KSEA (11:00 PST = 19:00Z, 12Z-выпуск уже вышел) сработало — выпуск записан 2026-12-23T19:19:15Z, за 400.8 мин до решения; для восточных станций (11:00 EST = 16:00Z) 12Z-выпуск ещё не опубликован — в `job_runs` 5 partial-прогонов 16:05–16:45Z 24.12 с 6 ошибками `full forecast unavailable` (KLGA/KMIA/KATL × 2 модели).

Что сделано (изменено в этом раунде):
1. `configs/shadow.yaml` (`prices`): добавлен `forecast_retry_hour_local: 17` (час перед решением T-1 18:00: 17:00 ET = 22:00Z, CT = 23:00Z, MT = 00:00Z, PT = 01:00Z; к этому часу 12Z-выпуск уже опубликован — наблюдалось 19:19Z).
2. `src/predix/ingestion/shadow.py`: в `ShadowConfig` добавлено поле `forecast_retry_hour_local: int = 11` (значение по умолчанию сохраняет прежнее поведение), `load_shadow_config` читает `prices.forecast_retry_hour_local`, `run_prices_job` сравнивает `local.hour` с `cfg.forecast_retry_hour_local`. `target = local.date() + 1` и `ingest_eve_forecasts` не менялись.
3. `tests/unit/test_shadow.py`: добавлен `test_forecast_retry_hour_local_17` (срабатывание в 17:00 local для NY и LA, отсутствие в 11:00; цель — следующий локальный день) и проверка поля в `load_shadow_config`; старый `test_pre_noon_forecast_collection` проходит (default = 11).
4. Частотное расписание не менялось: `PredixWeather-Prices` идёт каждые 10 мин, в окне 17:00–17:59 будет 5–6 попыток; `scripts/shadow_*.cmd/.vbs` не менялись.
5. `scripts/schedule_shadow_mode.ps1` (раунд 3): добавлена задача `PredixWeather-ForecastWake` — `shadow_prices.vbs` с `-WakeToRun` и пятью ежедневными триггерами на локальные часы, соответствующие UTC 21:00, 22:00, 23:00, 00:00, 01:00 (для машины +05:00 — 02:00..06:00). В эти часы местное время одной из US-станций равно 17:00 (`forecast_retry_hour_local`), набор из 5 часов покрывает зимнее и летнее время (EDT/CDT/MDT/PDT: 21:00Z..00:00Z; EST/CST/MST/PST: 22:00Z..01:00Z). Отдельная задача, а не `WakeToRun` на `PredixWeather-Prices`, чтобы не будить ПК каждые 10 минут. Добавлены `-NoWake` (не создавать), `-DryRun` (показать, не регистрируя), `-Remove` удаляет и wake-задачу, `-WakeUtcTimes` (переопределить UTC-часы). Синтаксис проверен PowerShell-парсером и `-DryRun`.

Что остаётся сделать пользователю (на live-Планировщике задача ещё не зарегистрирована, wake-таймеры не проверялись):
1. Один раз выполнить `powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1` (перерегистрирует 3 задачи с `-Force` и создаст `PredixWeather-ForecastWake`; при необходимости админ-права на запись задач). Проверка: `Get-ScheduledTask -TaskName PredixWeather-ForecastWake`, `Get-ScheduledTaskInfo -TaskName PredixWeather-ForecastWake`, `powercfg /waketimers`.
2. Разрешить таймеры пробуждения в электропитании: Панель управления → Электропитание → Настройка схемы → Дополнительные параметры → Сон → «Разрешить использование таймеров пробуждения» = Включить; или из админ-консоли:
   `powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1; powercfg /setdcvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1; powercfg /S SCHEME_CURRENT`
3. ПК должен быть в режиме сна/гибернации (не выключен): `WakeToRun` не поднимает машину из полного выключения (S5); аппаратная часть/BIOS должна поддерживать пробуждение по RTC (на части плат — «Resume by Alarm»); сеанс пользователя должен оставаться активным (заблокированный экран допустим — задачи зарегистрированы в контексте текущего пользователя и при выходе из сеанса не выполняются).
4. Если это невозможно — остаётся вариант always-on хоста или признание окна ~09:00 UTC (08:06–08:54Z) штатным утренним backfill-окном.

Что остаётся (инфраструктура): на текущем ПК задачи не выполнялись в 20:29Z–08:49Z (ночной простой, видно по разрывам `intraday`/`prices` и алерту `missed_run` на 740 мин), а окно 17:00 ET–17:00 PT (22:00Z–01:00Z) попадает в него. На реальных данных новое окно ещё не наблюдалось: первый прогон `prices` в 17:xx local при включённом ПК появится в `job_runs` (`eve_forecasts`), а в отчёте — как `on_time` с отрицательным `lag_minutes` в секции «Своевременность прогноза».

Проверка результата — `python -m predix.research.health`: в секции «Своевременность прогноза (выпуск «накануне» к последнему моменту решения)» статус `on_time` и отрицательный `lag_minutes` (запас до момента решения) для всех станций с событиями в периоде.

Если окно 22:00Z–01:00Z на этом ПК недоступно — признаём текущее окно ~09:00 UTC (08:06–08:54Z) штатным утренним backfill-окном; своевременность к T-1 18:00 тогда остаётся 0–50% (наблюдалось 1/18 событий) и фиксируется в отчёте.

## Интерфейс

- Вход: `data/predix.db` (чтение), `configs/shadow.yaml`, опционально `configs/go_no_go.yaml`.
- Выход: текстовый/JSON отчёт (stdout или `--out <файл>`), ничего в базу не пишется.
- Демонстрация: `--demo` собирает временную базу в Temp и не пишет в основную.

## Что НЕ меняется

- `src/predix/cli.py`, `scripts/`, `migrations/`, `configs/` — только чтение.
- Действующий shadow-сбор, сайт и соседние модули — не тронуты.
