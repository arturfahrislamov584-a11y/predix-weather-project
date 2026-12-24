# data/btc5m — записанные тики Chainlink BTC/USD

Состояние на 2026-12-24: **тиковых данных нет**.

Проверка потока [data.chain.link/streams/btc-usd](https://data.chain.link/streams/btc-usd)
24.12.2026 вернула HTTP 429 (Too Many Requests) — и одиночный запрос, и опрос
в течение 3 с (шаг 1 с). Сборщик не записывает выдуманные данные, поэтому
`messages.jsonl` здесь не создан.

## Как записать реальный поток, когда он станет доступен

Один запрос (пакетное время получения, тиковая задержка не измеряется):

```
.\.venv\Scripts\python.exe -m predix.research.btc5m --collect --out data/btc5m/messages.jsonl
```

Опрос с потиковым временем получения (задержка измеряется с точностью до шага опроса):

```
.\.venv\Scripts\python.exe -m predix.research.btc5m --collect --duration-seconds 300 --poll-seconds 5 --out data/btc5m/messages.jsonl
```

Рядом создаётся `messages.meta.json` с режимом времени получения
(`collection_time` или `poll_observed`), URL и числом тиков.

## Проверка записанного файла

```
.\.venv\Scripts\python.exe -m predix.research.btc5m --analyze data/btc5m/messages.jsonl
.\.venv\Scripts\python.exe -m predix.research.btc5m --input data/btc5m/messages.jsonl --interval <ISO-старт-окна> --official <up|down>
```

Формат JSONL: `message_id, source, source_ts, received_at, price`
(`source = chainlink_btc_usd`, цена строкой, времена ISO 8601 UTC).
