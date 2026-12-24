# Box Office — граница интеграции

Модуль `src/predix/research/cinema/` — изолированный локальный пакет направления 05. Он
не добавляет общей CLI, миграций, таблиц, зависимостей или прав на запись. Этот файл
описывает минимальный интерфейс для подключения реального источника без изменения общих
частей репозитория.

## Что уже есть (не меняет остальной код)

- `predix.research.cinema` — схема релиза и сеанса (`model.py`), загрузчик CSV с построчной проверкой (`loader.py`), **воспроизведение официального итога по опубликованным агрегатам** (`official.py`: `load_daily_gross`, `load_weekends`, `first_weekend_window`, `weekend_window`, `reproduce_window_gross`, `reproduce_weekends`), журнал повторов и сводка (`replay.py`), синтетический демонстрационный набор (`demo.py`).
- `python -m predix.research.cinema` — демонстрационный запуск, включая раздел воспроизведения официального итога по агрегатам.
- Примеры: `examples/release.csv`, `examples/sessions.csv` (синтетические), `examples/official_daily.csv` (119 официальных суточных строк The Numbers для Inside Out 2), `examples/official_weekends.csv` (17 официальных уикендов), `examples/deadpool_wolverine_daily.csv` и `examples/deadpool_wolverine_weekends.csv` (105 суточных строк и 15 уикендов Deadpool & Wolverine), `examples/dune_part_two_daily.csv` и `examples/dune_part_two_weekends.csv` (77 суточных строк и 11 уикендов Dune: Part Two).

## Минимальные изменения для интеграции (не выполнены в этом сеансе)

1. Добавить в `projects/05-box-office/` источник CSV (формат release.csv / sessions.csv)
   с реальной территорией и данными продаж, либо источник Parquet/JSONL той же схемы.
2. В общем CLI (`predix research cinema`) — один подходящий подмодуль. В модуле не
   используется никакая запись в общий CLI, планировщик или БД.
3. Отдельная секция данных в БД (например `cinema_releases` / `cinema_sessions`) —
   требуется миграция SQLite (0007_cinema.sql) ДО запуска реального цикла, если будем
   хранить снимки. В этом файле она не реализована.
4. `data/predix.db` открывается только для чтения через SQLite URI с `mode=ro` —
   текущий модуль БД не открывает вообще.

## Что НЕ должно входить в общий CLI

- Никакой записи в базу и никаких эффектов на рабочие задания.
- Никакой авторизации, ключей и отправки сообщений.
- Никакой торговой логики: это исследовательский модуль, не торговый.

## Точка входа

Минимальный интерфейс: `python -m predix.research.cinema --release PATH --sessions PATH`.
Дальше те же CLI-поверхности, но без демонстрационных данных — чистые загрузка и проверка.

## Тестирование

`.\.venv\Scripts\python.exe -m pytest tests/research/cinema -q`
