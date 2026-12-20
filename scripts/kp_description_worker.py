#!/usr/bin/env python3
"""Fill missing Russian title/description fields from Kinopoisk.

The worker is deliberately narrow:
* only rows with an existing verified Kinopoisk id are considered;
* only empty or non-Cyrillic Russian fields are replaced;
* existing Russian text is never overwritten;
* ``titles.updated_at`` is not touched;
* each successful/404 response marks ``kp_description_checked_at`` so the row
  leaves the queue even when Kinopoisk has no Russian text.

Default budget is 5000 detail requests per day, which matches the project's
single Kinopoisk key.  The worker runs at 07:00 Europe/Minsk by default.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import aiohttp
import asyncpg

from cache_invalidation import invalidate_title_caches
from image_validation import clean_image_map, valid_image_url
from imdb_dataset import next_run_at, next_weekday_run_at
from mapping_validation import validate_kp_details
from text_validation import russian_text
from provider_quota import (
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
    reserve_kp,
)

logger = logging.getLogger("kp_description_worker")

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

KP_API_BASE = os.environ["KP_API_BASE"].rstrip("/")
from provider_keys import kp_api_keys  # noqa: E402
from worker_runtime import (  # noqa: E402
    await_with_stop,
    catch_up_due,
    fetch_last_successful_run_at,
    install_stop_handlers,
    local_run_date,
    mark_stale_running_failed,
    parse_run_times,
    sleep_or_stop,
)

KP_KEYS = kp_api_keys()
KP_RPS = max(0.5, float(os.environ["KP_DESCRIPTION_RPS"]))
KP_LIMIT = max(1, int(os.environ["KP_DESCRIPTION_LIMIT"]))
RUN_AT = os.environ["KP_DESCRIPTION_RUN_AT"]
TIMEZONE = os.environ["KP_DESCRIPTION_TIMEZONE"]
WEEKDAY = int(os.environ["KP_DESCRIPTION_WEEKDAY"])
JOB_NAME = "kp-description-backfill"

CANDIDATE_SQL = """
SELECT id, media_type, kp_id, imdb_id, title_ru, title_en, original_title, year
FROM titles
WHERE tmdb_status IN ('done', 'ignored')
  AND kp_id IS NOT NULL
  AND kp_status = 'done'
  AND COALESCE(mapping_status, '') IN ('', 'verified')
  AND kp_description_checked_at IS NULL
  AND (
    overview_ru IS NULL OR btrim(overview_ru) = '' OR overview_ru !~ '[А-Яа-яЁё]'
    OR title_ru IS NULL OR btrim(title_ru) = '' OR title_ru !~ '[А-Яа-яЁё]'
  )
ORDER BY popularity DESC NULLS LAST, id
LIMIT $1
"""

UPDATE_SQL = """
UPDATE titles
SET title_ru = CASE
      WHEN (title_ru IS NULL OR btrim(title_ru) = '' OR title_ru !~ '[А-Яа-яЁё]')
       AND $1 ~ '[А-Яа-яЁё]' THEN $1
      ELSE title_ru
    END,
    overview_ru = CASE
      WHEN (overview_ru IS NULL OR btrim(overview_ru) = '' OR overview_ru !~ '[А-Яа-яЁё]')
       AND $2 ~ '[А-Яа-яЁё]' THEN $2
      ELSE overview_ru
    END,
    short_description_ru = CASE
      WHEN (short_description_ru IS NULL OR btrim(short_description_ru) = '' OR short_description_ru !~ '[А-Яа-яЁё]')
       AND $3 ~ '[А-Яа-яЁё]' THEN $3
      ELSE short_description_ru
    END,
    tagline_ru = CASE
      WHEN (tagline_ru IS NULL OR btrim(tagline_ru) = '' OR tagline_ru !~ '[А-Яа-яЁё]')
       AND $4 ~ '[А-Яа-яЁё]' THEN $4
      ELSE tagline_ru
    END,
    kp_images = CASE WHEN $8::jsonb <> '{}'::jsonb THEN $8::jsonb ELSE kp_images END,
    cover_url = CASE WHEN $9::text IS NOT NULL THEN $9::text ELSE cover_url END,
    logo_url = CASE WHEN $10::text IS NOT NULL THEN $10::text ELSE logo_url END,
    kp_description_checked_at = NOW()
WHERE id = $5 AND media_type = $6
  AND kp_id = $7
"""


def pool_kwargs() -> Dict[str, Any]:
    return {
        "host": DB_HOST,
        "port": DB_PORT,
        "user": DB_USER,
        "password": DB_PASSWORD,
        "database": DB_NAME,
        "min_size": 1,
        "max_size": 4,
        "server_settings": {"application_name": "kp-description-worker"},
    }


async def record_job_run(pool: asyncpg.Pool, status: str, error: Optional[str] = None) -> None:
    run_date = local_run_date(TIMEZONE)
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO scheduled_job_runs
              (job_name, run_date, status, started_at, finished_at, error_message)
            VALUES ($1, $2, $3, NOW(),
                    CASE WHEN $3 = 'running' THEN NULL ELSE NOW() END, $4)
            ON CONFLICT (job_name, run_date) DO UPDATE SET
              status = EXCLUDED.status,
              started_at = CASE
                WHEN EXCLUDED.status = 'running' THEN NOW()
                ELSE scheduled_job_runs.started_at
              END,
              finished_at = EXCLUDED.finished_at,
              error_message = EXCLUDED.error_message
            """,
            JOB_NAME,
            run_date,
            status,
            (error or "")[:2000] or None,
        )


async def fetch_details(
    session: aiohttp.ClientSession,
    kp_id: int,
    key: str,
) -> tuple[Optional[Dict[str, Any]], Optional[int]]:
    url = f"{KP_API_BASE}/api/v2.2/films/{kp_id}"
    headers = {"X-API-KEY": key, "Accept": "application/json"}
    try:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as response:
            if response.status != 200:
                return None, response.status
            data = await response.json(content_type=None)
            return data if isinstance(data, dict) else None, 200
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        logger.warning("KP request failed for %s: %s", kp_id, error)
        return None, None


async def run_once(limit: int, dry_run: bool = False) -> int:
    if not KP_KEYS:
        logger.error("KP_API_KEY/KP_API_KEYS is not configured")
        return 1

    pool = await asyncpg.create_pool(**pool_kwargs())
    started = time.monotonic()
    checked = updated = not_found = skipped = invalid = 0
    key_index = 0
    fatal = False
    lock_connection = None
    try:
        lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
        if lock_connection is None:
            logger.info("Another KP job is running; skipping description backfill")
            return 0
        if not dry_run:
            await mark_stale_running_failed(pool, JOB_NAME)
            await record_job_run(pool, "running")
        async with pool.acquire() as conn:
            rows = await conn.fetch(CANDIDATE_SQL, limit)
        logger.info("Kinopoisk description queue: %s rows (limit %s)", len(rows), limit)

        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for position, row in enumerate(rows, 1):
                try:
                    await reserve_kp(pool)
                except KpBudgetExhausted as error:
                    logger.info("%s; stopping this batch", error)
                    break
                await asyncio.sleep(1.0 / KP_RPS)
                key = KP_KEYS[key_index % len(KP_KEYS)]
                details, status = await fetch_details(session, int(row["kp_id"]), key)
                if status in (401, 403):
                    logger.error(
                        "Kinopoisk key rejected (HTTP %s); stopping this batch", status
                    )
                    fatal = True
                    break
                if status in (400, 402, 429):
                    skipped += 1
                    logger.warning(
                        "Kinopoisk request for kp=%s skipped (HTTP %s)",
                        row["kp_id"], status,
                    )
                    await asyncio.sleep(1.0 if status == 429 else 0.2)
                    continue
                if details is None:
                    if status == 404:
                        not_found += 1
                        if not dry_run:
                            async with pool.acquire() as conn:
                                await conn.execute(
                                    "UPDATE titles SET kp_description_checked_at=NOW() WHERE id=$1 AND media_type=$2 AND kp_id=$3",
                                    row["id"], row["media_type"], row["kp_id"],
                                )
                    else:
                        skipped += 1
                    continue

                title_ru = russian_text(details.get("nameRu"))
                overview_ru = russian_text(details.get("description"))
                short_ru = russian_text(details.get("shortDescription"))
                tagline_ru = russian_text(details.get("slogan"))
                valid, reason = validate_kp_details(
                    details,
                    row["media_type"],
                    row["imdb_id"],
                    row["year"],
                    row["title_ru"],
                    row["original_title"],
                )
                if not valid:
                    invalid += 1
                    logger.warning(
                        "Kinopoisk mapping rejected for %s/%s (kp=%s): %s",
                        row["media_type"], row["id"], row["kp_id"], reason,
                    )
                    if not dry_run:
                        async with pool.acquire() as conn:
                            await conn.execute(
                                "UPDATE titles SET kp_description_checked_at=NOW() WHERE id=$1 AND media_type=$2 AND kp_id=$3",
                                row["id"], row["media_type"], row["kp_id"],
                            )
                    continue
                checked += 1
                if dry_run:
                    if title_ru or overview_ru or short_ru or tagline_ru:
                        updated += 1
                    continue
                kp_images = json.dumps(clean_image_map({
                    "poster": details.get("posterUrl"),
                    "poster_preview": details.get("posterUrlPreview"),
                    "cover": details.get("coverUrl"),
                    "logo": details.get("logoUrl"),
                }))
                kp_cover = valid_image_url(details.get("coverUrl"))
                kp_logo = valid_image_url(details.get("logoUrl"))
                async with pool.acquire() as conn:
                    result = await conn.execute(
                        UPDATE_SQL,
                        title_ru,
                        overview_ru,
                        short_ru,
                        tagline_ru,
                        row["id"],
                        row["media_type"],
                        row["kp_id"],
                        kp_images,
                        kp_cover,
                        kp_logo,
                    )
                    if result.endswith(" 1"):
                        updated += 1
                        await invalidate_title_caches(conn, row["media_type"], int(row["id"]))
                if position % 500 == 0:
                    logger.info(
                        "Kinopoisk backfill progress: %s/%s, updated=%s, not_found=%s, skipped=%s, invalid=%s",
                        position, len(rows), updated, not_found, skipped, invalid,
                    )

        if not dry_run:
            note = (
                f"checked={checked} updated={updated} not_found={not_found} "
                f"skipped={skipped} invalid={invalid}"
            )
            await record_job_run(pool, "failed" if fatal else "succeeded", note)
        logger.info(
            "Kinopoisk description backfill done in %.1fs: checked=%s updated=%s not_found=%s skipped=%s invalid=%s",
            time.monotonic() - started, checked, updated, not_found, skipped, invalid,
        )
        return 1 if fatal else 0
    except asyncio.CancelledError:
        if not dry_run:
            try:
                await record_job_run(pool, "failed", "interrupted by shutdown")
            except Exception:  # noqa: BLE001
                logger.exception("Could not record interrupted description run")
        raise
    except Exception as error:  # noqa: BLE001
        logger.exception("Kinopoisk description backfill failed")
        if not dry_run:
            try:
                await record_job_run(pool, "failed", str(error))
            except Exception:  # noqa: BLE001
                logger.exception("Could not record the failed job run")
        return 1
    finally:
        if lock_connection is not None:
            await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()


async def daemon() -> int:
    stop = install_stop_handlers()
    times = parse_run_times(RUN_AT)
    weekly_weekday = WEEKDAY if WEEKDAY >= 0 else None
    last_success = None
    try:
        connection = await asyncpg.connect(
            host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
        )
        try:
            last_success = await fetch_last_successful_run_at(connection, JOB_NAME)
        finally:
            await connection.close()
    except Exception as error:  # noqa: BLE001
        logger.warning("Catch-up check failed: %s", error)
    if catch_up_due(datetime.now(timezone.utc), times, TIMEZONE, last_success, weekday=weekly_weekday):
        logger.info("Kinopoisk description catch-up run is due")
        try:
            await await_with_stop(run_once(KP_LIMIT), stop)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.exception("Kinopoisk description catch-up failed; keeping daemon alive")
    while not stop.is_set():
        if WEEKDAY < 0:
            next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
            logger.info("Next Kinopoisk description backfill: %s (daily %s %s)", next_at.isoformat(), RUN_AT, TIMEZONE)
        else:
            next_at = next_weekday_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE, WEEKDAY)
            logger.info("Next Kinopoisk description backfill: %s (weekly, weekday=%s %s %s)", next_at.isoformat(), WEEKDAY, RUN_AT, TIMEZONE)
        if await sleep_or_stop(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()), stop):
            break
        try:
            await await_with_stop(run_once(KP_LIMIT), stop)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001
            logger.exception("Kinopoisk description backfill failed; keeping daemon alive")
    return 0


def main() -> None:
    logging.basicConfig(
        level=os.environ["LOG_LEVEL"].upper(),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="Kinopoisk Russian description backfill")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one batch and exit")
    mode.add_argument("--daemon", action="store_true", help="Run daily at KP_DESCRIPTION_RUN_AT")
    parser.add_argument("--limit", type=int, default=0, help="Override the daily batch size")
    parser.add_argument("--dry-run", action="store_true", help="Report without writing")
    args = parser.parse_args()
    limit = args.limit if args.limit > 0 else KP_LIMIT
    try:
        if args.daemon and not args.dry_run:
            sys.exit(asyncio.run(daemon()))
        sys.exit(asyncio.run(run_once(limit, args.dry_run)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
