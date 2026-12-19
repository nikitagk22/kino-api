#!/usr/bin/env python3
"""Shared resilient async HTTP client for Python workers.

Workers previously implemented ad-hoc retry rules around aiohttp.  This module
keeps the provider-facing policy in one place:

* explicit connect/read timeouts and bounded response bodies;
* retries only for transport failures, HTTP 429 and 5xx responses;
* Retry-After parsing (seconds or HTTP date) with jittered exponential backoff;
* immediate return for non-retryable 4xx statuses instead of burning attempts;
* stable User-Agent, optional proxy and optional minimum request interval;
* structured per-client request statistics for worker diagnostics.

It deliberately has no database/import side effects so it can be unit-tested
without PostgreSQL and reused from every worker.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Mapping, Optional

import aiohttp

DEFAULT_USER_AGENT = "kino-api-worker/1.0 (+https://github.com/nikitagk22/kino-api)"


def is_retryable_status(status: int) -> bool:
    """Retry rate limits and transient server errors only, never 4xx."""
    return status == 429 or 500 <= status <= 599


def parse_retry_after(value: Any, *, now: Optional[datetime] = None) -> Optional[float]:
    """Return Retry-After as non-negative seconds, or ``None`` if invalid.

    ``Retry-After`` can be either a decimal number of seconds or an HTTP date
    (RFC 9110).  Parsing both prevents a worker from turning a one-hour date
    header into a rapid retry loop.
    """
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            moment = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return max(0.0, (moment - current).total_seconds())
    if seconds != seconds or seconds in (float("inf"), float("-inf")) or seconds < 0:
        return None
    return seconds


def redact_url(url: str) -> str:
    """Strip query values so API keys never appear in logs or exceptions."""
    return re.sub(r"([?&][^=\s&]+)=([^&\s]*)", r"\1=***", str(url))


class ProviderHttpError(Exception):
    """Raised on transport failure or when ``raise_for_status`` rejects a reply."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        url: str = "",
        status: int = 0,
        headers: Optional[Mapping[str, str]] = None,
        body: Optional[bytes] = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.url = redact_url(url)
        self.status = status
        self.headers = dict(headers or {})
        self.body = body


class ResponseTooLarge(ProviderHttpError):
    """The upstream body exceeded the configured byte cap."""


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def raise_for_status(self) -> "HttpResponse":
        if self.status >= 400:
            raise ProviderHttpError(
                "http",
                f"HTTP {self.status}",
                url=redact_url(self.url),
                status=self.status,
                headers=self.headers,
                body=self.body,
            )
        return self


@dataclass
class ClientStats:
    requests: int = 0
    attempts: int = 0
    retries: int = 0
    transport_errors: int = 0
    status_counts: Counter = field(default_factory=Counter)
    total_duration_ms: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "attempts": self.attempts,
            "retries": self.retries,
            "transport_errors": self.transport_errors,
            "status_counts": dict(sorted(self.status_counts.items())),
            "total_duration_ms": self.total_duration_ms,
        }


class ProviderHttpClient:
    """Rate/retry-aware client for one upstream provider or dataset host."""

    def __init__(
        self,
        provider: str,
        *,
        timeout: float = 20.0,
        timeout_total: Optional[float] = None,
        max_bytes: int = 20 * 1024 * 1024,
        max_attempts: int = 4,
        backoff_base: float = 0.75,
        max_backoff: float = 30.0,
        user_agent: str = DEFAULT_USER_AGENT,
        proxy: Optional[str] = None,
        min_interval: float = 0.0,
        session: Optional[aiohttp.ClientSession] = None,
    ) -> None:
        self.provider = provider
        self.timeout = max(0.1, float(timeout))
        self.timeout_total = max(self.timeout, float(timeout_total or timeout * 4))
        self.max_bytes = max(1, int(max_bytes))
        self.max_attempts = max(1, int(max_attempts))
        self.backoff_base = max(0.0, float(backoff_base))
        self.max_backoff = max(0.0, float(max_backoff))
        self.user_agent = user_agent
        self.proxy = proxy or None
        self.min_interval = max(0.0, float(min_interval))
        self._session = session
        self._owns_session = session is None
        self._last_request_at = 0.0
        self._throttle_lock = asyncio.Lock()
        self.stats = ClientStats()

    async def __aenter__(self) -> "ProviderHttpClient":
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout_total, connect=self.timeout, sock_read=self.timeout)
            connector = aiohttp.TCPConnector(limit=8, ttl_dns_cache=300)
            self._session = aiohttp.ClientSession(timeout=timeout, connector=connector)
            self._owns_session = True
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def close(self) -> None:
        session = self._session
        self._session = None
        if session is not None and self._owns_session and not session.closed:
            await session.close()
        self._owns_session = False

    def _session_or_raise(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            raise RuntimeError("ProviderHttpClient must be used as an async context manager")
        return self._session

    async def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        async with self._throttle_lock:
            now = time.monotonic()
            wait = self._last_request_at + self.min_interval - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            self._last_request_at = now

    def _backoff(self, attempt: int, retry_after: Optional[float] = None) -> float:
        if retry_after is not None:
            delay = retry_after
        else:
            delay = self.backoff_base * (2 ** max(0, attempt - 1))
            delay *= 0.75 + random.random() * 0.5
        return min(self.max_backoff, max(0.0, delay))

    async def _read_body(self, response: aiohttp.ClientResponse, limit: int) -> bytes:
        if response.status == 304 or response.method == "HEAD":
            return b""
        declared = response.headers.get("Content-Length")
        if declared:
            try:
                if int(declared) > limit:
                    raise ResponseTooLarge(
                        self.provider,
                        f"response exceeds {limit} bytes",
                        url=redact_url(str(response.url)),
                        status=response.status,
                        headers=dict(response.headers),
                    )
            except ValueError:
                pass
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.content.iter_chunked(64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > limit:
                raise ResponseTooLarge(
                    self.provider,
                    f"response exceeds {limit} bytes",
                    url=redact_url(str(response.url)),
                    status=response.status,
                    headers=dict(response.headers),
                )
            chunks.append(chunk)
        return b"".join(chunks)

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        data: Any = None,
        json_body: Any = None,
        max_bytes: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> HttpResponse:
        session = self._session_or_raise()
        request_headers = {"User-Agent": self.user_agent, "Accept": "*/*"}
        if headers:
            request_headers.update({str(key): str(value) for key, value in headers.items()})
        limit = self.max_bytes if max_bytes is None else max(1, int(max_bytes))
        limit = min(limit, self.max_bytes)
        timeout_obj = None
        if timeout is not None:
            timeout_obj = aiohttp.ClientTimeout(total=max(float(timeout), self.timeout * 2), connect=self.timeout, sock_read=self.timeout)
        started = time.monotonic()
        self.stats.requests += 1
        last_error: Optional[BaseException] = None
        for attempt in range(1, self.max_attempts + 1):
            await self._throttle()
            self.stats.attempts += 1
            try:
                request_kwargs: dict[str, Any] = {
                    "params": params,
                    "headers": request_headers,
                }
                if timeout_obj is not None:
                    request_kwargs["timeout"] = timeout_obj
                if self.proxy:
                    request_kwargs["proxy"] = self.proxy
                if json_body is not None:
                    request_kwargs["json"] = json_body
                elif data is not None:
                    request_kwargs["data"] = data
                async with session.request(method.upper(), url, **request_kwargs) as response:
                    response_headers = {key: value for key, value in response.headers.items()}
                    body = await self._read_body(response, limit)
                    status = response.status
                    final_url = str(response.url)
            except ResponseTooLarge:
                self.stats.total_duration_ms += int((time.monotonic() - started) * 1000)
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as error:
                self.stats.transport_errors += 1
                last_error = error
                if attempt >= self.max_attempts:
                    self.stats.total_duration_ms += int((time.monotonic() - started) * 1000)
                    raise ProviderHttpError(
                        self.provider,
                        f"request failed after {attempt} attempts: {redact_url(repr(error))}",
                        url=redact_url(url),
                    ) from error
                self.stats.retries += 1
                await asyncio.sleep(self._backoff(attempt))
                continue

            self.stats.status_counts[status] += 1
            if is_retryable_status(status) and attempt < self.max_attempts:
                self.stats.retries += 1
                retry_after = parse_retry_after(response_headers.get("Retry-After"))
                await asyncio.sleep(self._backoff(attempt, retry_after))
                continue
            self.stats.total_duration_ms += int((time.monotonic() - started) * 1000)
            return HttpResponse(status=status, headers=response_headers, body=body, url=final_url)
        self.stats.total_duration_ms += int((time.monotonic() - started) * 1000)
        raise ProviderHttpError(self.provider, f"request failed: {redact_url(repr(last_error))}", url=redact_url(url))

    async def get(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.request("GET", url, **kwargs)

    async def head(self, url: str, **kwargs: Any) -> HttpResponse:
        return await self.request("HEAD", url, **kwargs)

    async def get_json(self, url: str, *, params: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Any:
        headers = {"Accept": "application/json", **{str(k): str(v) for k, v in (kwargs.pop("headers", None) or {}).items()}}
        response = await self.request("GET", url, params=params, headers=headers, **kwargs)
        actor = ProviderHttpError(self.provider, f"HTTP {response.status}", url=redact_url(str(response.url)), status=response.status, headers=response.headers, body=response.body)
        if response.status >= 400:
            raise actor
        try:
            return response.json()
        except (UnicodeDecodeError, ValueError) as error:
            raise ProviderHttpError(
                self.provider,
                f"invalid JSON response: {error}",
                url=redact_url(str(response.url)),
                status=response.status,
                headers=response.headers,
                body=response.body,
            ) from error
