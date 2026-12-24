# Аудит бумажного журнала (08 «Paper»)

Дата проведения: 2026-12-24 (четверг).
Источник: `data/predix.db` (read-only, SQLite URI `mode=ro`) + `configs/go_no_go.yaml`.
Порядок записи «решение → заявка → fills → ledger → order_settlements» проверен на одной
цепочке: `polymarket:1600771` (highest-temperature-in-nyc-on-december-24-2026), стратегия
`edge_ensemble_v1`, решение 2026-12-23T06:45:32Z.

## Результат

**Вердикт: REVIEW** — 29 проверок пройдено, 0 сбоев, 1 предупреждение, 1 неизвестный случай.

Числовые значения пересчитаны независимо через Decimal и совпали с записанными:

| Метрика | Записано | Пересчитано | Статус |
|---|---|---|---|
| filled | 100 | 100.00 | ✅ |
| стоимость | 7.94395 | 7.94395 | ✅ |
| комиссия | 0.073096 | 0.073096 | ✅ |
| полная | 8.017046 | 8.017046 | ✅ |
| VWAP | 0.0794395 | 0.0794395 | ✅ |
| EV | 31.6523754876033070000 | 31.65237548760330700 | ✅ |
| edge | 0.32469421487603306 | 0.32469421487603307 | ✅ |
| баланс ledger | 491.982954 | 491.982954 | ✅ |

Заявка `ord-856cf7138cdf` (YES, диапазон 60°F–61°F, 7980105): FILLED, 100/100 шт.
Баланс ledger = сумма DEPOSIT (500) + BUY (−8.017046) = 491.982954.

## Исправления от 2026-12-24

1. **CLI `decide` (`src/predix/cli.py`)**: `--min-ev` по умолчанию **5.0**
   (было 0.50, т.е. в 10 раз ниже `edge.min_ev_usd_per_order` в go_no_go.yaml);
   добавлен явный флаг `--risk-config` с путём `configs/go_no_go.yaml` **от корня
   репозитория** (не от cwd) и проверкой существования файла.
2. **`src/predix/execution/paper.py`**: путь к риск-конфигу разрешается от корня
   репозитория (при `cwd` вне репозитория лимиты больше не отключаются молча);
   реализован учёт `max_drawdown_pct_of_bankroll` (15% от банка → лимит $75.00):
   текущая просадка (пик ledger − остаток) + худший убыток новой заявки не должны
   превышать лимит; иначе — NO_TRADE, причина `MAX_DRAWDOWN_EXCEEDED`.
3. **Аудит (`src/predix/research/paper_audit/checks.py`)**: `CLI_DEFAULTS.min_ev = 5.0`;
   проверка `risk.max_drawdown` считает фактическую просадку по ledger и сверяет с
   лимитом 15% (`pass`: $8.017046 ≤ $75.00); в отчёте CLI-дефолт и конфиг совпадают.

## Найденные несоответствия и неизвестные значения

1. **Профиль правил `klga_daily_max` v1 имеет статус RULES_PARSED**, а не RULES_VERIFIED.
   Решение записано как PAPER_ORDER. payload не содержит `forecast.verified_rules_required` —
   режим проверки (обычный vs исследовательский) неизвестен.
2. **Проверка EV/brier-гейты** (`min_brier_improvement_vs_market` 0.02,
   `cost_haircut_per_share` 0.01) не действуют на одну заявку — они только для итоговой оценки.
3. **Событие не рассчитано** (нет строки в `settlements`, `events.closed=0`, конец события
   2026-12-24T12:00:00Z): выплата неизвестна, открытый риск $8.017046, нет order_settlements.
   reconcile не запускался — расчёта нет, база остаётся в режиме чтения.

Исправлено ранее (в этом же прогоне — ✅ pass): min_ev CLI = конфиг (5.0);
`max_drawdown` применяется; risk_config — явный флаг/путь от корня репозитория.

## Проверки, прошедшие на временных базах

- **Повтор после сбоя** (`test_retry_after_crash_single_buy`): решение → delete → повтор →
  один BUY в ledger, один order, тот же order_id.
- **Двойная проводка** (`test_duplicate_buy_entry_flagged`): ручная вставка второго BUY →
  аудит ловит `ledger.duplicates` (fail).
- **Частичное исполнение** (`test_partial_fill_audit`, демо `test_demo_chain_partial_fill`):
  filled=7 < requested=10 → PARTIAL, статус согласуется с filled.
- **Непроверенные правила** (`test_unverified_rules_research_mode_recorded_and_flagged`,
  `test_unverified_rules_block_normal_mode`): RULES_PARSED + исследовательский режим → WARN;
  RULES_PARSED + обычный режим → NO_TRADE (RULES_NOT_VERIFIED).
- **Спорный итог** (`test_disputed_outcome_no_payout`): DISPUTED → reconcile не начисляет выплату,
  нет SETTLEMENT в ledger, аудит помечает риск ручного разбора.
- **Рассчитанный итог** (`test_resolved_outcome_records_payout`): RESOLVED → reconcile
  начисляет SETTLEMENT в ledger = выплата, строка order_settlements (RESOLVED), аудит
  помечает состояние и выплату pass.
- **Порядок цен** (`fills.price_order`): цены заполнений неубывающие (0.072 → 0.087) — pass.
- **CLI-дефолты** (`test_cli_defaults_and_risk_config`, `test_cli_decide_defaults_match_go_no_go`):
  `--min-ev` = 5.0 = конфиг; `--risk-config` по умолчанию — абсолютный путь к
  `configs/go_no_go.yaml`.
- **max_drawdown** (`test_decide_drawdown_limit_blocks_order`,
  `test_decide_drawdown_within_limit_allows_order`, `test_audit_max_drawdown_check`):
  просадка 80 при лимите 75 → NO_TRADE (`MAX_DRAWDOWN_EXCEEDED`); просадка 10 → заявка
  проходит; аудит: pass при $8.017046 ≤ $75.00 и fail после синтетического убытка −80.
- **risk_config не зависит от cwd** (`test_decide_risk_config_resolves_from_repo_root`):
  из временного cwd без явного risk_config лимит 2% ($10) срабатывает (RISK_LIMIT_EXCEEDED).

## Ограничения

- Аудит не модифицирует базу: вывод только в отчёт, исправлений нет.
- Одна цепочка из реальной БД; исторические решения не проверялись.
- Демо-режим (`--demo`) строит синтетическую цепочку — не смешивается с реальными данными.
- Финальные гейты go_no_go (качество, выборка, риск портфеля) требуют оценки по периоду,
  а не по одной заявке.
- max_drawdown считается от номинального банка (`bankroll` из решения, 500 → $75),
  а не от текущего остатка; просадка — по `ledger.balance_after` (пик − остаток).
- reconcile не выполнялся: события расчёта в БД нет (read-only).

## Команды воспроизведения

```bash
# из корня репозитория
.\.venv\Scripts\python.exe -m pytest tests/research/paper_audit -q
.\.venv\Scripts\python.exe -m predix.research.paper_audit          # реал. БД, read-only
.\.venv\Scripts\python.exe -m predix.research.paper_audit --demo   # синтетика
.\.venv\Scripts\python.exe -m predix.research.paper_audit --stdout  # вывод в stdout
.\.venv\Scripts\python.exe -m predix.research.paper_audit --json   # JSON-отчёт
.\.venv\Scripts\python.exe -m predix.research.paper_audit --risk-config configs/go_no_go.yaml
```

Результат лежит в `reports/research/paper_audit/report.md` (сгенерированный отчёт).

## Источники

- `data/predix.db`: decisions (1), paper_orders (1), paper_fills (6), ledger (2),
  settlements (нет записи события), outcomes (11), market_snapshots, resolution_profiles.
- `configs/go_no_go.yaml`: version 1, fixed_at 2026-12-23.
- `src/predix/execution/paper.py`, `reconcile.py`, `valuation.py`, `costs.py` — правила пересчёта.
- `src/predix/cli.py` — параметры CLI по умолчанию (`--min-ev`, `--risk-config`).

## Следующий конкретный шаг

Повторная проверка 2026-12-24 17:36 UTC: `polymarket:1600771` всё ещё не рассчитано
(`closed=0`, `settlements` пуст, `order_settlements` пуст, `updated_at=2026-12-23T06:24:22Z`),
reconcile не запускался. Ожидаемые сроки: после публикации официального итога KLGA за
24.12 (после полуночи 25.12 по Нью-Йорку) — проверить базу повторно 2026-12-25 после
12:00 UTC; при появлении `settlements` (RESOLVED) выполнить
`.\.venv\Scripts\python.exe -m predix reconcile` и повторить аудит — проверить выплату
(`SETTLEMENT` в ledger) и строку `order_settlements`.
