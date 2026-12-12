#!/usr/bin/env python3
"""Refresh Shikimori and MyAnimeList ratings for anime titles.

The first anime enrichment stores the score once and sets the lookup status to
``done``, so later score changes were never picked up.  This worker rotates
through anime rows and refreshes only the two rating fields.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_run_at  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
SHIKIMORI_API_BASE = os.environ["SHIKIMORI_API_BASE"].rstrip("/")
MAL_API_BASE = os.environ["MAL_API_BASE"].rstrip("/")
MAL_CLIENT_ID = (os.environ["MAL_CLIENT_ID"] or "").strip()
DEFAULT_LIMIT = max(1, int(os.environ["ANIME_RATING_LIMIT"]))
RECHECK_DAYS = max(1, int(os.environ["ANIME_RATING_RECHECK_DAYS"]))
RUN_AT = os.environ["ANIME_RATING_RUN_AT"]
TIMEZONE = os.environ["ANIME_RATING_TIMEZONE"]

TARGETS_SQL = """
SELECT id, media_type, shikimori_id, myanimelist_id, popularity
FROM titles
WHERE id > 0
  AND tmdb_status = 'done'
  AND (shikimori_id IS NOT NULL OR myanimelist_id IS NOT NULL)
  AND (
    $3::int[] IS NOT NULL
    OR anime_rating_checked_at IS NULL
    OR anime_rating_checked_at < NOW() - make_interval(days => $2::int)
  )
  AND ($3::int[] IS NULL OR id = ANY($3::int[]))
ORDER BY anime_rating_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id
LIMIT $1
"""

UPDATE_SQL = """
UPDATE titles
SET rating_shikimori=COALESCE($2, rating_shikimori),
    rating_mal=COALESCE($3, rating_mal),
    anime_rating_checked_at=CASE
        WHEN $5 THEN NOW()
        ELSE anime_rating_checked_at
    END
WHERE id=$1 AND media_type=$4
"""

CACHE_SQL = "DELETE FROM api_response_cache WHERE cache_key LIKE $1"


def rating(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= 10 else None


async def get_json(
    session: aiohttp.ClientSession,
    url: str,
    *,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
) -> tuple[Optional[dict], bool]:
    """Return the payload and whether the provider answered.

    A 404 is a definitive answer: the id is invalid, but the rating worker must
    not retry it every day.  Network errors and 5xx are not definitive.
    """
    try:
        async with session.get(url, params=params, headers=headers, timeout=20) as response:
            if response.status == 404:
                return None, True
            if response.status != 200:
                return None, False
            data = await response.json(content_type=None)
            return (data if isinstance(data, dict) else None), True
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return None, False


async def refresh_one(
    session: aiohttp.ClientSession,
    row: Dict[str, Any],
) -> tuple[Optional[float], Optional[float], bool]:
    shikimori = None
    mal = None
    answered = False
    if row["shikimori_id"]:
        data, ok = await get_json(
            session,
            f"{SHIKIMORI_API_BASE}/api/animes/{int(row['shikimori_id'])}",
            headers={"User-Agent": "MovieDBAnimeRatingRefresh/1.0"},
        )
        answered = answered or ok
        if data:
            shikimori = rating(data.get("score"))
        await asyncio.sleep(0.25)
    if row["myanimelist_id"] and MAL_CLIENT_ID:
        data, ok = await get_json(
            session,
            f"{MAL_API_BASE}/v2/anime/{int(row['myanimelist_id'])}",
            params={"fields": "mean"},
            headers={
                "User-Agent": "MovieDBAnimeRatingRefresh/1.0",
                "X-MAL-CLIENT-ID": MAL_CLIENT_ID,
            },
        )
        answered = answered or ok
        if data:
            mal = rating(data.get("mean"))
        await asyncio.sleep(0.5)
    return shikimori, mal, answered


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "anime-ratings-refresh"},
    )
    stats: Dict[str, int] = {
        "rows": 0, "shikimori": 0, "mal": 0, "updated": 0, "empty": 0,
        "checked": 0, "errors": 0,
    }
    try:
        ids = [int(value) for value in args.ids.split(",") if value.strip()] if args.ids else None
        rows = [dict(row) for row in await pool.fetch(
            TARGETS_SQL, int(args.limit), RECHECK_DAYS, ids,
        )]
        stats["rows"] = len(rows)
        print(f"targets: {len(rows)}", flush=True)
        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for position, row in enumerate(rows, 1):
                shikimori, mal, answered = await refresh_one(session, row)
                if shikimori is not None:
                    stats["shikimori"] += 1
                if mal is not None:
                    stats["mal"] += 1
                if not answered:
                    stats["errors"] += 1
                if shikimori is None and mal is None:
                    stats["empty"] += 1
                if args.dry_run:
                    if shikimori is not None or mal is not None or answered:
                        stats["checked"] += 1
                    if shikimori is not None or mal is not None:
                        stats["updated"] += 1
                elif answered:
                    await pool.execute(
                        UPDATE_SQL, row["id"], shikimori, mal, row["media_type"], True
                    )
                    await pool.execute(
                        CACHE_SQL, f"title:{row['media_type']}:{row['id']}:%"
                    )
                    stats["checked"] += 1
                    if shikimori is not None or mal is not None:
                        stats["updated"] += 1
                if position % 100 == 0:
                    print(f"progress {position}/{len(rows)}: {stats}", flush=True)
    finally:
        await pool.close()
    print("result: " + json.dumps(stats, ensure_ascii=False), flush=True)
    return 0


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next anime ratings refresh: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"Anime ratings refresh failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--ids", default="", help="comma-separated TMDB ids for a manual refresh")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
