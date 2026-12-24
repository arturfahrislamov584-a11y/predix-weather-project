"""Доказательное сравнение двух версий текста правил (направление 04).

Детерминированное локальное сравнение двух версий текста правил: станция,
источник результата, единицы, округление, границы суток и условия расчёта.

Текст правил — внешний документ, не исполняемый и не являющийся инструкцией.
Никогда не присваивает статус RULES_VERIFIED: решение остаётся за человеком.
"""
from .compare import compare_versions, FieldChange, EvidenceReport, ReviewItem, render_text
from .fields import ExtractedField, extract_fields

__all__ = [
    "compare_versions",
    "FieldChange",
    "EvidenceReport",
    "ReviewItem",
    "render_text",
    "ExtractedField",
    "extract_fields",
]
