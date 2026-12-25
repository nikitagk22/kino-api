#!/usr/bin/env python3
"""Backfill Kinopoisk frame stills into a separate ``titles.kp_stills``.

Posters/backdrops are deliberately not touched here: KP ``images?type=STILL``
is stored as its own array of ``{url, previewUrl}`` objects and exposed by the
API under ``images.stills``.  The worker uses the shared KP daily budget and
the ``kp-api`` advisory lock, so it cannot run next to the KP audit/backfill.

KP ids >= 15_000_000 are skipped because the images endpoint returns HTTP 400
for them.  The default batch is 500 titles, rechecked after 90 days.

Usage:
    python3 scripts/kp_stills_sync.py
    python3 scripts/kp_stills_sync.py --limit 50 --dry-run
    python3 scripts/kp_stills_sync.py --ids 603 --rps 10
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from image_validation import valid_image_url  # noqa: E402
from cache_invalidation import invalidate_title_caches
from imdb_dataset import next_run_at  # noqa: E402
from worker_runtime import run_scheduled_daemon  # noqa: E402
from provider_keys import kp_api_key  # noqa: E402
from worker_runtime import env_limit  # noqa: E402
from provider_quota import (  # noqa: E402
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
    reserve_kp,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

KP_API_BASE = os.environ["KP_API_BASE"].rstrip("/")
KP_API_KEY = kp_api_key()
KP_RPS = max(0.5, float(os.environ["KP_AUDIT_RPS"]))
DEFAULT_LIMIT = env_limit("KP_STILLS_LIMIT", 2500)
RECHECK_DAYS = max(1, int(os.environ["KP_STILLS_RECHECK_DAYS"]))
RUN_AT = os.environ["KP_STILLS_RUN_AT"]
TIMEZONE = os.environ["KP_STILLS_TIMEZONE"]
KP_ID_15M = 15_000_000
MAX_PAGES = 20
MAX_STILLS = 20
STILL_PATH_RE = re.compile(r"/get-kinopoisk-image/([^/]+)/([^/]+)/", re.I)

TARGETS_SQL = """
SELECT id, media_type, kp_id, title_ru, popularity
FROM titles
WHERE tmdb_status IN ('done', 'ignored')
  AND kp_id IS NOT NULL
  AND kp_id > 0
  AND kp_id < 15000000
  AND (
    kp_stills_checked_at IS NULL
    OR kp_stills_checked_at < NOW() - make_interval(days => $3::int)
  )
  AND (cardinality($1::bigint[]) = 0 OR id = ANY($1::bigint[]))
ORDER BY popularity DESC NULLS LAST, id
LIMIT $2
"""

UPDATE_SQL = """
UPDATE titles
SET kp_stills = $2::jsonb,
    kp_stills_checked_at = NOW(),
    updated_at = NOW()
WHERE id = $1 AND media_type = $3
"""

MARK_CHECKED_SQL = """
UPDATE titles
SET kp_stills_checked_at = NOW()
WHERE id = $1 AND media_type = $2
"""


class RateLimiter:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(0.1, float(rps))
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay > 0:
            await asyncio.sleep(delay)


def still_key(url: str) -> str:
    """Canonical key for a KP still, ignoring the CDN host and size suffix."""
    match = STILL_PATH_RE.search(url)
    return f"{match.group(1)}/{match.group(2)}" if match else url


def parse_images(payload: Any) -> List[Dict[str, Optional[str]]]:
    """Keep valid frame stills only; never invent poster URLs from other types."""
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    result: List[Dict[str, Optional[str]]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        url = valid_image_url(item.get("imageUrl"))
        if not url:
            continue
        key = still_key(url)
        if key in seen:
            continue
        seen.add(key)
        preview = valid_image_url(item.get("previewUrl"))
        result.append({"url": url, "previewUrl": preview})
    return result


def total_pages(payload: Any) -> int:
    if not isinstance(payload, dict):
        return 1
    try:
        pages = int(payload.get("totalPages") or 1)
    except (TypeError, ValueError):
        pages = 1
    return max(1, min(MAX_PAGES, pages))


async def fetch_page(
    session: aiohttp.ClientSession,
    pool: asyncpg.Pool,
    kp_id: int,
    page: int,
    key: str,
) -> Tuple[int, Optional[Dict[str, Any]]]:
    await reserve_kp(pool)
    url = f"{KP_API_BASE}/api/v2.2/films/{int(kp_id)}/images"
    try:
        async with session.get(
            url,
            params={"type": "STILL", "page": int(page)},
            headers={"X-API-KEY": key},
            timeout=aiohttp.ClientTimeout(total=25),
        ) as response:
            if response.status == 200:
                data = await response.json(content_type=None)
                return 200, data if isinstance(data, dict) else None
            if response.status in (400, 404):
                return response.status, None
            if response.status in (401, 403, 429) or response.status >= 500:
                return response.status, None
            return response.status, None
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return 0, None


async def fetch_stills(
    session: aiohttp.ClientSession,
    pool: asyncpg.Pool,
    kp_id: int,
    key: str,
) -> Tuple[int, List[Dict[str, Optional[str]]]]:
    status, first = await fetch_page(session, pool, kp_id, 1, key)
    if status != 200 or first is None:
        return status, []
    unique: List[Dict[str, Optional[str]]] = []
    seen: set[str] = set()

    def collect(payload: Any) -> None:
        for still in parse_images(payload):
            url = still.get("url")
            if not url:
                continue
            key_ = still_key(url)
            if key_ in seen:
                continue
            seen.add(key_)
            unique.append(still)
            if len(unique) >= MAX_STILLS:
                return

    collect(first)
    for page in range(2, total_pages(first) + 1):
        if len(unique) >= MAX_STILLS:
            break
        status, payload = await fetch_page(session, pool, kp_id, page, key)
        if status != 200 or payload is None:
            return status, unique
        collect(payload)
    return 200, unique


async def run(args: argparse.Namespace, pool: asyncpg.Pool, session: aiohttp.ClientSession, key: str) -> Dict[str, int]:
    rows = await pool.fetch(TARGETS_SQL, list(args.ids), int(args.limit), int(args.recheck_days))
    print(f"rows: {len(rows)} (limit={args.limit}, dry_run={args.dry_run})", flush=True)
    counts = {
        "checked": 0, "with_stills": 0, "empty": 0, "http_400": 0,
        "http_404": 0, "http_error": 0, "budget_exhausted": 0,
        "would_update": 0, "updated": 0, "errors": 0,
    }
    limiter = RateLimiter(args.rps)
    for row in rows:
        kp_id = int(row["kp_id"])
        if kp_id >= KP_ID_15M:
            counts["checked"] += 1
            counts["http_400"] += 1
            continue
        await limiter.wait()
        try:
            status, stills = await fetch_stills(session, pool, kp_id, key)
        except KpBudgetExhausted:
            counts["budget_exhausted"] = 1
            print("kp: budget exhausted; stopping", flush=True)
            break
        counts["checked"] += 1
        if status in (400, 404):
            counts[f"http_{status}"] += 1
            if not args.dry_run:
                try:
                    await pool.execute(MARK_CHECKED_SQL, row["id"], row["media_type"])
                except Exception as error:  # noqa: BLE001
                    counts["errors"] += 1
                    print(f"{row['id']}/{row['media_type']}: {error!r}", flush=True)
            continue
        if status != 200:
            counts["http_error"] += 1
            continue
        if not stills:
            counts["empty"] += 1
        else:
            counts["with_stills"] += 1
        if args.dry_run:
            counts["would_update"] += 1
            print(f"would_update {row['id']}/{row['media_type']} kp={kp_id} stills={len(stills)}", flush=True)
            continue
        try:
            await pool.execute(UPDATE_SQL, row["id"], json.dumps(stills, ensure_ascii=False), row["media_type"])
            await invalidate_title_caches(pool, row["media_type"], int(row["id"]))
            counts["updated"] += 1
            print(f"updated {row['id']}/{row['media_type']} kp={kp_id} stills={len(stills)}", flush=True)
        except Exception as error:  # noqa: BLE001
            counts["errors"] += 1
            print(f"{row['id']}/{row['media_type']}: {error!r}", flush=True)
    print("result: " + " ".join(f"{key}={value}" for key, value in counts.items()), flush=True)
    return counts


async def run_cycle(args: argparse.Namespace) -> int:
    if not KP_API_KEY:
        raise RuntimeError("KP_API_KEY is required")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=3,
    )
    lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
    if lock_connection is None:
        print("another KP job holds the lock; exiting", flush=True)
        await pool.close()
        return 0
    timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=60)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            await run(args, pool, session, KP_API_KEY)
    finally:
        await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()
    return 0


async def daemon(args: argparse.Namespace) -> int:
    return await run_scheduled_daemon(
        lambda: run_cycle(args),
        run_at=RUN_AT,
        timezone_name=TIMEZONE,
        label="KP stills sync",
    )


async def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill Kinopoisk frame stills")
    parser.add_argument("--ids", default="", help="comma-separated TMDB ids")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--rps", type=float, default=KP_RPS)
    parser.add_argument("--recheck-days", type=int, default=RECHECK_DAYS)
    parser.add_argument("--daemon", action="store_true", help="Run daily at KP_STILLS_RUN_AT")
    args = parser.parse_args()
    args.ids = [int(value) for value in args.ids.split(",") if value.strip().isdigit()]
    if args.daemon:
        return await daemon(args)
    return await run_cycle(args)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
