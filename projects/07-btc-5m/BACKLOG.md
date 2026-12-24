[Описание и архитектура](README.md) · [Карта проектов](../README.md)

# BTC 5m · короткие интервалы — план работы

## Ближайшие задачи

- [x] Проверить доступность источника из контракта и синхронизацию часов.
- [x] Записать несколько последовательных интервалов без заявок.
- [x] Воспроизвести случаи равенства цен, дублей и потери связи.
- [x] Измерить задержку и только затем выбрать частоту решения.

## Открытый вопрос

Стоит ли хранить весь поток или достаточно снимков с журналом изменений?

## Мои идеи

Сюда можно писать свободно. Для начала достаточно одной строки.

- …

## Решения и результаты

### 2026-12-24 — Раунд 3: альтернативные точки Chainlink, Data Streams API

- Проверено: сеть работает (gamma-api 200), но data.chain.link/streams/btc-usd, /api/streams, /api/streams/btc-usd, /latest, /streams/btc-usd.json, /api/feeds/btc-usd и webfetch → HTTP 429. `api.dataengine.chain.link/api/v1/reports/latest` и testnet → HTTP 400 (нужен `UserId`/HMAC-аутентификация). Публичная `/api/v1/discovery?base_asset=BTC&quote_asset=USD` → HTTP 200: `BTC/USD-Streams-CexPrice`, feedId `0x00039d9e45394f473ab1f050a1b963e6b05351e52d71e507509ada0c95ed75b8`, status live. Ключей Chainlink в окружении/конфигах нет.
- Тик-ряд не записан; `--analyze` на реальных данных не запускался; сверка — прежняя 5/5 по 5 окнам gamma-api. Для контроля gamma-api доступен: последнее завершившееся окно 2026-12-24 17:30–17:35 UTC (`btc-updown-5m-1798133400`) — priceToBeat 49680.55820484797, finalPrice 49598.08204098485, Down; тиковой истории в gamma-api нет.
- Тесты без изменений: 56 зелёных.
- Изменения: reports/research/btc5m/README.md, projects/07-btc-5m/STATUS.md, BACKLOG.md

### 2026-12-24 — Сборщик потока, метрики задержки/частоты, повторная проверка Chainlink

- Проверено: поток Chainlink BTC/USD (data.chain.link/streams/btc-usd, а также /api/streams/btc-usd) 2026-12-24 снова вернул HTTP 429 — и одиночный запрос, и опрос 3с с шагом 1с. Тик-ряд за окна не записан; `data/btc5m/messages.jsonl` не создан (выдуманные данные не пишутся).
- Сделано: `src/predix/research/btc5m/collector.py` (collect/poll_collect, parse_stream_payload, JSONL + meta), `src/predix/research/btc5m/latency.py` (lag_stats, tick_interval_stats, analyze_messages), CLI `--collect` и `--analyze`; `__main__.py` переписан в корректной UTF-8 (устранён mojibake).
- Тесты: 56 зелёных (39 прежних + 8 задержки/частоты + 9 сборщика), фикстуры помечены SYNTHETIC. `--analyze` проверен на временном синтетическом файле: p95 2.42с → `decision_at = end + 3с`; пакетный режим помечается как «тиковая задержка не измерена».
- Частота решения без изменений: 1 окончательное решение за окно на границе; после сбора потиковых времён — сдвиг на `ceil(p95)`.
- Изменения: src/predix/research/btc5m/collector.py, latency.py, __main__.py, tests/research/btc5m/test_collector.py, test_latency.py, data/btc5m/README.md, reports/research/btc5m/README.md, projects/07-btc-5m/STATUS.md, BACKLOG.md

### 2026-12-24 — Официальная сверка + протокол измерения задержки

- Проверено: 5 последовательных интервалов 2026-04-25 13:00–13:25 UTC (без заявок) по данным gamma-api.polymarket.com: официально Up/Up/Up/Down/Up; границы finalPrice[N] == priceToBeat[N+1] во всех 4 границах; 5/5 совпали с официальным исходом по профилю `end >= start`.
- Измерено: задержка закрытия 22с (мин), 22с (медиана), 29.2с (среднее), 54с (макс). Тик-уровневая задержка недоступна: поток Chainlink (data.chain.link) вернул HTTP 429.
- Выбрано: 1 решение за окно на границе (как `decision_at` по умолчанию); предварительные решения внутри окна — только как рабочие.
- Синхронизация часов: вычисленные границы совпадают с официальными startTime/endDate/eventStartTime контракта до секунды.
- Сверка доступна командой: `.\.venv\Scripts\python.exe -m predix.research.btc5m --verify`
- Изменения: src/predix/research/btc5m/official.py, src/predix/research/btc5m/__main__.py (--verify), tests/research/btc5m/test_official.py, reports/research/btc5m/README.md, projects/07-btc-5m/STATUS.md

### 2026-12-24 — Воспроизведение интервала BTC 5m (проигрыватель)

- Проверено: равенство цен, граница двух интервалов, позднее сообщение (исключено), дубликат, out-of-order, разрыв на границе → `not_determined`, повтор даёт тот же исход, сверка с официальным исходом. 32 теста зелёные.
- Отчёт: reports/research/btc5m/README.md
- Заметки: демо — синтетические данные; реальные тики Chainlink не были доступны, поток позднее проверить до сбора записей.
- Изменения: src/predix/research/btc5m/, tests/research/btc5m/, reports/research/btc5m/, projects/07-btc-5m/STATUS.md

