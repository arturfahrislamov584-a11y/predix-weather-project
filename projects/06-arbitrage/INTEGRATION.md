# Интеграция — 06 Arbitrage

Локальная версия скана работает отдельно (`python -m predix.research.arbitrage`),
без изменения общих модулей. Если потребуется подключить к платформе:

## Минимальное изменение

Добавить в `src/predix/cli.py` (или в отдельный sub-CLI) команду, которая
вызывает `load_real_scan(conn, event_id, sizes=...)` с чтением `data/predix.db`
через `open_readonly()` из `src/predix/research/arbitrage/core.py`.

## Интерфейс

| Функция | Назначение |
|---|---|
| `open_readonly(db_path)` | SQLite URI `mode=ro`, только чтение |
| `load_real_scan(conn, event_id, sizes=...)` | Событие + профили + синхронные снимки + скан; возвращает dict с `validation`, `sizes`, `confirmed`, `fetched_at`, `synchronized`, `rules_status`, `latency`, `latency_profile` |
| `scan_set(specs, books, sizes, rules_status=..., precision=..., tolerance_seconds=..., execution_order=...)` | Проверка + стоимость для указанных размеров; частичное заполнение, выход по бидам, последовательное исполнение |
| `validate_set(specs, books, ...)` | Проверка матрицы: partition, токены, синхронность, тип снимка, комиссии, закрытые исходы, правила |
| `find_synchronized_full_snapshots(conn, outcome_ids, event_id=...)` | Последний общий момент, когда все исходы имеют снимок kind=full |
| `latency_profile(conn, event_id, specs, sizes, decision_at=..., delays=...)` | Профиль задержки: as-of снимок на каждый шаг, возраст и свежесть данных |
| `books_as_of(conn, event_id, outcome_ids, as_of, decision_at=..., leg_times=...)` | Последний полный снимок каждого исхода не позже момента шага |
| `cross.match_venues(a, b)` | Чек-лист эквивалентности двух событий разных площадок (verified только при всех ok) |
| `cross.cross_venue_scan(...)` | Оба направления межплощадочного арбитража с глубиной, комиссиями, частичным заполнением и синхронностью кавычек |
| `cross.cross_venue_availability(conn)` | Наличие площадок в БД (только чтение); сейчас `polymarket=1921`, Kalshi нет → `available=False` |
| `kalshi_probe.probe_kalshi_public(fetch=...)` | Проверка официальных публичных endpoints Kalshi без ключа/обходов; классификация `ok` / `geo_blocked` / `moved` / `challenge` / `network_error`; результат 2026-12-24 — `public_api_unreachable` |

Межплощадочный модуль (`src/predix/research/arbitrage/cross.py`) работает отдельно
и не меняет общие модули. Для реального этапа нужны данные Kalshi в БД; статус
`RULES_VERIFIED` должен приходить из подтверждённого источника, не выставляться
кодом и не подменяться вручную в расчёте.

## Не блокировать

- Сравнивать стоимостные разницы с выплатой только при `result["confirmed"] is True`.
- Не записывать в базу, не менять соседние модули.
- Не смешивать дампы демо и реальных данных в отчёте.
