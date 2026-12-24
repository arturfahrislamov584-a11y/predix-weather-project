# BTC 5m · статус

Дата: 2026-12-24 (Asia/Yekaterinburg)

## Что работает

- Локальный проигрыватель записанных сообщений контракта BTC Up/Down 5m по порядку получения:
  - `src/predix/research/btc5m/profile.py` — профиль контракта (границы 5 минут UTC, правило `end >= start → up`, источник Chainlink BTC/USD);
  - `src/predix/research/btc5m/messages.py` — сообщения (идентификатор, источник, `source_ts`, `received_at`, цена Decimal без потери точности), CSV/JSONL вход;
  - `src/predix/research/btc5m/player.py` — воспроизведение окна: стартовая/финальная цена, решение, завершение, дубликаты, конфликты, out-of-order, поздние тики, разрывы, статус `not_determined` на границе;
  - `src/predix/research/btc5m/demo.py` — синтетические данные (маркер SYNTHETIC);
  - `src/predix/research/btc5m/official.py` — 5 последовательных окон 2026-04-25 13:00–13:25 UTC с официальными полями (priceToBeat/finalPrice/исход/закрытие) по gamma-api.polymarket.com;
  - `src/predix/research/btc5m/collector.py` — сборщик потока: `collect` (один запрос) и `poll_collect` (опрос с потиковым временем получения), разбор JSON ответа, запись JSONL + `*.meta.json`; при HTTP 429/сети файл не пишется, выдуманные данные не создаются;
  - `src/predix/research/btc5m/latency.py` — задержка `source_ts → received_at` (min/median/mean/p95/max, отрицательные), интервалы тиков, рекомендация частоты решения;
  - `src/predix/research/btc5m/__main__.py` — CLI (переписан в корректной UTF-8): без аргументов — демо; `--input` + `--interval` — реальный поток; `--verify` — официальная сверка; `--collect` — запрос/опрос потока; `--analyze <файл>` — задержка и частота.
- Отчёт: `reports/research/btc5m/README.md`
- `data/btc5m/README.md` — инструкция; тиковых данных нет (поток 429).

## Проверки

- `pytest tests/research/btc5m -q` — 56 тестов, все зелёные: проигрыватель (32) + официальная сверка (7) + задержка/частота (8) + сборщик (9).
- `python -m predix.research.btc5m` — демо на 4 синтетических окнах (чистый случай, граница, равенство, разрыв).
- `python -m predix.research.btc5m --verify` — 5 окон, официально Up/Up/Up/Down/Up, 5/5 совпали с проигрывателем; границы совпадают; задержка закрытия 22–54с.
- `--input` + `--interval` на примере CSV — работает; без `--interval` — содержательная диагностика без проигрывания.
- `--json` — JSON-вывод деталей.
- `--collect` 2026-12-24 (раунд 2): data.chain.link/streams/btc-usd → HTTP 429 (одиночный запрос и опрос 3с, шаг 1с), файл не создан, код выхода 1.
- Повторная проверка 2026-12-24 (раунд 3): сеть доступна (gamma-api 200), но все точки data.chain.link → HTTP 429 (страница, /api/streams, /api/streams/btc-usd, /latest, /streams/btc-usd.json, /api/feeds/btc-usd, webfetch). `api.dataengine.chain.link` и testnet: `/api/v1/reports/latest` → HTTP 400 (нужен заголовок `UserId`, HMAC-аутентификация); публичная `/api/v1/discovery` → HTTP 200, поток live: `BTC/USD-Streams-CexPrice`, feedId `0x00039d9e45394f473ab1f050a1b963e6b05351e52d71e507509ada0c95ed75b8`. Ключей/конфигов Chainlink в окружении нет (`CHAINLINK_*` не заданы). Тик-ряд не записан, `--analyze` на реальных данных не запускался.
- Официальные поля gamma-api доступны для свежих окон (проверено окно 2026-12-24 17:30–17:35 UTC, `btc-updown-5m-1798133400`: priceToBeat 49680.55820484797 → finalPrice 49598.08204098485, Down), тиковой истории там нет.
- `--analyze` проверен на временном синтетическом файле (вне репозитория, SYNTHETIC): задержки 1.2/1.7/2.5с → p95 2.42с, интервалы 5.0с, рекомендация `end + 3с`; пакетный режим (`collection_time`) честно помечается как «задержка не измерена».

## Ограничения

- **Тиковые ряды Chainlink недоступны**: data.chain.link 2026-12-24 (раунды 2 и 3) возвращает HTTP 429 на все публичные пути; Data Streams REST API требует HMAC-ключей (reports → 400 без `UserId`), Discovery без аутентификации отвечает 200 и подтверждает live-поток (feedId известен), но цен не содержит. Тик-ряд за 1–2 окна не записан; тик-уровневая задержка (source_ts → received_at) не измерена.
- Официальные значения (priceToBeat/finalPrice/исход) сверены через gamma-api.polymarket.com — это подтверждено; тиковая история не восстановлена.
- Формат живого ответа потока не проверен (429): `parse_stream_payload` терпим к вариантам, проверен только на синтетических фикстурах.
- Пакетный `collect` ставит одно `received_at` на пакет — тиковую задержку не измеряет; для этого нужен `--collect --duration-seconds ...` (опрос) с точностью до шага `--poll-seconds`.
- Демо выдумано (маркер SYNTHETIC) — проверяет логику проигрывателя, не реальная история.
- Профиль задан вручную из записанных правил; не парсится с страницы.

## Следующий конкретный шаг

1. Разблокировать доступ к потоку: либо дождаться снятия HTTP 429 на data.chain.link, либо получить ключи Chainlink Data Streams (self-serve на app.chain.link) и скачивать отчёты через `api.dataengine.chain.link/api/v1/reports/page` с feedId `0x00039d9e45394f473ab1f050a1b963e6b05351e52d71e507509ada0c95ed75b8` (нужен источник `source_ts` из полей report; `received_at` — момент запроса, для потиковой задержки нужен живой опрос/websocket).
2. После доступа: записать 1–2 завершившихся окна `--collect --duration-seconds 600 --poll-seconds 2 --out data/btc5m/messages.jsonl`, прогнать `--analyze` (задержка source_ts → received_at, интервалы тиков, `decision_at = end + ceil(p95)`), затем `--input data/btc5m/messages.jsonl --interval <старт окна> --official <исход>` и сверить с официальным исходом.
3. Подтвердить фактические ключи живого JSON и при необходимости поправить `parse_stream_payload`.
