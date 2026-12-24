# Paper · симулятор и риск — статус

Дата: 2026-12-24

## Что работает

Независимый аудит бумажного журнала (`src/predix/research/paper_audit/`):

- Открытие базы read-only (SQLite URI `mode=ro`), запись только отчётов.
- Проверка цепочки решения → заявки → fills → ledger → order_settlements на одной
  цепочке реальной БД (`polymarket:1600771`, ord-856cf7138cdf) и в демо-режиме.
- Пересчёт денег через Decimal: fills, стоимость, комиссия (taker_fee), полная цена,
  VWAP, EV, edge, баланс ledger, лимит события из go_no_go.
- Проверка порядка уровней `fills.price_order` — цены заполнений неубывающие
  (на реальной заявке: 0.072, 0.073, 0.075, 0.085, 0.086, 0.087 — pass).
- Сверка CLI-дефолтов (`--min-ev`, `--bankroll`, `--size`) с `configs/go_no_go.yaml`.
- Отчёты: `reports/research/paper_audit/report.md` (генерируется при запуске) и
  `reports/research/paper_audit/README.md` (итог).
- Интеграция в общий CLI описана в `projects/08-paper/INTEGRATION.md` (команда
  `paper-audit` в общий CLI не добавлялась).

## Сделано 2026-12-24 (второй шаг)

- Событие `polymarket:1600771` проверено read-only: `events.closed=0`,
  `settlements` пуст, `order_settlements` пуст → расчёт не появился, reconcile
  **не запускался** (база не изменяется).

## Раунд 3 — повторная проверка события (2026-12-24 17:36 UTC / 22:36 Екатеринбург)

- `polymarket:1600771` по-прежнему не рассчитано: `events.closed=0`,
  `closed_time=NULL`, `updated_at=2026-12-23T06:24:22Z`; строка `settlements`
  отсутствует; `order_settlements` пуст; победителей в `outcomes.winner` нет;
  ledger без изменений (DEPOSIT 500, BUY −8.017046, баланс 491.982954).
- Причина: событие — highest temperature in NYC on 2026-12-24 (KLGA); его
  `end_at = 2026-12-24T12:00:00Z` уже прошёл, но официальный итог дня и
  резолюция Polymarket ещё не опубликованы в БД. Reconcile не запускался.
- Аудит перегенерирован: 29 pass / 0 fail / 1 warn / 1 unknown, verdict REVIEW
  (settlement PENDING — открытый риск $8.017046, выплата неизвестна).
- Сроки: ожидать появления `settlements` после публикации итога за 24.12 по
  Нью-Йорку (обычно после полуночи местного времени 25.12 / утром 25.12 по Нью-Йорку);
  следующий повтор проверки + reconcile — **2026-12-25 после 12:00 UTC** (вечер
  25.12 по Екатеринбургу), затем повторить аудит.
- CLI (`src/predix/cli.py`, команда `decide`): `--min-ev` по умолчанию **5.0**
  (как `edge.min_ev_usd_per_order`), добавлен явный флаг `--risk-config`
  (по умолчанию `configs/go_no_go.yaml` от корня репозитория, не от cwd; проверка
  существования файла).
- `src/predix/execution/paper.py`: путь к go_no_go.yaml разрешается от корня
  репозитория (при другом cwd лимиты не отключаются молча); реализован учёт
  `max_drawdown_pct_of_bankroll` 15% от банка ($75.00 при банке 500): текущая
  просадка (пик ledger − остаток) + худший убыток новой заявки ≤ лимита, иначе
  NO_TRADE с причиной `MAX_DRAWDOWN_EXCEEDED`.
- Аудит: `CLI_DEFAULTS.min_ev = 5.0`; новая проверка `risk.max_drawdown`
  (просадка $8.017046 ≤ $75.00 — pass); `config.min_ev` — pass (5.0 = 5.0).

## Проверки (2026-12-24)

- 16 тестов `tests/research/paper_audit/test_paper_audit.py` — **пройдены**
  (+5: дефолты CLI decide, блокировка заявки просадкой 80 при лимите 75,
  прохождение при просадке 10, независимость risk_config от cwd, проверка
  `risk.max_drawdown` в аудите).
- Смежные: `tests/unit/test_simulator_v2.py` и `tests/integration/test_cli.py` — пройдены.
- Аудит реальной БД: 29 pass / 0 fail / 1 warn / 1 unknown, verdict REVIEW.
- Демо-цепочка (`--demo`): 29 pass / 0 fail / 1 warn / 1 unknown, REVIEW (синтетика).
- Повтор после сбоя, двойная проводка, DISPUTED, непроверенные правила,
  рассчитанный итог RESOLVED — на временных базах.

## Ограничения

- Аудит не модифицирует базу; вывод только в отчёты.
- Одна цепочка из реальной БД (1 решение / 1 заявка / 0 расчётов); исторические
  решения не проверялись.
- Событие `polymarket:1600771` не рассчитано (closed=0, end_at 2026-12-24T12:00:00Z);
  выплата неизвестна (PENDING).
- Очереди гейтов go_no_go (brier improvement, haircut) не действуют на одну заявку.
- max_drawdown считается от номинального банка (500 → $75), просадка — по
  `ledger.balance_after` (пик − остаток).
- Payload `polymarket:1600771|edge_ensemble_v1|2026-12-23T06:45:32Z` не содержит
  `forecast.verified_rules_required` — режим проверки правил неизвестен.

## Следующий конкретный шаг

1. Дождаться появления строки `settlements` (RESOLVED) для `polymarket:1600771`,
   выполнить `.\.venv\Scripts\python.exe -m predix reconcile` и повторить аудит —
   проверить выплату (`SETTLEMENT` в ledger) и строку `order_settlements`.
2. При необходимости — перенести команду `paper-audit` в общий CLI по
   `projects/08-paper/INTEGRATION.md`.
