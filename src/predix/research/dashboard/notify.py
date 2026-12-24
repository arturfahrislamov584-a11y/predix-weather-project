"""Адаптер уведомлений (направление 09): предпросмотр по умолчанию.

Адаптер принимает ключ события и версию правила (``decision_id`` +
``strategy_id``) и печатает сообщение. Реальная отправка в этом этапе не
выполняется: режим ``send`` требует явного согласия человека и всё равно
завершается отказом «транспорт не настроен» (планировщик и общие CLI не
меняются).

Запуск из корня репозитория:
    python -m predix.research.dashboard.notify \
        --event-key ord-856cf7138cdf \
        --decision-id "polymarket:1600771|edge_ensemble_v1|2026-12-23T06:45:32Z" \
        --strategy-id edge_ensemble_v1
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TextIO

PREVIEW = "preview"
SEND = "send"
MODES = (PREVIEW, SEND)


class NotifyError(ValueError):
    """Ошибка входных данных уведомления (ключ события/версия правила)."""


@dataclass
class Notification:
    event_key: str
    decision_id: str
    strategy_id: str
    message: str
    mode: str = PREVIEW
    sent: bool = False

    @property
    def dedup_key(self) -> str:
        return dedup_key(self.event_key, self.decision_id, self.strategy_id)


def _require_text(value: object, name: str) -> str:
    if value is None or not str(value).strip():
        raise NotifyError(f"не указано поле {name}")
    return str(value).strip()


def validate_rule_version(decision_id: str | None, strategy_id: str | None) -> tuple[str, str]:
    """Проверить версию правила: оба поля обязательны."""
    return (
        _require_text(decision_id, "decision_id"),
        _require_text(strategy_id, "strategy_id"),
    )


def dedup_key(event_key: str, decision_id: str, strategy_id: str) -> str:
    """Ключ дедупликации: событие + версия правила."""
    event_key = _require_text(event_key, "event_key")
    decision_id, strategy_id = validate_rule_version(decision_id, strategy_id)
    return f"{event_key}|{decision_id}|{strategy_id}"


def build_notification(
    event_key: str,
    decision_id: str,
    strategy_id: str,
    message: str,
    *,
    mode: str = PREVIEW,
) -> Notification:
    event_key = _require_text(event_key, "event_key")
    decision_id, strategy_id = validate_rule_version(decision_id, strategy_id)
    if mode not in MODES:
        raise NotifyError(f"неизвестный режим уведомления: {mode!r} (допустимо: {', '.join(MODES)})")
    return Notification(
        event_key=event_key,
        decision_id=decision_id,
        strategy_id=strategy_id,
        message=str(message or ""),
        mode=mode,
        sent=False,
    )


def format_notification(note: Notification) -> str:
    """Текст для печати/копирования. Само сообщение не отправляется."""
    header = "ПРЕДПРОСМОТР (не отправлено)" if note.mode == PREVIEW else "ОТПРАВКА (недоступна)"
    lines = [
        f"=== Уведомление Predix · {header} ===",
        f"Ключ события: {note.event_key}",
        f"Версия правила: decision_id={note.decision_id} · strategy_id={note.strategy_id}",
        f"Ключ дедупликации: {note.dedup_key}",
        "--- сообщение ---",
        note.message,
        "=== конец сообщения ===",
    ]
    return "\n".join(lines)


def deliver(
    event_key: str,
    decision_id: str,
    strategy_id: str,
    message: str,
    *,
    send: bool = False,
    consent: bool = False,
    out: Callable[[str], None] | None = None,
) -> dict:
    """Вывести уведомление в stdout-приёмник. Ничего не отправляет.

    Режим по умолчанию — предпросмотр. ``send=True`` без ``consent=True``
    блокируется; с согласием — сообщает, что транспорт не настроен.
    Возвращает словарь результата (``sent`` всегда ``False``).
    """
    emit = out if out is not None else print
    mode = SEND if send else PREVIEW
    note = build_notification(event_key, decision_id, strategy_id, message, mode=mode)
    result = {
        "status": PREVIEW,
        "sent": False,
        "mode": mode,
        "event_key": note.event_key,
        "decision_id": note.decision_id,
        "strategy_id": note.strategy_id,
        "dedup_key": note.dedup_key,
    }
    if send and not consent:
        result["status"] = "blocked"
        result["reason"] = "consent_required"
        emit("Отправка не выполнена: требуется явное согласие человека (--send --consent).")
        emit("Показан только предпросмотр:")
        emit(format_notification(build_notification(event_key, decision_id, strategy_id, message, mode=PREVIEW)))
        return result
    if send and consent:
        result["status"] = "blocked"
        result["reason"] = "transport_not_configured"
        emit("Отправка не выполнена: транспорт уведомлений не настроен в этом этапе (адаптер только предпросмотра).")
        emit("Планировщик и общие CLI не изменялись. Показан только предпросмотр:")
        emit(format_notification(build_notification(event_key, decision_id, strategy_id, message, mode=PREVIEW)))
        return result
    emit(format_notification(note))
    emit("Режим: предпросмотр — сообщение не отправлено.")
    return result


def resolve_message(root: Path, event_key: str) -> str | None:
    """Найти текст уведомления для события по uid, decision_id, order_id, event_id."""
    from .core import load_paper_events, load_reconcile
    from .page import telegram_message

    events = load_paper_events(root)
    by_uid = {ev.uid: ev for ev in events}
    target = event_key
    if target not in by_uid:
        reconcile = load_reconcile(root)
        for decision_id, item in reconcile.items():
            if item.get("order_id") == event_key or item.get("event_id") == event_key:
                target = decision_id
                break
    if target not in by_uid:
        for ev in events:
            if ev.event_id == event_key:
                by_uid_key = ev.uid
                target = by_uid_key
                break
    ev = by_uid.get(target)
    if ev is None:
        return None
    return telegram_message(ev.to_dict())


def main(argv: list[str] | None = None, *, out: TextIO | None = None) -> int:
    from .core import REPO_ROOT

    parser = argparse.ArgumentParser(
        prog="predix.research.dashboard.notify",
        description="Адаптер уведомлений: печатает сообщение по ключу события и версии правила; по умолчанию только предпросмотр.",
    )
    parser.add_argument("--event-key", required=True, help="ключ события (order_id, decision_id или event_id)")
    parser.add_argument("--decision-id", required=True, help="версия правила: decision_id")
    parser.add_argument("--strategy-id", required=True, help="версия правила: strategy_id")
    parser.add_argument("--message", default=None, help="готовый текст сообщения (иначе ищется по событию)")
    parser.add_argument("--root", default=None, help="корень репозитория для поиска события")
    parser.add_argument("--send", action="store_true", help="запросить режим отправки (требует --consent; транспорт пока не настроен)")
    parser.add_argument("--consent", action="store_true", help="явное согласие человека на отправку")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else REPO_ROOT
    message = args.message
    if message is None:
        try:
            message = resolve_message(root, args.event_key)
        except NotifyError:
            message = None
    if message is None:
        print(
            f"Не найдено сообщение для ключа события {args.event_key!r}; передайте --message вручную.",
            file=sys.stderr if out is None else out,
        )
        return 2

    try:
        result = deliver(
            args.event_key,
            args.decision_id,
            args.strategy_id,
            message,
            send=args.send,
            consent=args.consent,
            out=(lambda s: print(s, file=out, flush=True)) if out is not None else None,
        )
    except NotifyError as exc:
        print(f"Ошибка уведомления: {exc}", file=sys.stderr if out is None else out)
        return 2

    if args.send and not args.consent:
        return 3
    if args.send and args.consent:
        return 4
    return 0 if result["status"] == PREVIEW else 1


if __name__ == "__main__":
    sys.exit(main())
