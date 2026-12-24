# Аудит бумажного журнала

- Источник: `C:\Users\zver\Desktop\Проекты\Predix weather\data\predix.db`
- Режим: read-only
- Время: 2026-12-24T17:36:50Z
- Вердикт: **REVIEW**
- Проверок: 29 пройдено, 0 сбоев, 1 предупреждений, 1 неизвестных

## Цепочка

- Событие: `polymarket:1600771` — highest-temperature-in-nyc-on-december-24-2026
- Станция: KLGA; закрыто: 0; исходов: 11
- Профиль правил: `klga_daily_max` v1 — **RULES_PARSED**
- Решений: 1; заявок: 1; уровней заполнения: 6; проводок: 2

## Выбранная заявка

- order_id: `ord-856cf7138cdf`; decision_id: `polymarket:1600771|edge_ensemble_v1|2026-12-23T06:45:32Z`
- диапазон: `7980105` (60°F to 61°F), сторона: YES
- исполненный/запрошенный: 100/100 (FILLED)
- стоимость: $7.94395; комиссия: $0.073096; полная: $8.017046; VWAP: $0.0794395
- EV: $31.6523754876033070000; edge: 0.32469421487603306; худший убыток: $8.017046
- баланс ledger после: $491.982954; открытый риск: $8.017046

## Проверки

| ID | Проверка | Статус | Ожидание | Факт |
|---|---|---|---|---|
| `chain.decision` | Решение существует | ✅ pass | polymarket:1600771|edge_ensemble_v1|2026-12-23T06:45:32Z | polymarket:1600771|edge_ensemble_v1|2026-12-23T06:45:32Z |
| `chain.order` | Заявка существует и связана с решением | ✅ pass | ord-856cf7138cdf | ord-856cf7138cdf |
| `fills.present` | Заполненные уровни | ✅ pass | 6 уровней | 6 уровней |
| `fills.sum` | Сумма уровней = filled | ✅ pass | 100 | 100.00 |
| `fills.price_order` | Цены уровней неубывающи (от лучшей ask) | ✅ pass | неубывание | 0.072, 0.073, 0.075, 0.085, 0.086, 0.087 |
| `recompute.cost` | Стоимость = Σ price×size | ✅ pass | 7.94395 | 7.94395 |
| `recompute.fee` | Комиссия = Σ taker_fee(size, price, rate) | ✅ pass | 0.073096 | 0.073096 |
| `recompute.total` | Полная стоимость = стоимость + комиссия | ✅ pass | 8.017046 | 8.017046 |
| `recompute.vwap` | VWAP = стоимость / filled | ✅ pass | 0.0794395 | 0.0794395 |
| `order.payload_consistency` | Заявка в payload совпадает с БД | ✅ pass | 7.94395 | 7.94395 |
| `recompute.ev` | EV = filled × prob − полная стоимость | ✅ pass | 31.6523754876033070000 | 31.65237548760330700 |
| `recompute.worst_loss` | Худший убыток = полная стоимость | ✅ pass | 8.017046 | 8.017046 |
| `recompute.edge` | Edge = prob − лучшая ask | ✅ pass | 0.32469421487603306 | 0.32469421487603307 |
| `probabilities.valid` | Вероятности в [0,1], сумма ≈ 1 | ✅ pass | sum=1.0 | 1.00000000000000002 |
| `ledger.deposit` | Виртуальный депозит | ✅ pass | 500.0 | 500.0 |
| `ledger.chain` | Каждый баланс = предыдущий + сумма | ✅ pass | 491.982954 | 491.982954 |
| `ledger.duplicates` | Один BUY на заявку (нет двойных списаний) | ✅ pass | 1 BUY | 1 |
| `ledger.sum_equals_balance` | Сумма проводок = баланс | ✅ pass | 491.982954 | 491.982954 |
| `order.fill_status` | Статус FILLED ⇔ filled == requested | ✅ pass | FILLED | filled=100, requested=100 |
| `fills.payload_match` | Уровни в БД совпадают с payload | ✅ pass | 6 уровней | 6 уровней |
| `risk.event_limit` | Полная стоимость ≤ лимита события | ✅ pass | 10.00 | 8.017046 |
| `settlement.state` | Состояние расчёта | ✅ pass | PENDING | PENDING |
| `risk.open_exposure` | Открытый риск (без расчёта) | ✅ pass | worst_loss | 8.017046 |
| `config.min_ev` | min_ev CLI vs config go_no_go | ✅ pass | 5.0 | 5.0 |
| `risk.max_drawdown` | max_drawdown (лимит просадки банка) применяется и соблюдается | ✅ pass | ≤ $75.00 | $8.017046 |
| `config.risk_path` | risk_config по умолчанию | ✅ pass | configs/go_no_go.yaml | C:\Users\zver\Desktop\Проекты\Predix weather\configs\go_no_go.yaml |
| `config.eval_gates` | Критерии качества/издержки не действуют на одну заявку | ❔ unknown | не применяются | — |
| `rules.verification` | Правила верифицированы | ⚠️ warn | RULES_VERIFIED | RULES_PARSED |
| `freshness.snapshot` | Свежесть снимка стакана | ✅ pass | <= 2.0 ч | 0.01 ч |
| `decisions.unique` | Уникальность решений | ✅ pass | без дублей | 1 |
| `order_ids.unique` | Уникальность order_id | ✅ pass | без дублей | 1 |

## Неизвестные значения и пробелы

- eval gates (brier/haircut): применяются только к итоговой оценке, не к одной заявке
- rules: режим проверки правил не сохранён в payload решения (режим неизвестен)
- settlement: событие не рассчитано — выплата неизвестна (PENDING)

## go_no_go vs CLI по умолчанию

- min_ev_usd_per_order (конфиг): **5.0**; CLI default: **5.0**
- max_loss_per_event: **2%** банка → лимит **$10.00**
- max_drawdown_pct_of_bankroll: **15%** → лимит **$75.00** (применяется в paper.py)
- min_brier_improvement_vs_market: **0.02** (гейт оценки)
- cost_haircut_per_share: **0.01** (не применяется в коде)
- version/fixed_at: 1 / 2026-12-23

## Расчёт и выплаты

- Статус расчёта: **PENDING**; winner: —
- Выплата: $—; PnL: $—
- order_settlements: нет строки

Ключевые факты: БД открывается только для чтения; числовые значения пересчитаны независимо; лимиты risk-конфига применяются как наблюдение — аудит не меняет данные.
