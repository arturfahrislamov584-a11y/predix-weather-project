"""Независимый аудит бумажного журнала (направление 08 «Paper»).

Читает decisions → paper_orders → paper_fills → ledger → order_settlements и
go_no_go.yaml, пересчитывает деньги через Decimal и честно помечает всё, чего не
хватает. Сама база не модифицируется: соединение открывается только для чтения.
"""
from .checks import (
    build_chain,
    audit_journal,
    cli_default_parameters,
    load_risk_config,
    open_readonly,
    render_markdown,
    render_summary,
)

__all__ = [
    "build_chain",
    "audit_journal",
    "cli_default_parameters",
    "load_risk_config",
    "open_readonly",
    "render_markdown",
    "render_summary",
]
