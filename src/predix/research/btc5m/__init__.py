"""BTC 5m — локальный проигрыватель контрактов Up/Down (направление 07).

Воспроизводит 5-минутный интервал по сообщениям источника цены Chainlink
BTC/USD в порядке их получения. Демонстрационные данные отделены от
реальных наблюдений (см. demo.py, маркер SYNTHETIC).
"""
from .messages import Message, load_messages, parse_message, parse_price, dedup, sort_by_receipt
from .profile import ContractProfile, EXAMPLE_PROFILE, EXAMPLE_START, EXAMPLE_END, EXAMPLE_PRICE_TO_BEAT
from .player import replay_interval, IntervalResult, result_to_dict, GAP_THRESHOLD_MINUTES

__all__ = [
    "Message",
    "load_messages",
    "parse_message",
    "parse_price",
    "dedup",
    "sort_by_receipt",
    "ContractProfile",
    "EXAMPLE_PROFILE",
    "EXAMPLE_START",
    "EXAMPLE_END",
    "EXAMPLE_PRICE_TO_BEAT",
    "replay_interval",
    "IntervalResult",
    "result_to_dict",
    "GAP_THRESHOLD_MINUTES",
]
