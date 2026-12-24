"""Демонстрационная синтетическая выборка для направления 03.

Демонстрирует:
- десять покупок одного адреса дают одного покупателя;
- дубликаты повторной загрузки не увеличивают объём;
- разные исполнения одной транзакции (одинаковый адрес/время, разные размер/цена)
  сохраняются;
- объём без адреса не является отдельным покупателем;
- признаки обрезанной выгрузки при превышении лимита;
- большие доли у одного доминирующего покупателя и два независимых адреса.

Данные синтетические и не смешиваются с реальными наблюдениями.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

DEMO_AS_OF = datetime(2026, 12, 23, 19, 45, 0, tzinfo=timezone.utc)
DEMO_WINDOW_MINUTES = 30

EVENT_A = "polymarket:demo-1595663"
EVENT_B = "polymarket:demo-1595664"

COND_A = "0xdemo-condition-a00400"
COND_B = "0xdemo-condition-b00400"
COND_C = "0xdemo-condition-c00400"

TOKEN_A = "demo-token-a"
TOKEN_B = "demo-token-b"
TOKEN_C = "demo-token-c"

LABEL_A = "46°F to 47°F"
LABEL_B = "48°F to 49°F"
LABEL_C = "50°F or higher"

WALLET_DOMINANT = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab000"
WALLET_SECOND = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb01"
WALLET_THIRD = "0xcccccccccccccccccccccccccccccccccccccc02"
WALLET_FOURTH = "0xdddddddddddddddddddddddddddddddddddddd03"
WALLET_SELLER = "0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee04"
WALLET_DOM_B = "0x0dddddddddddddddddddddddddddddddddddddd5"


def _ts(minutes_ago: float) -> int:
    dt = DEMO_AS_OF - timedelta(minutes=minutes_ago)
    return int(dt.timestamp())


def _fill(condition_id, token_id, event_id, outcome_id, label, side, size, price, minutes_ago, wallet, fetched_at="2026-12-23T19:45:00Z"):
    return {
        "event_id": event_id,
        "condition_id": condition_id,
        "token_id": token_id,
        "outcome_id": outcome_id,
        "outcome_label": label,
        "side": side,
        "size": str(Decimal(size)),
        "price": str(Decimal(price)),
        "traded_at_ts": _ts(minutes_ago),
        "wallet": wallet,
        "fetched_at": fetched_at,
    }


def demo_trades() -> list[dict]:
    """Синтетические сделки для демонстрации. Все внутри окна [as_of-29 мин, as_of]."""
    rows: list[dict] = []

    # Исход A (событие 1): один доминирующий покупатель (10 сделок), два независимых
    dominant_fills = [(4.0, 0.62), (3.5, 0.63), (5.0, 0.61), (4.5, 0.60), (3.0, 0.64),
                      (4.2, 0.62), (3.8, 0.63), (4.4, 0.61), (4.1, 0.62), (3.6, 0.64)]
    for i, (size, price) in enumerate(dominant_fills):
        rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                          size, price, 2.0 + i * 1.4, WALLET_DOMINANT))
    # Два исполнения в одну минуту от того же адреса (разные размеры) — не дубли
    same_ts = 16.5
    rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                      2.0, 0.62, same_ts, WALLET_DOMINANT))
    rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                      2.5, 0.63, same_ts, WALLET_DOMINANT))
    # Два независимых адреса, по две сделки
    for i in range(2):
        rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                          2.0 + i * 0.5, 0.58 + i * 0.02, 4.0 + i * 5,
                          WALLET_SECOND))
        rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                          1.5 + i * 1.0, 0.55, 9.0 + i * 6,
                          WALLET_THIRD))
    # Двойная загрузка тех же строк — дубли, должны быть удалены
    rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                      2.0, 0.58, 4.0, WALLET_SECOND))
    rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                      2.0, 0.58, 4.0, WALLET_SECOND))
    # Сделки без адреса: входят в объём, но не считаются покупателем
    rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                      3.0, 0.59, 7.0, None))
    rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "BUY",
                      1.2, 0.60, 13.0, None))
    # Продажи
    for i in range(3):
        rows.append(_fill(COND_A, TOKEN_A, EVENT_A, "demo-7960115", LABEL_A, "SELL",
                          2.5 + i * 0.5, 0.66 + i * 0.01, 5.0 + i * 4, WALLET_SELLER))

    # Исход B (событие 2): обрезанная выгрузка (больше лимита) + длинный пропуск.
    # 40 сделок в начале окна, пропуск ~19 мин, 170 сделок в конце.
    for i in range(40):
        rows.append(_fill(COND_B, TOKEN_B, EVENT_B, "demo-7960120", LABEL_B, "BUY",
                          1.0 + (i % 7) * 0.1, 0.45 + (i % 5) * 0.02,
                          2.0 + i * 0.14, WALLET_DOM_B))
    for i in range(170):
        rows.append(_fill(COND_B, TOKEN_B, EVENT_B, "demo-7960120", LABEL_B, "BUY",
                          1.0 + (i % 7) * 0.1, 0.45 + (i % 5) * 0.02,
                          22.5 + i * 0.02,
                          WALLET_DOM_B if i < 140 else WALLET_FOURTH))

    # Исход C (событие 2): только продажи, два адреса
    rows.append(_fill(COND_C, TOKEN_C, EVENT_B, "demo-7960122", LABEL_C, "SELL",
                      4.0, 0.71, 3.0, WALLET_SELLER))
    rows.append(_fill(COND_C, TOKEN_C, EVENT_B, "demo-7960122", LABEL_C, "SELL",
                      3.0, 0.72, 24.0, WALLET_SECOND))

    return rows


DEMO_AS_OF_ISO = "2026-12-23T19:45:00Z"
