#!/usr/bin/env python3
"""Move KP ids from hidden Apbugall technical rows to the best TMDB row.

A negative row ``id = -kp_id`` is an Apbugall artifact.  When a positive TMDB
row with the same type/title/year exists and has no KP id, the negative row is
not useful: move its KP id, images and description to the positive card and
mark the negative as a duplicate.  Dry-run by default.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_run_at  # noqa: E402
from kp_audit_worker import fetch_kp  # noqa: E402
from mapping_validation import validate_kp_details  # noqa: E402
from provider_quota import (  # noqa: E402
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
)
from merge_kp_duplicates import merge_one  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

RUN_AT = os.environ["KP_ORPHAN_RUN_AT"]
TIMEZONE = os.environ["KP_ORPHAN_TIMEZONE"]
DAILY_LIMIT = max(1, int(os.environ["KP_ORPHAN_LIMIT"]))
DAILY_REPORT = os.environ["KP_ORPHAN_REPORT"]

PAIRS_SQL = """
WITH negatives AS (
  SELECT id, media_type, title_ru, year, kp_id
  FROM titles
  WHERE id < 0 AND kp_id IS NOT NULL AND id = -kp_id
    AND (mapping_conflict IS NULL OR mapping_conflict NOT LIKE 'kp_invalid:%')
),
positives AS (
  SELECT id, media_type, title_ru, year, imdb_id, popularity
  FROM titles
  WHERE id > 0 AND kp_id IS NULL AND tmdb_status = 'done'
),
pairs AS (
  SELECT n.id AS negative_id, n.media_type, n.title_ru, n.year, n.kp_id,
         p.id AS positive_id,
         row_number() OVER (
           PARTITION BY n.id, n.media_type
           ORDER BY (p.imdb_id IS NOT NULL) DESC, COALESCE(p.popularity, 0) DESC, p.id
         ) AS rn
  FROM negatives n
  JOIN positives p
    ON p.media_type = n.media_type
   AND p.year IS NOT NULL AND n.year IS NOT NULL AND p.year = n.year
   AND lower(btrim(p.title_ru)) = lower(btrim(n.title_ru))
)
SELECT * FROM pairs WHERE rn = 1 ORDER BY negative_id LIMIT $1
"""

FIELDS = ["negative_id", "media_type", "title_ru", "year", "kp_id", "positive_id", "action", "reason"]


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "merge-kp-orphans"},
    )
    handle = None
    writer = None
    if args.report:
        handle = open(args.report, "w", newline="", encoding="utf-8")
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        handle.flush()
    counts: Dict[str, int] = {}
    session = None
    lock_connection = None
    try:
        lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
        if lock_connection is None:
            print("another KP job is running; skipping orphan merge", flush=True)
            return 0
        pairs = [dict(row) for row in await pool.fetch(PAIRS_SQL, args.limit)]
        print(f"candidates: {len(pairs)}", flush=True)
        session = aiohttp.ClientSession()
        for pair in pairs:
            media_type = pair["media_type"]
            positive = await pool.fetchrow(
                """
                SELECT id, media_type, title_ru, title_en, original_title, year, runtime,
                       imdb_id, kp_id, kp_status, mapping_status, mapping_conflict
                FROM titles WHERE id=$1 AND media_type=$2
                """, pair["positive_id"], media_type,
            )
            negative = await pool.fetchrow(
                """
                SELECT id, media_type, title_ru, title_en, original_title, year,
                       kp_id, kp_status, mapping_status, mapping_conflict
                FROM titles WHERE id=$1 AND media_type=$2
                """, pair["negative_id"], media_type,
            )
            if not positive or not negative:
                result = "row_missing"
            elif negative["id"] != -int(negative["kp_id"] or 0):
                result = "not_technical_negative"
            else:
                try:
                    details, _ = await fetch_kp(
                        session, int(negative["kp_id"]), pool
                    )
                except KpBudgetExhausted as error:
                    print(f"KP budget exhausted: {error}", flush=True)
                    break
                if not details:
                    result = "kp_missing"
                else:
                    ok, reason = validate_kp_details(
                        details,
                        media_type,
                        positive["imdb_id"],
                        positive["year"],
                        positive["title_ru"],
                        positive["original_title"],
                        runtime=positive.get("runtime"),
                    )
                    if not ok:
                        result = f"kp_invalid:{reason}"
                        if args.apply:
                            # Remember the rejection so the same permanent
                            # mismatch is not re-fetched every day.
                            await pool.execute(
                                "UPDATE titles SET mapping_conflict=$3 "
                                "WHERE id=$1 AND media_type=$2",
                                negative["id"],
                                media_type,
                                result,
                            )
                    else:
                        candidate = dict(positive)
                        # The DB-driven query already proves ownership.
                        # merge_one's flag is a safety check for report-driven
                        # calls; set it only in memory, not in the database.
                        candidate["mapping_conflict"] = "duplicate_kp"
                        result = await merge_one(pool, candidate, dict(negative), args.apply)
            counts[result] = counts.get(result, 0) + 1
            row = {
                "negative_id": pair["negative_id"],
                "media_type": media_type,
                "title_ru": pair["title_ru"] or "",
                "year": pair["year"] or "",
                "kp_id": pair["kp_id"],
                "positive_id": pair["positive_id"],
                "action": result,
                "reason": "",
            }
            if writer and handle:
                writer.writerow(row)
                handle.flush()
            print(
                f"{pair['negative_id']}/{media_type} kp={pair['kp_id']} -> "
                f"{pair['positive_id']} {result}",
                flush=True,
            )
        print("result:", counts, flush=True)
        return 0
    finally:
        if session:
            await session.close()
        if handle:
            handle.close()
        if lock_connection is not None:
            await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()


async def daemon() -> int:
    while True:
        now = datetime.now(timezone.utc)
        next_at = next_run_at(now, RUN_AT, TIMEZONE)
        print(f"next orphan merge: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(argparse.Namespace(
                limit=DAILY_LIMIT, apply=True, report=DAILY_REPORT,
            ))
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge hidden Apbugall rows into TMDB cards")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", default="")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    if args.daemon:
        sys.exit(asyncio.run(daemon()))
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
