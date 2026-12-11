#!/usr/bin/env python3
"""Fill missing KP ids by exact IMDb lookup, one Kinopoisk request per row.

The regular audit/backfill fetches a full card for every candidate.  For the
large tail of rows that still have no KP id this is unnecessarily expensive:
``/api/v2.2/films?imdbId=`` already returns the Kinopoisk id, title, year,
type, poster and IMDb id.  When exactly one result matches the stored IMDb id
and the title/year/type check, the id is written as ``kp_status='pending'``;
the normal audit later fetches the full card and confirms/refreshes ratings.

This worker is deliberately conservative: an ambiguous result, a title/year
mismatch or a missing IMDb id is never written.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cache_invalidation import invalidate_title_caches  # noqa: E402
from image_validation import clean_image_map  # noqa: E402
from imdb_dataset import next_run_at  # noqa: E402
from kp_audit_worker import (  # noqa: E402
    KpUnavailable,
    _listing_matches,
    fetch_kp_by_imdb,
)
from provider_quota import (  # noqa: E402
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
DEFAULT_LIMIT = max(1, int(os.environ["KP_IMDB_BULK_LIMIT"]))
RUN_AT = os.environ["KP_IMDB_BULK_RUN_AT"]
TIMEZONE = os.environ["KP_IMDB_BULK_TIMEZONE"]

TARGETS_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year, imdb_id, popularity
FROM titles
WHERE id > 0
  AND tmdb_status IN ('done', 'ignored')
  AND kp_id IS NULL
  AND imdb_id ~ '^tt[0-9]{5,12}$'
  AND (
        kp_imdb_bulk_checked_at IS NULL
        OR kp_imdb_bulk_checked_at < NOW() - INTERVAL '30 days'
      )
ORDER BY
  kp_imdb_bulk_checked_at NULLS FIRST,
  (year >= 1980 AND COALESCE(popularity, 0) >= 5) DESC NULLS LAST,
  (countries_ru ILIKE '%Россия%' OR country_codes @> ARRAY['RU']) DESC NULLS LAST,
  popularity DESC NULLS LAST,
  id
LIMIT $1
"""

MARK_SQL = """
UPDATE titles
SET kp_imdb_bulk_checked_at=NOW()
WHERE id=$1 AND media_type=$2 AND kp_id IS NULL
"""

FILL_SQL = """
UPDATE titles AS target
SET kp_id = $1,
    kp_status = 'pending',
    mapping_status = 'verified',
    mapping_conflict = NULL,
    mapping_checked_at = NOW(),
    kp_year = $2::smallint,
    kp_images = CASE
        WHEN $3::jsonb <> '{}'::jsonb
            THEN COALESCE(target.kp_images, '{}'::jsonb) || $3::jsonb
        ELSE target.kp_images
    END,
    updated_at = NOW()
WHERE target.id = $4
  AND target.media_type = $5
  AND target.kp_id IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM titles AS owner
      WHERE owner.kp_id = $1
        AND (owner.id, owner.media_type) IS DISTINCT FROM (target.id, target.media_type)
  )
"""


def pick_candidate(row: Dict[str, Any], items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return one unambiguous listing match, otherwise ``None``."""
    stored_imdb = str(row.get("imdb_id") or "").strip().casefold()
    matches = []
    for item in items:
        item_imdb = str(item.get("imdbId") or "").strip().casefold()
        if stored_imdb and item_imdb != stored_imdb:
            continue
        if _listing_matches(row, item):
            matches.append(item)
    return matches[0] if len(matches) == 1 else None


def kp_images(item: Dict[str, Any]) -> str:
    images = clean_image_map({
        "poster": item.get("posterUrl"),
        "poster_preview": item.get("posterUrlPreview"),
    })
    return json.dumps(images, ensure_ascii=False) if images else "{}"


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "kp-imdb-bulk"},
    )
    lock_connection = None
    counts: Counter[str] = Counter()
    try:
        lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
        if lock_connection is None:
            print("another KP job is running; skipping", flush=True)
            return 0
        rows = [dict(row) for row in await pool.fetch(TARGETS_SQL, args.limit)]
        print(f"targets: {len(rows)}", flush=True)
        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for position, row in enumerate(rows, 1):
                try:
                    items = await fetch_kp_by_imdb(session, row["imdb_id"], pool)
                except KpBudgetExhausted as error:
                    print(f"KP budget exhausted: {error}", flush=True)
                    counts["budget_exhausted"] += 1
                    break
                except KpUnavailable as error:
                    print(f"KP unavailable: {error}", flush=True)
                    counts["provider_failed"] += 1
                    break
                chosen = pick_candidate(row, items)
                if chosen is None:
                    counts["ambiguous" if len(items) > 1 else "not_found"] += 1
                    if not args.dry_run:
                        await pool.execute(MARK_SQL, row["id"], row["media_type"])
                    continue
                kp_id = int(chosen["kinopoiskId"])
                if args.dry_run:
                    counts["would_fill"] += 1
                    print(f"would_fill {row['id']}/{row['media_type']} kp={kp_id}", flush=True)
                    continue
                status = await pool.execute(
                    FILL_SQL,
                    kp_id,
                    chosen.get("year") if isinstance(chosen.get("year"), int) else None,
                    kp_images(chosen),
                    row["id"],
                    row["media_type"],
                )
                if status == "UPDATE 1":
                    counts["filled"] += 1
                    await invalidate_title_caches(
                        pool,
                        row["media_type"],
                        int(row["id"]),
                        credits=True,
                    )
                    print(f"filled {row['id']}/{row['media_type']} kp={kp_id}", flush=True)
                else:
                    counts["skipped"] += 1
                    if not args.dry_run:
                        await pool.execute(MARK_SQL, row["id"], row["media_type"])
                if position % 500 == 0:
                    print(f"progress {position}/{len(rows)}: {dict(counts)}", flush=True)
    finally:
        if lock_connection is not None:
            await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()
    print("result: " + " ".join(f"{key}={value}" for key, value in sorted(counts.items())), flush=True)
    return 0


async def daemon() -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next KP IMDb backfill: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(argparse.Namespace(limit=DEFAULT_LIMIT, dry_run=False))
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"KP IMDb backfill failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    if args.daemon:
        sys.exit(asyncio.run(daemon()))
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
