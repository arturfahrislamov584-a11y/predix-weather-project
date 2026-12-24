"""Сборщик тиков Chainlink BTC/USD в JSONL (направление 07).

Честность записи:
- в файл попадают ТОЛЬКО реально полученные тики; при ошибке сети/HTTP
  (например HTTP 429) ничего не выдумывается и файл не перезаписывается;
- формат ответа потока не проверен на живом потоке (2026-12-24 data.chain.link
  отдавал HTTP 429): парсер терпим к основным вариантам JSON и проверен
  только на синтетических фикстурах в тестах;
- `received_at` в пакетном режиме — время получения всего ответа; в режиме
  опроса (`poll_collect`) — время опроса, на котором тик впервые увиден.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import InvalidOperation
from pathlib import Path

from .messages import Message, parse_price
from .profile import SOURCE_NAME

DEFAULT_STREAM_URL = "https://data.chain.link/streams/btc-usd"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

PRICE_KEYS = ("price", "value", "btcUsd", "btc_usd", "close", "p")
TIME_KEYS = (
    "timestamp", "source_ts", "ts", "time", "observedAt", "observed_at",
    "updatedAt", "updated_at",
)
ID_KEYS = ("message_id", "id", "seq", "sequence")
RECORD_CONTAINER_KEYS = ("data", "stream", "ticks", "prices", "results")


@dataclass
class CollectResult:
    """Итог сбора: честный статус и список полученных сообщений."""

    ok: bool
    url: str
    status: int | None = None
    messages: list[Message] = field(default_factory=list)
    error: str | None = None
    errors: list[str] = field(default_factory=list)
    received_at_mode: str = "collection_time"
    out: str | None = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "url": self.url,
            "status": self.status,
            "message_count": len(self.messages),
            "error": self.error,
            "errors": list(self.errors),
            "received_at_mode": self.received_at_mode,
            "out": self.out,
        }


def _parse_timestamp(value) -> datetime:
    """ISO-строка или epoch (секунды/миллисекунды/наносекунды) -> UTC aware."""
    if isinstance(value, bool) or value is None:
        raise ValueError("пустая метка времени")
    if isinstance(value, (int, float)):
        num = float(value)
        if abs(num) >= 1e17:  # наносекунды
            num /= 1e9
        elif abs(num) >= 1e11:  # миллисекунды
            num /= 1e3
        return datetime.fromtimestamp(num, tz=timezone.utc)
    text = str(value).strip()
    if not text:
        raise ValueError("пустая метка времени")
    try:
        num = float(text)
    except ValueError:
        num = None
    if num is not None:
        return _parse_timestamp(num)
    s = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as e:
        raise ValueError(f"не разобрана метка времени: {text!r}") from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _extract_records(payload) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in RECORD_CONTAINER_KEYS:
            value = payload.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                # например {"data": {"price": ..., "timestamp": ...}}
                return [value]
        if any(k in payload for k in PRICE_KEYS) and any(k in payload for k in TIME_KEYS):
            return [payload]
        raise ValueError("в ответе потока нет списка тиков (data/stream/ticks/prices) и нет полей price/timestamp")
    raise ValueError(f"неподдерживаемый тип ответа потока: {type(payload).__name__}")


def parse_stream_payload(
    payload,
    *,
    source: str = SOURCE_NAME,
    received_at: datetime | None = None,
) -> list[Message]:
    """Разобрать полезную нагрузку потока в сообщения.

    Одна метка `received_at` на весь ответ (пакет). Если у записи нет id,
    идентификатор детерминированно строится из source_ts и цены.
    """
    received = received_at or datetime.now(timezone.utc)
    if received.tzinfo is None:
        raise ValueError("received_at должен быть aware")
    records = _extract_records(payload)
    messages: list[Message] = []
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise ValueError(f"запись #{idx}: ожидался объект")
        price_key = next((k for k in PRICE_KEYS if k in rec), None)
        time_key = next((k for k in TIME_KEYS if k in rec), None)
        if price_key is None or time_key is None:
            raise ValueError(f"запись #{idx}: нет цены ({'/'.join(PRICE_KEYS)}) или времени ({'/'.join(TIME_KEYS)})")
        try:
            price = parse_price(rec[price_key])
        except (InvalidOperation, ValueError) as e:
            raise ValueError(f"запись #{idx}: цена не разобрана: {e}") from e
        source_dt = _parse_timestamp(rec[time_key])
        raw_id = next((rec[k] for k in ID_KEYS if k in rec and str(rec[k]).strip()), None)
        if raw_id is not None:
            message_id = str(raw_id).strip()
        else:
            message_id = f"{source}-{source_dt.isoformat()}"
        messages.append(
            Message(
                message_id=message_id,
                source=source,
                source_ts=source_dt,
                received_at=received,
                price=price,
            )
        )
    return messages


def meta_path(out: str | Path) -> Path:
    return Path(out).with_suffix(".meta.json")


def write_jsonl(messages: list[Message], path: str | Path) -> Path:
    """Записать сообщения в JSONL (utf-8, по строке на сообщение)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        for m in messages:
            fh.write(json.dumps(m.iso(), ensure_ascii=False) + "\n")
    return p


def write_meta(path: str | Path, meta: dict) -> Path:
    """Записать побочный файл <имя>.meta.json рядом с JSONL."""
    p = meta_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def save_messages(messages: list[Message], out: str | Path, *, meta: dict | None = None) -> Path:
    """Записать сообщения и метаданные сбора."""
    p = write_jsonl(messages, out)
    if meta is not None:
        write_meta(p, meta)
    return p


def _http_get_json(url: str, timeout: float = 20.0):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain;q=0.9, */*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8-sig"))


def collect(
    url: str = DEFAULT_STREAM_URL,
    *,
    out: str | Path | None = None,
    timeout: float = 20.0,
    fetcher=None,
) -> CollectResult:
    """Один запрос потока: получить тики и (если задано) записать JSONL.

    При ошибке сети/HTTP файл не пишется, возвращается ok=False и статус.
    """
    fetch = fetcher or (lambda u: _http_get_json(u, timeout))
    result = CollectResult(ok=False, url=url)
    try:
        payload = fetch(url)
        result.status = 200
    except urllib.error.HTTPError as e:
        result.status = e.code
        result.error = f"HTTP {e.code}: {e.reason}"
        result.errors.append(result.error)
        return result
    except Exception as e:  # noqa: BLE001 - сетевые ошибки разного вида
        result.error = f"запрос не выполнен: {e}"
        result.errors.append(result.error)
        return result

    received = datetime.now(timezone.utc)
    try:
        messages = parse_stream_payload(payload, received_at=received)
    except ValueError as e:
        result.error = f"ответ потока не разобран: {e}"
        result.errors.append(result.error)
        return result

    result.messages = messages
    result.received_at_mode = "collection_time"
    if messages:
        result.ok = True
        if out is not None:
            meta = {
                "collector": "predix.research.btc5m.collector",
                "url": url,
                "collected_at": received.isoformat().replace("+00:00", "Z"),
                "received_at_mode": "collection_time",
                "poll_seconds": None,
                "message_count": len(messages),
                "note": (
                    "пакетный запрос: received_at — время получения ответа, "
                    "общее для всех тиков; тиковая задержка по такой записи не измеряется"
                ),
            }
            result.out = str(save_messages(messages, out, meta=meta))
    else:
        result.ok = True
        result.error = None
        result.errors.append("поток вернул 0 тиков")
    return result


def poll_collect(
    url: str = DEFAULT_STREAM_URL,
    *,
    duration_seconds: float,
    poll_seconds: float = 1.0,
    timeout: float = 20.0,
    out: str | Path | None = None,
    fetcher=None,
    now_fn=None,
    sleep_fn=None,
    max_messages: int | None = None,
) -> CollectResult:
    """Опрос потока в течение `duration_seconds` с фиксацией времени получения.

    Каждый новый тик получает `received_at` = время опроса, на котором он
    впервые увиден (шаг опроса `poll_seconds`). Уже виденные message_id
    пропускаются. Ошибки отдельных опросов копятся в `errors`.
    """
    if duration_seconds < 0:
        raise ValueError("duration_seconds не может быть отрицательным")
    if poll_seconds <= 0:
        raise ValueError("poll_seconds должен быть положительным")
    fetch = fetcher or (lambda u: _http_get_json(u, timeout))
    now = now_fn or (lambda: datetime.now(timezone.utc))
    sleep = sleep_fn or time.sleep

    started = now()
    deadline = started + timedelta(seconds=duration_seconds)
    result = CollectResult(ok=False, url=url, received_at_mode="poll_observed")
    seen: set[str] = set()
    messages: list[Message] = []
    last_status: int | None = None
    had_success = False

    while True:
        received = now()
        try:
            payload = fetch(url)
            last_status = 200
            had_success = True
            parsed = parse_stream_payload(payload, received_at=received)
            for m in parsed:
                if m.message_id in seen:
                    continue
                seen.add(m.message_id)
                messages.append(m)
                if max_messages is not None and len(messages) >= max_messages:
                    break
        except urllib.error.HTTPError as e:
            last_status = e.code
            result.errors.append(f"HTTP {e.code}: {e.reason}")
        except ValueError as e:
            result.errors.append(f"ответ потока не разобран: {e}")
        except Exception as e:  # noqa: BLE001
            result.errors.append(f"запрос не выполнен: {e}")

        if max_messages is not None and len(messages) >= max_messages:
            break
        current = now()
        if current >= deadline:
            break
        remaining = (deadline - current).total_seconds()
        sleep(min(poll_seconds, max(0.0, remaining)))

    result.status = last_status
    result.messages = messages
    if messages:
        result.ok = True
        if out is not None:
            meta = {
                "collector": "predix.research.btc5m.collector",
                "url": url,
                "collected_at": started.isoformat().replace("+00:00", "Z"),
                "received_at_mode": "poll_observed",
                "poll_seconds": poll_seconds,
                "duration_seconds": duration_seconds,
                "message_count": len(messages),
                "errors": len(result.errors),
                "note": (
                    "время получения — момент опроса, на котором тик впервые увиден; "
                    "задержка измеряется с точностью до шага опроса poll_seconds"
                ),
            }
            result.out = str(save_messages(messages, out, meta=meta))
    elif not had_success:
        result.error = result.errors[-1] if result.errors else "поток недоступен"
    else:
        result.error = "поток не вернул новых тиков за время опроса"
    return result
