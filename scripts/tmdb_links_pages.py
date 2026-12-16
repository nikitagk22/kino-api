#!/usr/bin/env python3
"""Extend stored TMDB similar/recommendations lists with pages 2..N.

TMDB returns 20 items per page.  The details append only includes page 1, so
``title_tmdb_links`` otherwise has at most 20 ids per list and the API has to
fill the rest with the slower local scoring.  This worker fetches the extra
pages for popular titles first and preserves the longer arrays.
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
from typing import Any, Dict, Iterable, List, Optional, Sequence

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_run_at  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
TMDB_API_KEY = os.environ["TMDB_API_KEY"].strip()
TMDB_API_BASE = os.environ["TMDB_API_BASE"].rstrip("/")
TMDB_PROXY = os.environ["TMDB_PROXY"] or None
PAGES = max(1, int(os.environ["TMDB_LINKS_PAGES"]))
MAX_IDS = max(1, int(os.environ["TMDB_LINKS_MAX_IDS"]))
LIMIT = max(1, int(os.environ["TMDB_LINKS_LIMIT"]))
MIN_POPULARITY = float(os.environ["TMDB_LINKS_MIN_POPULARITY"])
RPS = max(0.5, float(os.environ["TMDB_LINKS_RPS"]))
RUN_AT = os.environ["TMDB_LINKS_RUN_AT"]
TIMEZONE = os.environ["TMDB_LINKS_TIMEZONE"]
MISSING_LIMIT = max(0, int(os.environ.get("TMDB_LINKS_MISSING_LIMIT", "5000")))
BACKFILL_MISSING = os.environ.get("TMDB_LINKS_BACKFILL_MISSING", "true").strip().lower() in {"1", "true", "yes", "on"}

TARGETS_SQL = """
SELECT l.item_id, l.media_type, l.similar_ids, l.recommendation_ids, i.popularity
FROM title_tmdb_links l
JOIN titles i ON i.id=l.item_id AND i.media_type=l.media_type
WHERE i.tmdb_status='done'
  AND i.popularity >= $1
  AND (
        (cardinality(l.similar_ids) > 0 AND cardinality(l.similar_ids) < $2)
        OR (cardinality(l.recommendation_ids) > 0 AND cardinality(l.recommendation_ids) < $2)
      )
  AND (l.pages_checked_at IS NULL OR l.pages_checked_at < NOW() - INTERVAL '30 days')
ORDER BY l.pages_checked_at NULLS FIRST, i.popularity DESC NULLS LAST, l.item_id
LIMIT $3
"""

UPDATE_SQL = """
UPDATE title_tmdb_links
SET similar_ids=$3::integer[],
    recommendation_ids=$4::integer[],
    checked_at=NOW(),
    pages_checked_at=NOW()
WHERE item_id=$1 AND media_type=$2
"""

MISSING_SQL = """
SELECT i.id AS item_id, i.media_type, i.popularity
FROM titles i
WHERE i.id > 0
  AND i.tmdb_status='done'
  AND i.media_type IN ('movie', 'tv')
  AND i.popularity >= $1
  AND NOT EXISTS (
    SELECT 1 FROM title_tmdb_links l
    WHERE l.item_id=i.id AND l.media_type=i.media_type
  )
ORDER BY i.popularity DESC NULLS LAST, i.id
LIMIT $2
"""

INSERT_LINKS_SQL = """
INSERT INTO title_tmdb_links
  (item_id, media_type, similar_ids, recommendation_ids, checked_at)
VALUES ($1, $2, $3::integer[], $4::integer[], NOW())
ON CONFLICT (item_id, media_type) DO UPDATE SET
  similar_ids = CASE
    WHEN cardinality(EXCLUDED.similar_ids) >= cardinality(title_tmdb_links.similar_ids)
    THEN EXCLUDED.similar_ids
    ELSE title_tmdb_links.similar_ids
  END,
  recommendation_ids = CASE
    WHEN cardinality(EXCLUDED.recommendation_ids) >= cardinality(title_tmdb_links.recommendation_ids)
    THEN EXCLUDED.recommendation_ids
    ELSE title_tmdb_links.recommendation_ids
  END,
  checked_at = NOW()
"""

CACHE_SQL = "DELETE FROM api_response_cache WHERE cache_key LIKE $1"


def link_cache_patterns(media_type: str, item_id: int) -> tuple[str, str]:
    return (
        f"similar:v2:{media_type}:{item_id}:%",
        f"recommendations:v2:{media_type}:{item_id}:%",
    )


async def invalidate_link_caches(pool: asyncpg.Pool, media_type: str, item_id: int) -> None:
    for pattern in link_cache_patterns(media_type, item_id):
        await pool.execute(CACHE_SQL, pattern)


def merge_ids(existing: Sequence[int], extra: Iterable[int], limit: int) -> List[int]:
    result: List[int] = []
    seen: set[int] = set()
    for value in list(existing) + list(extra):
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number <= 0 or number in seen:
            continue
        seen.add(number)
        result.append(number)
        if len(result) >= limit:
            break
    return result


def effective_limit(pages: int, max_ids: int = MAX_IDS) -> int:
    """TMDB returns 20 per page; never store more than max_ids."""
    return min(max(1, pages) * 20, max(1, max_ids))


def page_numbers(existing: Sequence[int], pages: int) -> List[int]:
    # If page 1 is already stored, continue from page 2.  Otherwise start at 1.
    start = 2 if len(existing) >= 20 else 1
    return list(range(start, pages + 1))


def ids_from_details(data: Any, key: str) -> List[int]:
    """Extract ordered positive TMDB ids from a details ``similar`` block."""
    if not isinstance(data, dict):
        return []
    block = data.get(key)
    results = block.get("results") if isinstance(block, dict) else None
    if not isinstance(results, list):
        return []
    ids: List[int] = []
    seen: set[int] = set()
    for item in results:
        value = item.get("id") if isinstance(item, dict) else None
        if isinstance(value, int) and value > 0 and value not in seen:
            seen.add(value)
            ids.append(value)
    return ids


class TmdbClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self._last_request = 0.0

    async def _throttle(self) -> None:
        interval = 1.0 / RPS
        elapsed = time.monotonic() - self._last_request
        if elapsed < interval:
            await asyncio.sleep(interval - elapsed)
        self._last_request = time.monotonic()

    async def page(self, media_type: str, tmdb_id: int, kind: str, page: int) -> Optional[List[int]]:
        if not TMDB_API_KEY:
            return None
        url = f"{TMDB_API_BASE}/{media_type}/{tmdb_id}/{kind}"
        params = {
            "api_key": TMDB_API_KEY,
            "language": "ru-RU",
            "page": page,
        }
        return await self._get_ids(url, params)

    async def details_links(self, media_type: str, tmdb_id: int) -> Optional[tuple[List[int], List[int]]]:
        if not TMDB_API_KEY:
            return None
        url = f"{TMDB_API_BASE}/{media_type}/{tmdb_id}"
        params = {
            "api_key": TMDB_API_KEY,
            "language": "ru-RU",
            "append_to_response": "similar,recommendations",
        }
        for attempt in range(3):
            await self._throttle()
            try:
                async with self.session.get(
                    url, params=params, proxy=TMDB_PROXY, timeout=25,
                ) as response:
                    if response.status == 404:
                        return ([], [])
                    if response.status == 429:
                        await asyncio.sleep(5 * (attempt + 1))
                        continue
                    if response.status != 200:
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    data = await response.json(content_type=None)
                    if not isinstance(data, dict):
                        return None
                    return (ids_from_details(data, "similar"), ids_from_details(data, "recommendations"))
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(2 * (attempt + 1))
        return None

    async def _get_ids(self, url: str, params: Dict[str, Any]) -> Optional[List[int]]:
        for attempt in range(3):
            await self._throttle()
            try:
                async with self.session.get(
                    url, params=params, proxy=TMDB_PROXY, timeout=25,
                ) as response:
                    if response.status == 404:
                        return []
                    if response.status == 429:
                        await asyncio.sleep(5 * (attempt + 1))
                        continue
                    if response.status != 200:
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    data = await response.json(content_type=None)
                    results = data.get("results") if isinstance(data, dict) else None
                    if not isinstance(results, list):
                        return []
                    ids: List[int] = []
                    for item in results:
                        value = item.get("id") if isinstance(item, dict) else None
                        if isinstance(value, int) and value > 0:
                            ids.append(value)
                    return ids
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(2 * (attempt + 1))
        return None


async def fetch_ids(
    client: TmdbClient,
    media_type: str,
    tmdb_id: int,
    kind: str,
    existing: Sequence[int],
) -> Optional[List[int]]:
    added: List[int] = []
    ok = False
    for page in page_numbers(existing, PAGES):
        ids = await client.page(media_type, tmdb_id, kind, page)
        if ids is None:
            continue
        ok = True
        added.extend(ids)
    return added if ok else None


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "tmdb-links-pages"},
    )
    stats = {
        "rows": 0, "updated": 0, "similar_added": 0, "recommendation_added": 0, "errors": 0,
        "missing_targets": 0, "missing_filled": 0,
    }
    try:
        max_ids = effective_limit(args.pages, args.max_ids)
        rows = [dict(row) for row in await pool.fetch(
            TARGETS_SQL, args.min_popularity, max_ids, args.limit,
        )]
        stats["rows"] = len(rows)
        missing_rows: List[Dict[str, Any]] = []
        if args.backfill_missing and args.missing_limit > 0:
            missing_rows = [dict(row) for row in await pool.fetch(
                MISSING_SQL, args.min_popularity, args.missing_limit,
            )]
        stats["missing_targets"] = len(missing_rows)
        print(
            f"targets={len(rows)} missing={len(missing_rows)} pages={args.pages} max_ids={max_ids} "
            f"min_popularity={args.min_popularity}",
            flush=True,
        )
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            client = TmdbClient(session)
            for position, row in enumerate(missing_rows, 1):
                links = await client.details_links(row["media_type"], int(row["item_id"]))
                if links is None:
                    stats["errors"] += 1
                else:
                    similar_ids = merge_ids([], links[0], max_ids)
                    recommendation_ids = merge_ids([], links[1], max_ids)
                    if not args.dry_run:
                        await pool.execute(
                            INSERT_LINKS_SQL,
                            int(row["item_id"]), row["media_type"],
                            similar_ids, recommendation_ids,
                        )
                        await invalidate_link_caches(pool, row["media_type"], int(row["item_id"]))
                    stats["missing_filled"] += 1
                    stats["similar_added"] += len(similar_ids)
                    stats["recommendation_added"] += len(recommendation_ids)
                if position % 500 == 0:
                    print(f"missing progress {position}/{len(missing_rows)}: {stats}", flush=True)
            for position, row in enumerate(rows, 1):
                similar = row["similar_ids"] or []
                recommendations = row["recommendation_ids"] or []
                similar_ids = await fetch_ids(
                    client, row["media_type"], row["item_id"], "similar", similar,
                )
                recommendation_ids = await fetch_ids(
                    client, row["media_type"], row["item_id"], "recommendations", recommendations,
                )
                if similar_ids is None and recommendation_ids is None:
                    stats["errors"] += 1
                else:
                    merged_similar = merge_ids(similar, similar_ids or [], max_ids)
                    merged_recommendations = merge_ids(
                        recommendations, recommendation_ids or [], max_ids,
                    )
                    added_similar = max(0, len(merged_similar) - len(similar))
                    added_recommendations = max(0, len(merged_recommendations) - len(recommendations))
                    if added_similar or added_recommendations:
                        if not args.dry_run:
                            await pool.execute(
                                UPDATE_SQL, row["item_id"], row["media_type"],
                                merged_similar, merged_recommendations,
                            )
                            await invalidate_link_caches(pool, row["media_type"], int(row["item_id"]))
                        stats["updated"] += 1
                        stats["similar_added"] += added_similar
                        stats["recommendation_added"] += added_recommendations
                if position % 500 == 0:
                    print(f"progress {position}/{len(rows)}: {stats}", flush=True)
        print("result: " + json.dumps(stats, ensure_ascii=False), flush=True)
        return 0
    finally:
        await pool.close()


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(
            f"next TMDB links pages: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})",
            flush=True,
        )
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"TMDB links pages failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--limit", type=int, default=LIMIT)
    parser.add_argument("--pages", type=int, default=PAGES)
    parser.add_argument("--max-ids", type=int, default=MAX_IDS)
    parser.add_argument("--min-popularity", type=float, default=MIN_POPULARITY)
    parser.add_argument("--missing-limit", type=int, default=MISSING_LIMIT)
    parser.add_argument("--skip-missing", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    args.backfill_missing = BACKFILL_MISSING and not args.skip_missing
    if args.dry_run:
        args.limit = min(args.limit, 20)
        args.missing_limit = min(args.missing_limit, 20)
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
