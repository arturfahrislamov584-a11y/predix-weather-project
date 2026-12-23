from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_USER_AGENT = "PredixWeatherAudit/0.1 (research)"


@dataclass
class RawResponse:
    url: str
    status: int
    fetched_at: datetime
    content_type: str
    body: bytes
    sha256: str
    path: Path | None

    def json(self):
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class HttpError(Exception):
    def __init__(self, url: str, status: int, body: bytes = b""):
        self.url = url
        self.status = status
        self.body = body
        super().__init__(f"HTTP {status} for {url}: {body[:200]!r}")


class HttpClient:
    """HTTP-клиент аудита.

    Каждый успешный ответ сохраняется в ``raw_dir`` по хешу содержимого с
    метаданными (URL, время первого получения, статус). Существующие файлы не
    перезаписываются: повторный запуск с тем же содержимым не создаёт дубликат.
    """

    def __init__(
        self,
        raw_dir: str | Path = "data/raw",
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 30.0,
        retries: int = 2,
        backoff: float = 2.0,
        min_interval: float = 0.0,
        sleep=time.sleep,
    ):
        self.raw_dir = Path(raw_dir)
        self.user_agent = user_agent
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.min_interval = min_interval
        self._sleep = sleep
        self._last_call = 0.0
        self.responses: list[RawResponse] = []

    def drain_responses(self) -> list[RawResponse]:
        """Вернуть накопленные сырые ответы и очистить список (для журнала raw_objects)."""
        out = self.responses
        self.responses = []
        return out

    def get(
        self,
        url: str,
        params: dict | None = None,
        *,
        category: str = "misc",
        allow_status: tuple[int, ...] = (),
    ) -> RawResponse:
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            query = urllib.parse.urlencode(clean, doseq=True)
            url = f"{url}&{query}" if "?" in url else f"{url}?{query}"

        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            if self.min_interval:
                wait = self.min_interval - (time.monotonic() - self._last_call)
                if wait > 0:
                    self._sleep(wait)
            self._last_call = time.monotonic()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/json, text/plain, */*",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read()
                    return self._store(
                        url,
                        resp.status,
                        datetime.now(timezone.utc),
                        resp.headers.get("Content-Type", ""),
                        body,
                        category,
                    )
            except urllib.error.HTTPError as exc:
                body = exc.read() if hasattr(exc, "read") else b""
                if exc.code in allow_status:
                    return self._store(
                        url,
                        exc.code,
                        datetime.now(timezone.utc),
                        exc.headers.get("Content-Type", ""),
                        body,
                        category,
                    )
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    last_exc = HttpError(url, exc.code, body)
                    self._sleep(self.backoff * (attempt + 1))
                    continue
                raise HttpError(url, exc.code, body) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt < self.retries:
                    self._sleep(self.backoff * (attempt + 1))
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def get_json(
        self,
        url: str,
        params: dict | None = None,
        *,
        category: str = "misc",
        allow_status: tuple[int, ...] = (),
    ):
        resp = self.get(url, params, category=category, allow_status=allow_status)
        return resp.json(), resp

    def _store(
        self,
        url: str,
        status: int,
        fetched_at: datetime,
        content_type: str,
        body: bytes,
        category: str,
    ) -> RawResponse:
        digest = hashlib.sha256(body).hexdigest()
        if "json" in content_type:
            ext = ".json"
        elif "csv" in content_type or "text/plain" in content_type or "html" in content_type:
            ext = ".txt"
        else:
            ext = ".bin"
        folder = self.raw_dir / category
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{digest[:16]}{ext}"
        meta_path = folder / f"{digest[:16]}.meta.json"
        if not meta_path.exists():
            meta = {
                "url": url,
                "status": status,
                "first_seen_at": fetched_at.isoformat(),
                "last_seen_at": fetched_at.isoformat(),
                "content_type": content_type,
                "sha256": digest,
                "bytes": len(body),
            }
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            path.write_bytes(body)
        response = RawResponse(
            url=url,
            status=status,
            fetched_at=fetched_at,
            content_type=content_type,
            body=body,
            sha256=digest,
            path=path,
        )
        self.responses.append(response)
        return response
