#!/usr/bin/env python3
"""Retry Kinopoisk search for rows previously marked ignored/not_found.

The daily updater marks a title ignored when the first KP search returns no
safe match.  New episodes and newly indexed KP cards appear later, so a retry
is useful for recent Russian titles.  The search and validation are the same
as the KP audit worker; a candidate is applied only when it passes
``validate_kp_details``.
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kp_audit_worker import (  # noqa: E402
    APPLY_SQL,
    KpUnavailable,
    _imdb,
    _release_date,
    apply_kp_media,
    _rating,
    _votes,
    fetch_distribution_date,
    resolve_candidate,
)
from imdb_dataset import next_run_at  # noqa: E402
from mapping_validation import kp_candidate_confidence, kp_owner_action  # noqa: E402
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

RUN_AT = os.environ["KP_BACKFILL_RUN_AT"]
TIMEZONE = os.environ["KP_BACKFILL_TIMEZONE"]
DAILY_LIMIT = max(1, int(os.environ["KP_BACKFILL_LIMIT"]))
DAILY_REPORT = os.environ["KP_BACKFILL_REPORT"]
DAILY_MIN_YEAR = int(os.environ["KP_BACKFILL_MIN_YEAR"])
DAILY_COUNTRY = os.environ["KP_BACKFILL_COUNTRY"]
DAILY_EXCLUDE_COUNTRY = os.environ["KP_BACKFILL_EXCLUDE_COUNTRY"]
DAILY_MIN_POPULARITY = float(os.environ["KP_BACKFILL_MIN_POPULARITY"])

TARGETS_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year, runtime,
       imdb_id, popularity
FROM titles
WHERE tmdb_status='done'
  AND kp_id IS NULL
  AND kp_status IN ('ignored', 'not_found', 'pending', 'conflict')
  AND COALESCE(mapping_conflict, '') <> 'duplicate_kp'
  AND (
    kp_backfill_checked_at IS NULL
    OR kp_backfill_checked_at < NOW() - INTERVAL '30 days'
  )
  AND year >= $1
  AND ($2 = '' OR countries_ru ILIKE '%' || $2 || '%')
  AND ($5 = '' OR countries_ru NOT ILIKE '%' || $5 || '%')
  AND COALESCE(popularity, 0) >= $3
ORDER BY popularity DESC NULLS LAST, id
LIMIT $4
"""

OWNER_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year,
       kp_id, kp_status, mapping_status, mapping_conflict
FROM titles
WHERE kp_id = $1
LIMIT 1
"""

MARK_DUPLICATE_SQL = """
UPDATE titles
SET mapping_status='conflict',
    mapping_conflict='duplicate_kp',
    mapping_checked_at=NOW(),
    updated_at=NOW()
WHERE id=$1 AND media_type=$2 AND kp_id IS NULL
"""

MARK_CHECKED_SQL = """
UPDATE titles AS i
SET kp_backfill_checked_at=NOW()
FROM unnest($1::bigint[], $2::text[]) AS t(id, media_type)
WHERE i.id=t.id AND i.media_type=t.media_type AND i.kp_id IS NULL
"""

REPORT_FIELDS = [
    "id", "media_type", "title_ru", "year", "popularity",
    "kp_id", "score", "name", "action",
]


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=3,
        server_settings={"application_name": "kp-ignored-backfill"},
    )
    rows: List[Dict[str, Any]] = []
    report_handle = None
    lock_connection = None
    try:
        lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
        if lock_connection is None:
            print("another KP job is running; skipping ignored backfill", flush=True)
            return 0
        rows = [dict(row) for row in await pool.fetch(
            TARGETS_SQL, args.min_year, args.country, args.min_popularity,
            args.limit, args.exclude_country,
        )]
        print(
            f"targets: {len(rows)} (min_year={args.min_year}, country={args.country!r}, "
            f"exclude_country={args.exclude_country!r}, min_popularity={args.min_popularity})",
            flush=True,
        )
        filled = no_candidate = duplicates = id_taken = low_confidence = errors = 0
        report = []
        checked_rows = []
        report_writer = None
        if args.report:
            report_handle = open(args.report, "w", newline="", encoding="utf-8")
            report_writer = csv.DictWriter(report_handle, fieldnames=REPORT_FIELDS)
            report_writer.writeheader()
            report_handle.flush()

        def emit(item: Dict[str, Any]) -> None:
            report.append(item)
            if report_writer and report_handle:
                report_writer.writerow({key: item.get(key, "") for key in REPORT_FIELDS})
                report_handle.flush()

        async with aiohttp.ClientSession() as session:
            for row in rows:
                try:
                    result = await resolve_candidate(session, row, pool=pool)
                except KpBudgetExhausted as error:
                    print(f"KP budget exhausted: {error}", flush=True)
                    break
                except KpUnavailable as error:
                    print(f"KP unavailable: {error}", flush=True)
                    break
                except Exception as error:  # noqa: BLE001
                    errors += 1
                    print(f"{row['id']}/{row['media_type']}: {error!r}", flush=True)
                    emit({**row, "action": "error", "kp_id": "", "score": "", "name": repr(error)})
                    continue
                if not result:
                    no_candidate += 1
                    checked_rows.append(row)
                    emit({**row, "action": "no_candidate", "kp_id": "", "score": "", "name": ""})
                    continue
                kp_id, details, score = result
                owner = await pool.fetchrow(OWNER_SQL, kp_id)
                owner_action = kp_owner_action(row, dict(owner) if owner else None)
                item = {
                    **row,
                    "kp_id": kp_id,
                    "score": round(score, 3),
                    "name": details.get("nameRu") or details.get("nameEn") or "",
                }
                if kp_candidate_confidence(row, details) == "low_confidence":
                    low_confidence += 1
                    checked_rows.append(row)
                    emit({**item, "action": "low_confidence"})
                    continue
                if owner_action == "id_taken":
                    id_taken += 1
                    checked_rows.append(row)
                    emit({**item, "action": "id_taken"})
                    continue
                if owner_action == "duplicate_kp":
                    duplicates += 1
                    checked_rows.append(row)
                    if not args.dry_run:
                        await pool.execute(MARK_DUPLICATE_SQL, row["id"], row["media_type"])
                    emit({**item, "action": "duplicate_kp"})
                    continue
                checked_rows.append(row)
                if args.dry_run:
                    emit({**item, "action": "dry_run"})
                    filled += 1
                    continue
                kp_date = _release_date(details)
                if kp_date is None:
                    try:
                        kp_date = await fetch_distribution_date(session, kp_id, pool)
                    except KpBudgetExhausted as error:
                        print(f"KP budget exhausted: {error}", flush=True)
                        break
                # A runtime-confirmed candidate may still carry a wrong
                # Kinopoisk IMDb id. Keep the canonical row id and skip the
                # ratings that belong to the other title.
                row_imdb = _imdb(row.get("imdb_id"))
                kp_imdb = _imdb(details.get("imdbId"))
                trust_kp_imdb = not row_imdb or not kp_imdb or row_imdb == kp_imdb
                await pool.execute(
                    APPLY_SQL,
                    kp_id,
                    _rating(details.get("ratingKinopoisk")),
                    _votes(details.get("ratingKinopoiskVoteCount")),
                    kp_imdb if trust_kp_imdb else None,
                    details.get("year"),
                    kp_date,
                    row["id"],
                    row["media_type"],
                    _rating(details.get("ratingImdb")) if trust_kp_imdb else None,
                    _votes(details.get("ratingImdbVoteCount")) if trust_kp_imdb else None,
                    row.get("kp_id"),
                )
                await apply_kp_media(pool, row, details)
                await pool.execute(
                    "DELETE FROM api_response_cache WHERE (namespace='title' OR namespace LIKE 'title@e%') AND cache_key LIKE $1",
                    f"title:{row['media_type']}:{row['id']}:%",
                )
                emit({**item, "action": "filled"})
                filled += 1
        if checked_rows and not args.dry_run:
            await pool.execute(
                MARK_CHECKED_SQL,
                [int(row["id"]) for row in checked_rows],
                [str(row["media_type"]) for row in checked_rows],
            )
        print(
            f"result: filled={filled} duplicate_kp={duplicates} "
            f"id_taken={id_taken} low_confidence={low_confidence} "
            f"no_candidate={no_candidate} errors={errors}",
            flush=True,
        )
        if report_handle:
            report_handle.close()
            report_handle = None
        if args.report:
            print(f"report: {args.report}", flush=True)
        return 0
    finally:
        if report_handle:
            report_handle.close()
        if lock_connection is not None:
            await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()


async def daemon() -> int:
    while True:
        now = datetime.now(timezone.utc)
        next_at = next_run_at(now, RUN_AT, TIMEZONE)
        print(f"next ignored backfill: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(argparse.Namespace(
                min_year=DAILY_MIN_YEAR,
                country=DAILY_COUNTRY,
                exclude_country=DAILY_EXCLUDE_COUNTRY,
                min_popularity=DAILY_MIN_POPULARITY,
                limit=DAILY_LIMIT,
                dry_run=False,
                report=DAILY_REPORT,
            ))
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def main() -> None:
    parser = argparse.ArgumentParser(description="Retry KP search for ignored titles")
    parser.add_argument("--min-year", type=int, default=DAILY_MIN_YEAR)
    parser.add_argument("--country", default=DAILY_COUNTRY)
    parser.add_argument("--exclude-country", default="", help="Skip rows whose countries_ru contains this value")
    parser.add_argument("--min-popularity", type=float, default=DAILY_MIN_POPULARITY)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", default="")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    if args.daemon:
        sys.exit(asyncio.run(daemon()))
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
