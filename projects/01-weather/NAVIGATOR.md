# Weather · навигатор для внешнего консультанта

Репозиторий: https://github.com/arturfahrislamov584-a11y/predix-weather-project (ветка `main`).

Это краткая карта направления «01 Weather». Полные детали — в файлах по ссылкам ниже.

## С чего начать чтение

1. [STATUS.md](STATUS.md) — текущее состояние, цифры, ограничения, следующий шаг.
2. [BACKLOG.md](BACKLOG.md) — что сделано и что осталось.
3. [README.md](README.md) — суть направления и правила приёмки.
4. [reports/research/weather/README.md](../../reports/research/weather/README.md) — отчёт: независимость 4 моделей + вклад в ансамбль (JSON рядом: `README.json`).

## Код (зона Weather)

- `src/predix/research/weather/independence.py` — проверка независимости моделей по станциям (пары, совпадение рядов, корреляция ошибок).
- `src/predix/research/weather/ensemble_eval.py` — вклад моделей в ансамбль (методика MVP, bootstrap, блоки, станции).
- `src/predix/research/weather/error_window.py` — сравнение Brier «накопленная история vs 45 суток» (готов модуль, **не подключён к CLI**, нет тестов/отчёта).
- `src/predix/research/weather/__main__.py` — CLI: `python -m predix.research.weather` (флаги `--models`, `--start`, `--end`, `--stations`, `--run-hour`, `--db`, `--out`, `--out-json`, `--skip-ensemble`).
- `tests/research/weather/` — тесты (сейчас 28 проходят).

Общий код (только читать/импортировать, не редактировать):

- `src/predix/models/mvp.py` — `evaluate_mvp`, `forecast_daily_max`, `archive_run`, `eve_cutoff`.
- `src/predix/domain/calendar.py` — `settlement_day_bounds` (локальные сутки 23/24/25 часов).
- `configs/shadow.yaml` — окна `decision_moments_local` для анализа рынка.
- `reports/eval/timing.md`, `src/predix/models/timing.py` — анализ времени входа по котировкам (контекст).

## Данные

- `data/predix.db` в репозиторий **не входит** (в `.gitignore`). Если нужны данные из БД — попроси исполнителя выполнить SQL и прислать результат.
- В репозитории есть отчёты и выгрузки: `reports/eval/*.md`, `data/eval/*.json`, `reports/research/weather/README.{md,json}`.

## Ключевые факты (сверяй с STATUS.md и отчётом)

- Станции (11): KLGA, KAUS, KDAL, KORD, KMIA, KSEA, KDEN, KATL, KHOU (°F); NZWN (Wellington) и RJTT (Tokyo) (°C).
- Модели (4): `ecmwf_ifs`, `gfs_global`, `ecmwf_aifs025_single`, `icon_global`. `gem_global` отклонена (0 значений в RJTT).
- Прогнозы в БД загружены задним числом 2026-12-23 → `recorded_by_cutoff=0` везде, все прогнозы — архивные реконструкции.
- Ансамбль в MVP = простое среднее `(ecmwf_ifs + gfs_global)/2`, веса 50/50. Продакшн-веса и состав ансамбля не менять без согласования с заказчиком.
- Независимость: 0 полных совпадений часовых рядов ни в одной из 6 пар; корреляция ошибок 0,55–0,65; период 2026-11-01..2026-12-21.
- Ансамбль (399 общих событий, train_start 2026-08-20, min_train=10, bootstrap 2000 seed=20261224): база Brier 0,788; +AIFS 0,768 (Δ −0,019, 95% ДИ [−0,034; −0,003] — значимо); +ICON 0,782 (Δ −0,006, не значимо); все 4 0,771 (Δ −0,017, не значимо); log loss не значим нигде.

## Открытые задачи (BACKLOG)

1. **error_window**: подключить `error_window.py` к CLI, тесты, раздел отчёта, договориться о трактовке пропусков.
2. **Рынок + глубина стакана**: сравнение прогноза с рынком и отдельная оценка исполнения по глубине стакана (таблицы `market_snapshots`, `market_price_points`, `market_trades`, `paper_*`; см. `reports/eval/timing.md`).
3. **Протокол**: зафиксировать список станций и следующий период проверки до просмотра исходов.
4. **Расширение выборки**: окно за пределами 2026-11-01..12-21, дозагрузка истории/событий.
5. **Веса ≠ 50/50**: отдельный исследовательский эксперимент (не продакшн).

## Правила для консультанта

- Не выдумывать числа, пути и колонки; при нехватке данных — просить SQL/вывод у исполнителя.
- Изменения предлагать только в зоне `projects/01-weather/`, `src/predix/research/weather/`, `tests/research/weather/`, `reports/research/weather/`.
- БД — только чтение; никаких торговых заявок, ключей, платных API, отправки сообщений, коммитов/push.
- Результат оформлять готовыми файлами: путь + полное содержимое (Markdown/JSON/Python), либо патчем (`diff`), чтобы исполнитель применил.
