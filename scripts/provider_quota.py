"""Shared Postgres-backed quota helpers for TheIntroDB requests.

The API, the introdb worker and the daily updater all call the same provider.
Limits (30 requests / 10 s, 5,000 / day) are enforced by the SQL functions in
migration 049, so no process can exceed them on its own.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence

import asyncpg

KP_DAILY_LIMIT = int(os.environ["KP_DAILY_LIMIT"])
KP_BACKGROUND_LIMIT = max(0, int(os.environ["KP_BACKGROUND_LIMIT"]))
KP_LOCK_NAME = "kp-api"

INTRODB_DAILY_LIMIT = 5_000
INTRODB_BACKGROUND_LIMIT = 500
INTRODB_BUCKET_CAPACITY = 3
INTRODB_REFILL_PER_SEC = 3.0

SKIPDB_API_DAILY_LIMIT = 10_000
SKIPDB_API_CAPACITY = 2
SKIPDB_API_REFILL_PER_SEC = 2.0


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def header_int(headers: Any, *names: str) -> Optional[int]:
    if headers is None:
        return None
    for name in names:
        value = headers.get(name)
        if value is None:
            continue
        try:
            return int(float(value))
        except (TypeError, ValueError):
            continue
    return None


def parse_reset_at(value: Optional[str], now: Optional[datetime] = None) -> Optional[datetime]:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    now = now or datetime.now(timezone.utc)

    if "T" in raw or "-" in raw and len(raw) >= 10:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None

    try:
        numeric = float(raw)
    except ValueError:
        return None
    if numeric <= 0:
        return None

    if numeric >= 1e12:
        return datetime.fromtimestamp(numeric / 1000, tz=timezone.utc)
    if numeric >= 1e9:
        return datetime.fromtimestamp(numeric, tz=timezone.utc)
    return now + timedelta(seconds=numeric)


def seconds_until_utc_midnight(now: Optional[datetime] = None) -> int:
    now = now or datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


async def acquire_token(
    pool: asyncpg.Pool,
    provider: str,
    capacity: int = INTRODB_BUCKET_CAPACITY,
    refill_per_sec: float = INTRODB_REFILL_PER_SEC,
) -> None:
    for _ in range(120):
        wait = await pool.fetchval(
            "SELECT acquire_provider_token($1,$2,$3)",
            provider,
            capacity,
            refill_per_sec,
        )
        if wait is None or float(wait) <= 0:
            return
        await asyncio.sleep(min(float(wait), 5.0))


async def reserve_request(
    pool: asyncpg.Pool,
    provider: str,
    background: bool,
    daily_limit: int = INTRODB_DAILY_LIMIT,
    background_limit: int = INTRODB_BACKGROUND_LIMIT,
) -> str:
    result = await pool.fetchval(
        "SELECT reserve_provider_request($1,$2,$3,$4)",
        provider,
        background,
        daily_limit,
        background_limit,
    )
    return str(result or "exhausted")


class KpBudgetExhausted(RuntimeError):
    """The shared Kinopoisk daily request budget is exhausted."""


async def reserve_kp(pool: asyncpg.Pool, priority: bool = False) -> None:
    """Reserve one Kinopoisk request or raise KpBudgetExhausted.

    Background jobs share ``KP_BACKGROUND_LIMIT`` so the daily updater always
    has room for the fresh-release pass that runs before the UTC day rolls
    over.  The daily updater calls this with ``priority=True`` and may use the
    full shared budget.
    """
    if priority:
        status = await reserve_request(
            pool, "kp", False, KP_DAILY_LIMIT, KP_DAILY_LIMIT
        )
    else:
        status = await reserve_request(
            pool, "kp", True, KP_DAILY_LIMIT, KP_BACKGROUND_LIMIT
        )
    if status != "ok":
        raise KpBudgetExhausted(
            f"kp: {status} ({KP_DAILY_LIMIT}/day, background {KP_BACKGROUND_LIMIT})"
        )


async def acquire_provider_lock(
    pool: asyncpg.Pool,
    name: str = KP_LOCK_NAME,
):
    """Try to take a session lock; return None when another job holds it."""
    connection = await pool.acquire()
    try:
        locked = await connection.fetchval(
            "SELECT pg_try_advisory_lock(hashtext($1))", name
        )
    except Exception:
        await pool.release(connection)
        raise
    if not locked:
        await pool.release(connection)
        return None
    return connection


async def release_provider_lock(
    pool: asyncpg.Pool,
    connection,
    name: str = KP_LOCK_NAME,
) -> None:
    try:
        await connection.fetchval(
            "SELECT pg_advisory_unlock(hashtext($1))", name
        )
    finally:
        await pool.release(connection)


async def media_available(
    pool: asyncpg.Pool,
    provider: str,
    tmdb_id: int,
    season: Optional[int],
    episode: Optional[int],
) -> bool:
    remaining = await pool.fetchval(
        """
        SELECT remaining
        FROM provider_usage_media
        WHERE provider = $1 AND tmdb_id = $2 AND season_number = $3 AND episode_number = $4
          AND day = (NOW() AT TIME ZONE 'UTC')::date
        """,
        provider,
        tmdb_id,
        season or 0,
        episode or 0,
    )
    return remaining is None or int(remaining) > 0


async def record_response(pool: asyncpg.Pool, provider: str, headers: Any) -> None:
    remaining = header_int(headers, "x-usagelimit-remaining", "x-ratelimit-remaining")
    limit = header_int(headers, "x-usagelimit-limit", "x-ratelimit-limit")
    reset_at = parse_reset_at(
        (headers.get("x-usagelimit-reset") or headers.get("x-ratelimit-reset")) if headers else None
    )
    await pool.execute(
        "SELECT record_provider_response($1,$2,$3,$4)",
        provider,
        remaining,
        limit,
        reset_at,
    )


async def record_media_response(
    pool: asyncpg.Pool,
    provider: str,
    tmdb_id: int,
    season: Optional[int],
    episode: Optional[int],
    headers: Any,
) -> None:
    remaining = header_int(headers, "x-usagelimit-specificmedia-remaining")
    limit = header_int(headers, "x-usagelimit-specificmedia-limit")
    reset_at = parse_reset_at(headers.get("x-usagelimit-specificmedia-reset") if headers else None)
    await pool.execute(
        "SELECT record_provider_media_response($1,$2,$3,$4,$5,$6,$7)",
        provider,
        tmdb_id,
        season or 0,
        episode or 0,
        remaining,
        limit,
        reset_at,
    )


async def available_key(
    pool: asyncpg.Pool,
    provider: str,
    keys: Sequence[str],
) -> Optional[str]:
    if not keys:
        return None
    hashes = [hash_key(key) for key in keys]
    rows = await pool.fetch(
        """
        SELECT key_hash
        FROM provider_key_state
        WHERE provider = $1
          AND key_hash = ANY($2::text[])
          AND cooldown_until IS NOT NULL
          AND cooldown_until > NOW()
        """,
        provider,
        hashes,
    )
    cooling = {row["key_hash"] for row in rows}
    for key, key_hash in zip(keys, hashes):
        if key_hash not in cooling:
            return key
    return None


async def mark_key_exhausted(
    pool: asyncpg.Pool,
    provider: str,
    key: Optional[str],
    retry_after_sec: float,
    status: str = "rate_limited",
) -> None:
    if not key:
        return
    seconds = max(1, int(retry_after_sec))
    await pool.execute(
        """
        INSERT INTO provider_key_state (provider, key_hash, cooldown_until, last_status, updated_at)
        VALUES ($1, $2, NOW() + ($3::int * INTERVAL '1 second'), $4, NOW())
        ON CONFLICT (provider, key_hash) DO UPDATE SET
          cooldown_until = EXCLUDED.cooldown_until,
          last_status = EXCLUDED.last_status,
          updated_at = NOW()
        """,
        provider,
        hash_key(key),
        seconds,
        status,
    )


async def clear_key_cooldown(pool: asyncpg.Pool, provider: str, key: Optional[str]) -> None:
    if not key:
        return
    await pool.execute(
        """
        UPDATE provider_key_state
        SET cooldown_until = NULL, last_status = 'ok', updated_at = NOW()
        WHERE provider = $1 AND key_hash = $2
        """,
        provider,
        hash_key(key),
    )


def retry_after_from_headers(headers: Any, fallback_sec: float = 60.0) -> float:
    if headers is not None:
        retry_after = headers.get("retry-after")
        if retry_after:
            try:
                numeric = float(retry_after)
                if numeric > 0:
                    return numeric
            except ValueError:
                pass
        reset_at = parse_reset_at(headers.get("x-usagelimit-reset") or headers.get("x-ratelimit-reset"))
        if reset_at is not None:
            return max(1.0, (reset_at - datetime.now(timezone.utc)).total_seconds())
    return fallback_sec
