"""Тесты проверки публичного API Kalshi (без реальных сетевых вызовов)."""
from __future__ import annotations

from datetime import datetime, timezone

from predix.research.arbitrage.kalshi_probe import (
    classify_response,
    probe_endpoint,
    probe_kalshi_public,
    probe_report_text,
)


def test_classify_geo_blocked_cloudfront():
    headers = {"Server": "CloudFront", "Via": "1.1 abc.cloudfront.net (CloudFront)"}
    body = (
        "<HTML><HEAD><TITLE>ERROR: The request could not be satisfied</TITLE></HEAD>"
        "<BODY><H1>403 ERROR</H1>The Amazon CloudFront distribution is configured "
        "to block access from your country.</BODY></HTML>"
    )
    classification, detail = classify_response(403, headers, body)
    assert classification == "geo_blocked"
    assert "CloudFront" in detail


def test_classify_ok_requires_json():
    assert classify_response(200, {}, '{"markets": []}')[0] == "ok"
    assert classify_response(200, {}, "not json")[0] == "http_error"


def test_classify_challenge_and_moved_and_auth():
    assert classify_response(
        429, {"X-Vercel-Mitigated": "challenge"},
        '{"error":{"code":"challenge"}}',
    )[0] == "challenge"
    assert classify_response(
        401, {}, "API has been moved to https://api.elections.kalshi.com/"
    )[0] == "moved"
    assert classify_response(401, {}, "unauthorized")[0] == "auth_required"
    assert classify_response(500, {}, "err")[0] == "http_error"


def test_probe_kalshi_public_with_injected_fetch():
    calls = []

    def fake_fetch(url, timeout):
        calls.append((url, timeout))
        if "legacy" in url or "trading-api" in url:
            return 401, {}, "API has been moved to https://api.elections.kalshi.com/"
        return 403, {"Server": "CloudFront"}, (
            "The Amazon CloudFront distribution is configured to block access from your country."
        )

    endpoints = [
        ("production_exchange_status", "https://api.elections.kalshi.com/status"),
        ("legacy_exchange_status", "https://trading-api.kalshi.com/status"),
    ]
    result = probe_kalshi_public(
        fetch=fake_fetch, endpoints=endpoints,
        now=datetime(2026, 12, 24, 17, 36, 59, tzinfo=timezone.utc),
    )
    assert result["accessible"] is False
    assert result["verdict"] == "public_api_unreachable"
    assert result["checked_at"] == "2026-12-24T17:36:59Z"
    by_name = {e["name"]: e for e in result["endpoints"]}
    assert by_name["production_exchange_status"]["classification"] == "geo_blocked"
    assert by_name["production_exchange_status"]["status"] == 403
    assert by_name["legacy_exchange_status"]["classification"] == "moved"
    assert len(calls) == 2
    text = probe_report_text(result)
    assert "public_api_unreachable" in text
    assert "Обходы блокировок" in text


def test_probe_kalshi_public_accessible_when_json_ok():
    def fake_fetch(url, timeout):
        return 200, {"Content-Type": "application/json"}, '{"markets": []}'

    result = probe_kalshi_public(
        fetch=fake_fetch,
        endpoints=[("production_markets", "https://api.elections.kalshi.com/markets")],
        now=datetime(2026, 12, 24, tzinfo=timezone.utc),
    )
    assert result["accessible"] is True
    assert result["verdict"] == "public_api_accessible"


def test_probe_endpoint_handles_network_error():
    def failing_fetch(url, timeout):
        raise OSError("getaddrinfo failed")

    ep = probe_endpoint("x", "https://example.invalid", fetch=failing_fetch)
    assert ep.accessible is False
    assert ep.status is None
    assert ep.classification == "network_error"
