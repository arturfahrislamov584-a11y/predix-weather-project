# Market Pulse — минимальное изменение для интеграции

Модуль не меняет рабочие задания, CLI, миграции, планировщик или сайт. Он запускается отдельно как исследовательский шаг.

## Интерфейс (текущий, локальный запуск)

```bash
# демонстрация (синтетические данные, явно помечены)
.\.venv\Scripts\python.exe -m predix.research.pulse

# реальный прогон — чтение SQLite (mode=ro), без записи
.\.venv\Scripts\python.exe -m predix.research.pulse --db data/predix.db
.\.venv\Scripts\python.exe -m predix.research.pulse --db data/predix.db --event polymarket:1600771 --outcome 7980106
.\.venv\Scripts\python.exe -m predix.research.pulse --db data/predix.db --event polymarket:1600784 --outcome 7980186

# обзор рынков (все события/исходы, только чтение)
.\.venv\Scripts\python.exe -m predix.research.pulse.scan --db data/predix.db --threshold-pp 10 --out reports/research/pulse/market-scan.json

# контроль между событиями/датами + чувствительность к размеру и типу ордера
.\.venv\Scripts\python.exe -m predix.research.pulse.controls --db data/predix.db --compare-order-types --compare-entry-at --out reports/research/pulse/cross-event-control.json
.\.venv\Scripts\python.exe -m predix.research.pulse.controls --db data/predix.db --same-station --no-sensitivity --out reports/research/pulse/cross-event-control-same-station.json
.\.venv\Scripts\python.exe -m predix.research.pulse.controls --db data/predix.db --all-markets --out reports/research/pulse/cross-event-control-all.json
.\.venv\Scripts\python.exe -m predix.research.pulse.controls --db data/predix.db --all-markets --same-station --out reports/research/pulse/cross-event-control-all-same-station.json
```

Параметры: `--threshold-pp` (по умолчанию 10,0), `--window-minutes` (15), `--merge-gap-minutes` (15), `--max-gap-minutes` (15), `--horizons` (15,30), `--horizon-max-age-minutes` (15), `--entry-notional-usd` (20,0), `--order-type market|limit`, `--entry-at detection|start`, `--queue-ahead` (0,0), `--no-execution`, `--from`, `--to`, `--out` (по умолчанию `reports/research/pulse`).

Файлы вывода: `feed.csv` / `demo-feed.csv` (лента: направление, время обнаружения, спред, глубина, издержки входа/выхода, результат +15/+30 мин с честными причинами, контрольные медианы, букалик ликвидности/срока, колонки модели исполнения `exec_15_*` / `exec_30_*`), `summary.json` / `demo-summary.json` (итог: счётчики, покрытие двусторонних котировок на +15/+30, сегментации по направлению/ликвидности/сроку, проблемы ряда, блок `execution` с результатами по эпизодам и типом ордера), `market-scan.json` (обзор рынков), `cross-event-control.json` / `cross-event-control-all.json` (контроль между событиями/датами, процентили, вердикт, таблицы чувствительности).

Выходные возможности (все — локальная запускаемая версия):
- детектор скачков с порогом и окном как параметрами;
- объединение повторов одного всплеска (одно направление, ≤ merge_gap_minutes);
- время обнаружения фиксируется до просмотра будущих снимков;
- покрытие двусторонних котировок на +15/+30 минут (доля слотов с доступным окном);
- сегментация эпизодов: направление × ликвидность (low/mid/high по глубине) × срок до расчёта (<1ч / 1–4ч / 4–12ч / ≥12ч);
- иллюстративные издержки: вход (половина ширины спреда в момент обнаружения) и выход (половина ширины спреда в горизонте), net = Δmid − (вход + выход);
- контрольные окна того же события (другие исходы, тот же локальный час) для сравнения эпизодов с baseline;
- модель исполнения (`execution.py`): рыночный ордер (taker) по записанной книге снимка (вход — на обнаружении по направлению эпизода, выход — на горизонте при статусе `ok`), обход уровней `bids_json`/`asks_json`, ограничение `entry_notional_usd`, `partial` при нехватке глубины, taker-комиссия `fee_rate` из `outcomes`, проскальзывание avg vs лучшая котировка, `gross_pp` / `net_pp` / `net_pnl_usd`; без книги/горизонта — статусы `no_book` / `stale` / `gap_spanned` / `no_snapshot` без выдуманных цен;
- обзор рынков (`scan.py`): проход по всем событиям/исходам БД при заданном пороге/окне (только чтение);
- контроль между событиями/датами (`controls.py`): окна других событий с тем же локальным часом, распределение Δ/net контроля, процентиль net эпизода, доля пар выше медианы и явный вердикт (`stable_advantage` / `no_stable_advantage` / `insufficient_data`); режимы одного рынка и `--all-markets`; `--same-station`, `--no-hour-filter`; срезы по станции и дате события в `--all-markets`;
- альтернативный момент входа (`--entry-at detection|start`, `--compare-entry-at`): вход на детекции или на снимке старта всплеска (ретроспективно) для market и limit-моделей; выход — горизонты +15/+30 от детекции;
- лимитный ордер с моделью очереди (`execution.execute_episode_limit`): пассивный лимит на лучшей котировке детекции, заливка по сделкам `market_trades` (пассивный buy — тейкерские SELL по цене ≤ L, пассивный sell — тейкерские BUY по цене ≥ L), вычет `queue_ahead_shares`, мейкер-комиссия 0 при `fee_taker_only=1`, выход рыночный; статус `no_fill` без выдуманных цен;
- чувствительность исполнения (`controls.sensitivity_table`): таблицы по `entry_notional_usd` (10/20/50/100/200) и по типу ордера (market vs limit).

## Что нужно для полноценной интеграции (ожидаемый минимум)

1. Новый подкоманды CLI (например `predix pulse`) или отдельный скрипт, который вызывает `python -m predix.research.pulse --db data/predix.db` с параметрами из конфига.
2. Конфигурация порогов в `configs/` — не захардкодить; это можно сделать в `configs/shadow.yaml` или отдельном `configs/pulse.yaml`.
3. Планировщик (не трогая существующий): периодический запуск на свежих данных, без записи ни в job_runs, ни в market_snapshots.
4. Расположение ленты — `reports/research/pulse/` — не трогая существующий мониторинг.

До этого — модуль запускается отдельно и ничего не пишет в общие таблицы.

## Границы

- Без реальной торговли.
- Без внешних API и ключевых путей.
- Не менять `registry.py`/`cli.py`/`migrations/`/`site/` без отдельного решения.
- Код: `src/predix/research/pulse/` (всё новое), тесты: `tests/research/pulse/`, отчёты: `reports/research/pulse/`.
