"""Проверка доступности публичного API Kalshi без ключа (06 «Arbitrage»).

Цель — честно зафиксировать, можно ли с этой сети получить публичные погодные
события, правила и стаканы Kalshi без платного ключа. Модуль обращается только
к официальным публичным адресам и не использует обходы блокировок, прокси или
чужие ключи. При сетевой ошибке или HTTP-отказе возвращает структурированный
результат с классификацией причины.

На 2026-12-24 из текущей сети зафиксировано: HTTP 403 CloudFront
(«configured to block access from your country») на `api.elections.kalshi.com`
и demo-хосте, HTTP 401 «API has been moved» на legacy-хосте. Доступ без ключа
проверить невозможно из-за географической блокировки; это не вопрос тарифа.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

DEFAULT_USER_AGENT = "PredixWeatherAudit/0.1 (research)"

DEFAULT_ENDPOINTS = [
    (
        "production_exchange_status",
        "https://api.elections.kalshi.com/trade-api/v2/exchange/status",
    ),
    (
        "production_events",
        "https://api.elections.kalshi.com/trade-api/v2/events?limit=2&status=open",
    ),
    (
        "production_markets",
        "https://api.elections.kalshi.com/trade-api/v2/markets?limit=2&status=open",
    ),
    (
        "production_series_kxhighny",
        "https://api.elections.kalshi.com/trade-api/v2/series/KXHIGHNY",
    ),
    (
        "legacy_exchange_status",
        "https://trading-api.kalshi.com/trade-api/v2/exchange/status",
    ),
    (
        "demo_exchange_status",
        "https://demo-api.kalshi.co/trade-api/v2/exchange/status",
    ),
]


@dataclass
class EndpointProbe:
    name: str
    url: str
    status: int | None
    classification: str
    detail: str
    accessible: bool


def classify_response(status: int, headers: dict | None, body_text: str | None) -> tuple[str, str]:
    """Классифицировать HTTP-ответ публичного API (без сетевых вызовов)."""
    low = (body_text or "").lower()
    hdr = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    if status == 200:
        try:
            json.loads(body_text or "")
            return "ok", "HTTP 200, JSON"
        except (ValueError, TypeError):
            return "http_error", "HTTP 200, но ответ не JSON"
    if status == 403:
        if (
            "block access from your country" in low
            or "cloudfront" in hdr.get("server", "")
            or "cloudfront" in hdr.get("via", "")
        ):
            return "geo_blocked", "HTTP 403: CloudFront блокирует доступ из страны"
        return "forbidden", "HTTP 403"
    if status == 429 and (
        "challenge" in low
        or "challenge" in hdr.get("x-vercel-mitigated", "")
    ):
        return "challenge", "HTTP 429: антибот-проверка"
    if status == 401:
        if "has been moved" in low or "moved to" in low:
            return "moved", "HTTP 401: API перенесён на другой адрес"
        return "auth_required", "HTTP 401: требуется ключ/авторизация"
    return "http_error", f"HTTP {status}"


def _urllib_fetch(url: str, timeout: float):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(20000)
            return resp.status, dict(resp.headers.items()), body.decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read(2000) if hasattr(exc, "read") else b""
        headers = dict(exc.headers.items()) if exc.headers else {}
        return exc.code, headers, body.decode("utf-8", "replace")


def probe_endpoint(name: str, url: str, *, fetch=None, timeout: float = 20.0) -> EndpointProbe:
    fetch = fetch or _urllib_fetch
    try:
        status, headers, body = fetch(url, timeout)
    except Exception as exc:  # DNS, TLS, таймаут, отказ соединения
        return EndpointProbe(
            name=name, url=url, status=None, classification="network_error",
            detail=f"{type(exc).__name__}: {exc}", accessible=False,
        )
    classification, detail = classify_response(status, headers, body)
    return EndpointProbe(
        name=name, url=url, status=status,
        classification=classification, detail=detail,
        accessible=classification == "ok",
    )


def probe_kalshi_public(
    *,
    fetch=None,
    endpoints=None,
    timeout: float = 20.0,
    now: datetime | None = None,
) -> dict:
    """Проверить официальные публичные endpoints Kalshi без ключа и обходов.

    ``fetch`` можно подменить в тестах (сигнатура ``(url, timeout) ->
    (status, headers, body_text)``). Возвращает сериализуемый dict.
    """
    items = endpoints if endpoints is not None else DEFAULT_ENDPOINTS
    probes = [probe_endpoint(name, url, fetch=fetch, timeout=timeout) for name, url in items]
    accessible = any(p.accessible for p in probes)
    if accessible:
        verdict = "public_api_accessible"
        summary = "публичные endpoints Kalshi отвечают без ключа"
    else:
        verdict = "public_api_unreachable"
        classes = sorted({p.classification for p in probes})
        summary = (
            "публичные endpoints Kalshi недоступны из этой сети без обходов: "
            + ", ".join(classes)
        )
    ts = now or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return {
        "checked_at": ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "accessible": accessible,
        "verdict": verdict,
        "summary": summary,
        "endpoints": [asdict(p) for p in probes],
    }


def probe_report_text(result: dict) -> str:
    lines = [
        "=" * 74,
        "Проверка публичного API Kalshi (без платного ключа и без обходов)",
        f"Время проверки: {result['checked_at']}",
        f"Итог: {result['verdict']} — {result['summary']}",
        "=" * 74,
    ]
    for ep in result["endpoints"]:
        status = ep["status"] if ep["status"] is not None else "—"
        lines.append(
            f"  [{ep['classification']}] {ep['name']}: HTTP {status} — {ep['detail']}"
        )
        lines.append(f"      {ep['url']}")
    lines.append("-" * 74)
    lines.append("Обходы блокировок, прокси и чужие ключи не используются.")
    lines.append("Доступность данных без ключа проверяется только при легальном доступе к сети площадки.")
    lines.append("=" * 74)
    return "\n".join(lines)
