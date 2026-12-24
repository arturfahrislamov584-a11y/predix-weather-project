[Все проекты](README.md) · [Задачи и идеи](BACKLOG.md) · [Статус](STATUS.md)

# Paper · интеграция аудита в общий CLI

Дата: 2026-12-24

## Что уже работает локально (без правок общего CLI)

Пакет `src/predix/research/paper_audit/` считает независимый аудит бумажного журнала
и запускается отдельно от общего CLI:

```bash
.\.venv\Scripts\python.exe -m predix.research.paper_audit                    # аудит data/predix.db (read-only)
.\.venv\Scripts\python.exe -m predix.research.paper_audit --demo             # синтетическая демо-цепочка
.\.venv\Scripts\python.exe -m predix.research.paper_audit --db PATH           # аудит указанной базы
.\.venv\Scripts\python.exe -m predix.research.paper_audit --risk-config PATH  # свой go_no_go.yaml
.\.venv\Scripts\python.exe -m predix.research.paper_audit --report PATH       # путь к markdown-отчёту
.\.venv\Scripts\python.exe -m predix.research.paper_audit --stdout            # отчёт в stdout вместо файла
.\.venv\Scripts\python.exe -m predix.research.paper_audit --json              # JSON-отчёт в stdout
```

Открытие базы — только чтение (SQLite URI `mode=ro`); база не изменяется. Запись —
только markdown/JSON-отчёт (по умолчанию `reports/research/paper_audit/report.md`).

## Минимальное изменение общего CLI

Общий CLI (`src/predix/cli.py`) использует click-группу `main` (`@main.command(...)`).
Интеграция — одна новая команда `paper-audit` в этой группе, рядом с `decide` и
`reconcile`.

Предлагаемая форма (~25 строк, в `src/predix/cli.py`, после `reconcile`):

```python
@main.command("paper-audit")
@click.option("--db", "db_path", type=click.Path(path_type=Path), default=None,
              help="Путь к SQLite-базе (по умолчанию data/predix.db); открывается только на чтение.")
@click.option("--risk-config", "risk_config", type=click.Path(path_type=Path), default=None,
              help="Путь к configs/go_no_go.yaml.")
@click.option("--report", "report_path", type=click.Path(path_type=Path), default=None,
              help="Путь markdown-отчёта (по умолчанию reports/research/paper_audit/report.md).")
@click.option("--demo", is_flag=True,
              help="Собрать синтетическую демо-цепочку вместо реальной базы.")
@click.option("--stdout", "to_stdout", is_flag=True,
              help="Печатать отчёт в stdout вместо записи файла.")
@click.option("--json", "as_json", is_flag=True, help="Печатать JSON-отчёт.")
def paper_audit(db_path, risk_config, report_path, demo, to_stdout, as_json) -> None:
    """Независимый аудит бумажного журнала (read-only)."""
    from .research.paper_audit.__main__ import main as audit_main
    argv = []
    if db_path is not None:
        argv += ["--db", str(db_path)]
    if risk_config is not None:
        argv += ["--risk-config", str(risk_config)]
    if report_path is not None:
        argv += ["--report", str(report_path)]
    if demo:
        argv.append("--demo")
    if to_stdout:
        argv.append("--stdout")
    if as_json:
        argv.append("--json")
    raise SystemExit(audit_main(argv))
```

## Интерфейс и контракт

- Аргументы: `--db`, `--risk-config`, `--report`, `--demo`, `--stdout`, `--json`
  (совпадает с `python -m predix.research.paper_audit`).
- Коды возврата: `0` — отчёт построен; `1` — демо не удалось собрать;
  `2` — база не найдена или не открывается (например, нет `--db` и нет
  `data/predix.db`).
- Никакие общие модули не меняются; аудит импортирует только существующие
  функции (`execution.costs.taker_fee`) и не пишет в БД.
- Открытие БД — строго read-only.

## Изменения в общих модулях (2026-12-24, по задаче 08-paper)

Правки сделаны в минимальном объёме, только для задач направления:

- `src/predix/cli.py`, команда `decide`: `--min-ev` по умолчанию `5.0`
  (`edge.min_ev_usd_per_order`); добавлен `--risk-config` (по умолчанию
  `configs/go_no_go.yaml` от корня репозитория, не от cwd).
- `src/predix/execution/paper.py`: путь к риск-конфигу разрешается от корня
  репозитория; добавлен учёт `max_drawdown_pct_of_bankroll` (15% банка →
  лимит $75.00; при превышении — NO_TRADE, `MAX_DRAWDOWN_EXCEEDED`);
  `risk_config` по умолчанию `None` (корневой `configs/go_no_go.yaml`).
  Программный дефолт `min_ev` в `run_decide` оставлен `0.50` (его используют
  `tests/unit/test_simulator_v2.py`; CLI передаёт значение явно).

## Что НЕ меняется

- `src/predix/execution/reconcile.py`, `valuation.py`, `storage/registry.py`,
  миграции, зависимости, планировщик, сайт.
- Локальная версия остаётся доступна отдельно:
  `python -m predix.research.paper_audit` (нужен PYTHONPATH на `src`, если пакет
  не установлен).

## Критерии приёмки интеграции

- `python -m predix paper-audit --help` показывает команду.
- `python -m predix paper-audit` даёт тот же отчёт, что
  `python -m predix.research.paper_audit`.
- `python -m predix paper-audit --demo --stdout` не трогает `data/predix.db`.
- Тесты `tests/research/paper_audit/` и `tests/unit/test_simulator_v2.py` зелёные.

## Статус

Команда `paper-audit` в общий CLI **не добавлялась** — локальная версия запускается
отдельно. Правки `decide` (`--min-ev`, `--risk-config`) и `paper.py` (max_drawdown)
внесены по задаче направления 2026-12-24.
