#!/usr/bin/env python3
"""Move a Kinopoisk id from an Apbugall technical row to the TMDB row.

The KP search backfill marks a row ``duplicate_kp`` when the found KP id is
already owned by a negative technical row (``id = -kp_id``).  For the same
title/year/type the TMDB row is the better card: it has the TMDB metadata and
IMDb id.  This tool clears the KP id on the negative row and transfers it to
the TMDB row, together with any KP images/description that the TMDB row lacks.

Dry-run by default; use ``--apply`` to write.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mapping_validation import normalize_title  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]


def title_set(row: Dict[str, Any]) -> set[str]:
    values = set()
    for key in ("title_ru", "title_en", "original_title"):
        value = normalize_title(row.get(key))
        if value:
            values.add(value)
    return values


class MergeConflict(RuntimeError):
    """Raised when a guarded UPDATE loses a race; the transaction rolls back."""


def compatible(positive: Dict[str, Any], negative: Dict[str, Any]) -> bool:
    if positive["media_type"] != negative["media_type"]:
        return False
    if positive.get("year") and negative.get("year"):
        if abs(int(positive["year"]) - int(negative["year"])) > 1:
            return False
    return bool(title_set(positive) & title_set(negative))


async def merge_one(pool: asyncpg.Pool, positive: Dict[str, Any], negative: Dict[str, Any], apply: bool) -> str:
    if not compatible(positive, negative):
        return "title_or_year_mismatch"
    if positive.get("mapping_conflict") != "duplicate_kp":
        return "positive_not_duplicate_kp"
    if positive.get("kp_id") is not None:
        return "positive_already_has_kp"
    if negative.get("kp_id") is None:
        return "negative_lost_kp"
    kp_id = int(negative["kp_id"])
    if apply:
        try:
            async with pool.acquire() as conn:
                async with conn.transaction():
                    negative_status = await conn.execute(
                        """
                        UPDATE titles
                        SET kp_id = NULL,
                            kp_status = 'duplicate',
                            mapping_status = 'conflict',
                            mapping_conflict = $3,
                            updated_at = NOW()
                        WHERE id = $1 AND media_type = $2 AND kp_id = $4
                        """,
                        negative["id"], negative["media_type"],
                        f"merged_into:{positive['id']}:{positive['media_type']}", kp_id,
                    )
                    if negative_status != "UPDATE 1":
                        return "negative_lost_kp"
                    positive_status = await conn.execute(
                        """
                        UPDATE titles p
                        SET kp_id = $4,
                            kp_status = 'done',
                            mapping_status = 'verified',
                            mapping_conflict = NULL,
                            mapping_checked_at = NOW(),
                            kp_rating_checked_at = NOW(),
                            rating_kp = COALESCE(p.rating_kp, s.rating_kp),
                            votes_kp = COALESCE(p.votes_kp, s.votes_kp),
                            kp_year = COALESCE(p.kp_year, s.kp_year),
                            kp_release_date = COALESCE(p.kp_release_date, s.kp_release_date),
                            cover_url = COALESCE(p.cover_url, s.cover_url),
                            logo_url = COALESCE(p.logo_url, s.logo_url),
                            kp_images = CASE
                                WHEN COALESCE(p.kp_images, '{}'::jsonb) = '{}'::jsonb THEN s.kp_images
                                ELSE p.kp_images
                            END,
                            short_description_ru = COALESCE(p.short_description_ru, s.short_description_ru),
                            rating_critics = COALESCE(p.rating_critics, s.rating_critics),
                            votes_critics = COALESCE(p.votes_critics, s.votes_critics),
                            updated_at = NOW()
                        FROM titles s
                        WHERE p.id = $1 AND p.media_type = $2
                          AND p.kp_id IS NULL
                          AND s.id = $3 AND s.media_type = $2
                        """,
                        positive["id"], positive["media_type"], negative["id"], kp_id,
                    )
                    if positive_status != "UPDATE 1":
                        raise MergeConflict("positive_lost_kp")
                    for cache_id in (positive["id"], negative["id"]):
                        await conn.execute(
                            "DELETE FROM api_response_cache WHERE (namespace='title' OR namespace LIKE 'title@e%') AND cache_key LIKE $1",
                            f"title:{positive['media_type']}:{cache_id}:%",
                        )
        except MergeConflict as error:
            return str(error)
    return "merged" if apply else "would_merge"


async def run(args: argparse.Namespace) -> int:
    rows = list(csv.DictReader(open(args.report, newline="", encoding="utf-8")))
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=3,
        server_settings={"application_name": "merge-kp-duplicates"},
    )
    counts: Dict[str, int] = {}
    try:
        for item in rows:
            if item.get("action") != "duplicate_kp":
                continue
            pid, mt, kp_id = int(item["id"]), item["media_type"], int(item["kp_id"])
            positive = await pool.fetchrow(
                """
                SELECT id, media_type, title_ru, title_en, original_title, year,
                       kp_id, kp_status, mapping_status, mapping_conflict
                FROM titles WHERE id=$1 AND media_type=$2
                """, pid, mt,
            )
            if not positive:
                counts["positive_missing"] = counts.get("positive_missing", 0) + 1
                continue
            negative = await pool.fetchrow(
                """
                SELECT id, media_type, title_ru, title_en, original_title, year,
                       kp_id, kp_status, mapping_status, mapping_conflict
                FROM titles
                WHERE kp_id=$1 AND media_type=$2 AND id < 0
                ORDER BY id LIMIT 1
                """, kp_id, mt,
            )
            if not negative:
                counts["negative_missing"] = counts.get("negative_missing", 0) + 1
                continue
            result = await merge_one(pool, dict(positive), dict(negative), args.apply)
            counts[result] = counts.get(result, 0) + 1
            print(f"{pid}/{mt} kp={kp_id} negative={negative['id']} -> {result}", flush=True)
        print("result:", counts, flush=True)
        return 0
    finally:
        await pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge KP ids from technical duplicates")
    parser.add_argument("--report", required=True, help="CSV from kp_ignored_backfill.py")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
