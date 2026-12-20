#!/usr/bin/env python3
"""Backfill alternative titles from TMDB into ``item_title_aliases``.

Search already reads the alias table.  New titles get aliases from the daily
updater, but old rows need a rotation.  This worker processes a bounded batch
per run and marks ``tmdb_alias_checked_at`` so it does not re-fetch the same
popular titles every day.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_run_at  # noqa: E402
from worker_runtime import env_limit  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
TMDB_API_BASE = os.environ["TMDB_API_BASE"].rstrip("/")
TMDB_API_KEY = (os.environ["TMDB_API_KEY"] or "").strip()
DEFAULT_LIMIT = env_limit("TMDB_ALIAS_LIMIT", 80000)
RECHECK_DAYS = max(1, int(os.environ["TMDB_ALIAS_RECHECK_DAYS"]))
RPS = max(0.5, float(os.environ["TMDB_ALIAS_RPS"]))
RUN_AT = os.environ["TMDB_ALIAS_RUN_AT"]
TIMEZONE = os.environ["TMDB_ALIAS_TIMEZONE"]
MAX_ALIAS_LENGTH = 400
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

TARGETS_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, popularity
FROM titles
WHERE id > 0
  AND tmdb_status = 'done'
  AND (
    tmdb_alias_checked_at IS NULL
    OR tmdb_alias_checked_at < NOW() - make_interval(days => $2::int)
  )
ORDER BY tmdb_alias_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id
LIMIT $1
"""

INSERT_SQL = """
INSERT INTO item_title_aliases (tmdb_id, media_type, alias, source)
VALUES ($1, $2, $3, 'tmdb')
ON CONFLICT DO NOTHING
"""

MARK_SQL = """
UPDATE titles
SET tmdb_alias_checked_at = NOW()
WHERE id = $1 AND media_type = $2
"""


class RateLimiter:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(0.1, rps)
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay:
            await asyncio.sleep(delay)


def clean_alias(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = html.unescape(value).strip()
    if not text or len(text) > MAX_ALIAS_LENGTH or CONTROL_RE.search(text):
        return None
    return text


def collect_aliases(payload: Any, media_type: str, existing: tuple[Optional[str], ...]) -> List[str]:
    block = payload if isinstance(payload, dict) else {}
    raw = block.get("titles") if media_type == "movie" else block.get("results")
    if not isinstance(raw, list):
        return []
    skip = {
        html.unescape(value).strip().casefold()
        for value in existing
        if isinstance(value, str) and value.strip()
    }
    seen = set(skip)
    result: List[str] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        alias = clean_alias(item.get("title"))
        if alias is None:
            continue
        key = alias.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(alias)
    return result


def alias_status_action(status: int) -> str:
    """Classify an alternative-titles response.

    A missing TMDB title is final for the rotation: mark it checked so 404s do
    not consume the queue every day.  Auth failures abort the run; transient
    failures stay in the queue.
    """
    if status == 200:
        return "parse"
    if status == 404:
        return "missing"
    if status in (401, 403):
        return "abort"
    return "error"


async def fetch_alternative_titles(
    session: aiohttp.ClientSession,
    url: str,
    limiter: RateLimiter,
) -> tuple[int, Any]:
    for attempt in range(3):
        await limiter.wait()
        try:
            async with session.get(url, params={"api_key": TMDB_API_KEY}, timeout=20) as response:
                if response.status == 200:
                    return 200, await response.json(content_type=None)
                if response.status in (401, 403, 404):
                    return response.status, None
                if response.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                return response.status, None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            await asyncio.sleep(1.0 * (attempt + 1))
    return 0, None


async def run(args: argparse.Namespace) -> int:
    if not TMDB_API_KEY:
        print("TMDB_API_KEY is not set", file=sys.stderr, flush=True)
        return 2
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "tmdb-alias-backfill"},
    )
    limiter = RateLimiter(RPS)
    stats = {"rows": 0, "aliases": 0, "empty": 0, "missing": 0, "errors": 0, "updated": 0}
    try:
        rows = await pool.fetch(TARGETS_SQL, int(args.limit), RECHECK_DAYS)
        stats["rows"] = len(rows)
        print(f"targets: {len(rows)}", flush=True)
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for position, row in enumerate(rows, 1):
                url = f"{TMDB_API_BASE}/{row['media_type']}/{row['id']}/alternative_titles"
                status, payload = await fetch_alternative_titles(session, url, limiter)
                action = alias_status_action(status)
                if position % 500 == 0:
                    print(f"progress {position}/{len(rows)}: {stats}", flush=True)
                if action == "abort":
                    print(f"TMDB key rejected (HTTP {status}); stopping", flush=True)
                    return 2
                if action == "missing":
                    stats["missing"] += 1
                    if not args.dry_run:
                        await pool.execute(MARK_SQL, row["id"], row["media_type"])
                    continue
                if action == "error":
                    stats["errors"] += 1
                    continue
                aliases = collect_aliases(
                    payload, row["media_type"],
                    (row["title_ru"], row["title_en"], row["original_title"]),
                )
                if not aliases:
                    stats["empty"] += 1
                if not args.dry_run:
                    async with pool.acquire() as conn:
                        async with conn.transaction():
                            if aliases:
                                await conn.executemany(
                                    INSERT_SQL,
                                    [(row["id"], row["media_type"], alias) for alias in aliases],
                                )
                            await conn.execute(MARK_SQL, row["id"], row["media_type"])
                else:
                    print(f"would_update {row['id']}/{row['media_type']} aliases={len(aliases)}", flush=True)
                stats["aliases"] += len(aliases)
                stats["updated"] += 1
    finally:
        await pool.close()
    print("result: " + json.dumps(stats, ensure_ascii=False), flush=True)
    return 0


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next TMDB alias backfill: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"TMDB alias backfill failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
