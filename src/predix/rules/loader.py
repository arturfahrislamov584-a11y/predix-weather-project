from __future__ import annotations

import hashlib
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from ..domain.enums import RuleStatus
from ..domain.models import ResolutionProfile, Station
from .partition import check_partition


class LoadedProfile(BaseModel):
    """Результат загрузки профиля: сам профиль, проблемы и предупреждения."""

    profile: ResolutionProfile
    partition_issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return bool(self.partition_issues)

    @property
    def decision_ready(self) -> bool:
        return not self.blocked and self.profile.status == RuleStatus.RULES_VERIFIED


def rules_sha256(rules_text: str) -> str:
    return hashlib.sha256(rules_text.encode("utf-8")).hexdigest()


def load_profile(path: str | Path) -> LoadedProfile:
    """Загружает и проверяет YAML-профиль расчёта.

    Изменение текста правил относительно зафиксированного хеша переводит
    профиль в REVIEW_REQUIRED. Пробелы и перекрытия диапазонов не меняют
    статус, но помечаются в partition_issues и блокируют решение.
    """
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"profile file {path} must contain a YAML mapping")
    profile = ResolutionProfile.model_validate(data)

    warnings: list[str] = []
    status = profile.status

    if profile.rules_text is not None:
        computed = rules_sha256(profile.rules_text)
        if profile.rules_text_sha256 is None:
            warnings.append(
                "RULES_HASH_MISSING: текст правил без зафиксированного хеша — требуется проверка"
            )
            status = RuleStatus.REVIEW_REQUIRED
        elif computed != profile.rules_text_sha256:
            warnings.append(
                f"RULES_HASH_MISMATCH: ожидался {profile.rules_text_sha256}, получен {computed}"
            )
            status = RuleStatus.REVIEW_REQUIRED
    elif profile.rules_text_sha256 is not None:
        warnings.append("RULES_TEXT_MISSING: есть хеш, но нет текста правил — проверка невозможна")
        status = RuleStatus.REVIEW_REQUIRED

    if status != profile.status:
        profile = profile.model_copy(update={"status": status})

    issues = check_partition(profile.outcomes, profile.precision)
    return LoadedProfile(profile=profile, partition_issues=issues, warnings=warnings)


def load_station(path: str | Path) -> Station:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"station file {path} must contain a YAML mapping")
    return Station.model_validate(data)
