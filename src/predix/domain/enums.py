from __future__ import annotations

from enum import StrEnum


class RuleStatus(StrEnum):
    """Статус правил события (раздел 4 ТЗ)."""

    DISCOVERED = "DISCOVERED"
    RULES_PARSED = "RULES_PARSED"
    RULES_VERIFIED = "RULES_VERIFIED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class ProfileValidation(StrEnum):
    """Пригодность версии профиля расчёта."""

    UNVALIDATED = "UNVALIDATED"
    LABEL_VALIDATED = "LABEL_VALIDATED"


class SettlementStatus(StrEnum):
    """Итог конкретного события."""

    PENDING = "PENDING"
    RESOLVED = "RESOLVED"
    AMBIGUOUS = "AMBIGUOUS"
    VOID = "VOID"
    MISSING = "MISSING"
    DISPUTED = "DISPUTED"
