#!/usr/bin/env python3
"""Fill TMDB person profiles for actors and directors already in the catalog.

``cast_crew.id`` is the TMDB person id, so this worker only ever writes data
for that id space.  Kinopoisk staff ids are never written here: they collide
with unrelated TMDB ids.  The worker adds birthdays, death dates, places of
birth, IMDb ids and Russian names, and never overwrites a non-empty value with
an empty one.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import asyncpg

from worker_runtime import (
    await_with_stop,
    catch_up_due,
    env_limit,
    fetch_last_successful_run_at,
    install_stop_handlers,
    local_run_date,
    mark_stale_running_failed,
    sleep_or_stop,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

TMDB_API_BASE = os.environ["TMDB_API_BASE"].rstrip("/")
TMDB_API_KEY = os.environ["TMDB_API_KEY"].strip()
TMDB_PROXY = os.environ["TMDB_PROXY"].strip() or None

LIMIT = env_limit("PEOPLE_LIMIT", 200000)
CONCURRENCY = max(1, int(os.environ["PEOPLE_CONCURRENCY"]))
RPS = max(0.5, float(os.environ["PEOPLE_RPS"]))
RECHECK_DAYS = max(1, int(os.environ["PEOPLE_RECHECK_DAYS"]))
ERROR_RECHECK_DAYS = max(1, int(os.environ.get("PEOPLE_ERROR_RECHECK_DAYS", "1")))
RUN_AT = os.environ["PEOPLE_RUN_AT"]
TIMEZONE = os.environ["PEOPLE_TIMEZONE"]
MAX_RUNTIME_MINUTES = max(10, int(os.environ["PEOPLE_MAX_RUNTIME_MINUTES"]))
JOB_NAME = "people-enrichment"
DRY_RUN_SAMPLES = max(0, int(os.environ["PEOPLE_DRY_RUN_SAMPLES"]))

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
IMDB_RE = re.compile(r"^nm\d{5,12}$")
CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")

QUEUE_SQL = """
WITH credit_counts AS (
  SELECT person_id, count(*) AS credit_count
  FROM movie_cast
  GROUP BY person_id
)
SELECT c.id, c.name_ru, c.name_en, c.birth_date, c.imdb_id,
       c.tmdb_person_checked_at, COALESCE(cc.credit_count, 0) AS credit_count
FROM cast_crew c
LEFT JOIN credit_counts cc ON cc.person_id = c.id
WHERE c.tmdb_person_checked_at IS NULL
   OR c.tmdb_person_checked_at < NOW() - CASE
        WHEN c.tmdb_person_status = 'error' THEN ($3::int * INTERVAL '1 day')
        ELSE ($2::int * INTERVAL '1 day')
      END
ORDER BY (c.tmdb_person_checked_at IS NOT NULL),
         COALESCE(cc.credit_count, 0) DESC,
         c.id
LIMIT $1
"""

UPDATE_SQL = """
UPDATE cast_crew SET
  name_ru = CASE
    WHEN $2::text IS NULL THEN name_ru
    WHEN NULLIF(name_ru, '') IS NULL THEN $2::text
    WHEN name_ru ~ '[А-Яа-яЁё]' THEN name_ru
    ELSE $2::text
  END,
  birth_date = COALESCE(NULLIF(birth_date, ''), $3::text),
  death_date = COALESCE(NULLIF(death_date, ''), $4::text),
  place_of_birth = COALESCE(NULLIF(place_of_birth, ''), $5::text),
  gender = COALESCE(gender, $6::smallint),
  known_for_department = COALESCE(NULLIF(known_for_department, ''), $7::text),
  popularity = GREATEST(COALESCE(popularity, 0), COALESCE($8::real, 0)),
  imdb_id = COALESCE(NULLIF(imdb_id, ''), $9::text),
  profile_path = COALESCE(NULLIF(profile_path, ''), $10::text),
  tmdb_person_checked_at = NOW(),
  tmdb_person_status = $11::varchar(20)
WHERE id = $1
"""

MARK_SQL = """
UPDATE cast_crew
SET tmdb_person_checked_at = NOW(),
    tmdb_person_status = $2::varchar(20)
WHERE id = $1
"""

logger = logging.getLogger("people-enrichment")


class RateLimiter:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(0.1, rps)
        self.lock = asyncio.Lock()
        self.next_at = 0.0

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = self.next_at - now
            if delay > 0:
                await asyncio.sleep(delay)
                now = time.monotonic()
            self.next_at = max(self.next_at, now) + self.interval


def text(value: Any) -> Optional[str]:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def valid_date(value: Any) -> Optional[str]:
    result = text(value)
    if not result or not DATE_RE.match(result[:10]):
        return None
    try:
        datetime.strptime(result[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return result[:10]


def image_url(value: Any) -> Optional[str]:
    result = text(value)
    if not result:
        return None
    if result.startswith("http://") or result.startswith("https://"):
        return result
    if result.startswith("/"):
        return f"{os.environ['TMDB_IMAGE_BASE']}{result}"
    return None


def parse_person(payload: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return None
    person_id = payload.get("id")
    if not isinstance(person_id, int) or person_id <= 0:
        return None
    name = text(payload.get("name"))
    external = payload.get("external_ids") if isinstance(payload.get("external_ids"), Mapping) else {}
    imdb_id = text(external.get("imdb_id"))
    if imdb_id and not IMDB_RE.match(imdb_id):
        imdb_id = None
    gender = payload.get("gender")
    gender = gender if isinstance(gender, int) and 0 <= gender <= 3 else None
    popularity = payload.get("popularity")
    try:
        popularity = float(popularity) if popularity is not None else None
    except (TypeError, ValueError):
        popularity = None
    if popularity is not None and popularity < 0:
        popularity = None
    return {
        "id": person_id,
        "name_ru": name if name and CYRILLIC_RE.search(name) else None,
        "birth_date": valid_date(payload.get("birthday")),
        "death_date": valid_date(payload.get("deathday")),
        "place_of_birth": text(payload.get("place_of_birth")),
        "gender": gender,
        "known_for_department": text(payload.get("known_for_department")),
        "popularity": popularity,
        "imdb_id": imdb_id,
        "profile_path": image_url(payload.get("profile_path")),
    }


async def fetch_person(
    session: aiohttp.ClientSession,
    person_id: int,
    limiter: RateLimiter,
) -> tuple[Optional[Mapping[str, Any]], Optional[int]]:
    for attempt in range(3):
        await limiter.wait()
        try:
            async with session.get(
                f"{TMDB_API_BASE}/person/{person_id}",
                params={
                    "api_key": TMDB_API_KEY,
                    "language": "ru-RU",
                    "append_to_response": "external_ids",
                },
                proxy=TMDB_PROXY,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as response:
                if response.status == 404:
                    return None, 404
                if response.status in (401, 403):
                    return None, response.status
                if response.status == 429:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
                    await asyncio.sleep(min(30.0, max(1.0, delay)))
                    continue
                if response.status >= 500:
                    await asyncio.sleep(min(30.0, 2 ** attempt))
                    continue
                if response.status != 200:
                    return None, response.status
                data = await response.json(content_type=None)
                return (data if isinstance(data, Mapping) else None), response.status
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            logger.debug("TMDB person request failed (%s): %s", attempt + 1, error)
            await asyncio.sleep(min(30.0, 2 ** attempt))
    return None, None


async def record_job_run(pool: asyncpg.Pool, status: str, error_message: Optional[str] = None) -> None:
    run_date = local_run_date(TIMEZONE)
    async with pool.acquire() as connection:
        await connection.execute(
            """
            INSERT INTO scheduled_job_runs
              (job_name, run_date, status, started_at, finished_at, error_message)
            VALUES ($1, $2, $3, NOW(),
                    CASE WHEN $3 = 'running' THEN NULL ELSE NOW() END, $4)
            ON CONFLICT (job_name, run_date) DO UPDATE SET
              status = EXCLUDED.status,
              started_at = CASE WHEN EXCLUDED.status = 'running' THEN NOW() ELSE scheduled_job_runs.started_at END,
              finished_at = EXCLUDED.finished_at,
              error_message = EXCLUDED.error_message
            """,
            JOB_NAME,
            run_date,
            status,
            error_message,
        )


def compact(value: Any, limit: int = 100) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else f"{value[:limit]}…"
    return value


async def process_person(
    row: Mapping[str, Any],
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    limiter: RateLimiter,
    stats: Counter,
    dry_run: bool,
    deadline: float,
) -> None:
    if time.monotonic() >= deadline:
        stats["stopped"] += 1
        return
    async with semaphore:
        payload, status = await fetch_person(session, int(row["id"]), limiter)
        if status == 404:
            stats["not_found"] += 1
            if not dry_run:
                async with pool.acquire() as connection:
                    await connection.execute(MARK_SQL, row["id"], "not_found")
            return
        if status in (401, 403):
            stats["auth_errors"] += 1
            return
        person = parse_person(payload) if payload else None
        if person is None:
            stats["errors"] += 1
            if not dry_run:
                async with pool.acquire() as connection:
                    await connection.execute(MARK_SQL, row["id"], "error")
            return
        stats["checked"] += 1
        if any(person.get(key) for key in (
            "name_ru", "birth_date", "death_date", "place_of_birth",
            "gender", "known_for_department", "popularity", "imdb_id", "profile_path",
        )):
            stats["changed"] += 1
        if dry_run:
            if stats["checked"] <= DRY_RUN_SAMPLES:
                logger.info("[dry-run] person %s: %s", row["id"], {k: compact(v) for k, v in person.items()})
            return
        async with pool.acquire() as connection:
            await connection.execute(
                UPDATE_SQL,
                person["id"],
                person["name_ru"],
                person["birth_date"],
                person["death_date"],
                person["place_of_birth"],
                person["gender"],
                person["known_for_department"],
                person["popularity"],
                person["imdb_id"],
                person["profile_path"],
                "ok",
            )


async def run_batch(limit: int, dry_run: bool) -> int:
    if not DB_PASSWORD:
        raise RuntimeError("DB_PASSWORD is required")
    if not TMDB_API_KEY:
        raise RuntimeError("TMDB_API_KEY is required")
    stats: Counter = Counter()
    limiter = RateLimiter(RPS)
    deadline = time.monotonic() + MAX_RUNTIME_MINUTES * 60
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=2,
        max_size=max(4, CONCURRENCY + 4),
        server_settings={"application_name": "people-enrichment"},
    )
    session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=CONCURRENCY + 4),
        headers={"Accept": "application/json"},
    )
    try:
        if not dry_run:
            await mark_stale_running_failed(pool, JOB_NAME)
            await record_job_run(pool, "running")
        async with pool.acquire() as connection:
            rows = await connection.fetch(
                QUEUE_SQL, limit, RECHECK_DAYS, ERROR_RECHECK_DAYS,
            )
        logger.info(
            "People enrichment: %s queued (limit %s, rps %s, concurrency %s, dry_run=%s)",
            len(rows), limit, RPS, CONCURRENCY, dry_run,
        )
        if rows:
            semaphore = asyncio.Semaphore(CONCURRENCY)
            for start in range(0, len(rows), 5000):
                if time.monotonic() >= deadline:
                    stats["stopped"] += len(rows) - start
                    break
                await asyncio.gather(*(
                    process_person(row, pool, session, semaphore, limiter, stats, dry_run, deadline)
                    for row in rows[start:start + 5000]
                ), return_exceptions=True)
        logger.info(
            "People enrichment done: checked=%s changed=%s not_found=%s errors=%s auth_errors=%s stopped=%s",
            stats["checked"], stats["changed"], stats["not_found"],
            stats["errors"], stats["auth_errors"], stats["stopped"],
        )
        if not dry_run:
            failed = stats["errors"] or stats["auth_errors"]
            await record_job_run(pool, "failed" if failed else "succeeded", "request errors" if failed else None)
        return 0 if not (stats["errors"] or stats["auth_errors"]) else 1
    except asyncio.CancelledError:
        if not dry_run:
            try:
                await record_job_run(pool, "failed", "interrupted by shutdown")
            except Exception as error:  # noqa: BLE001
                logger.warning("Could not record interrupted people run: %s", error)
        raise
    finally:
        await session.close()
        await pool.close()


def parse_run_time(value: str) -> tuple[int, int]:
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
    except ValueError as error:
        raise RuntimeError(f"Invalid PEOPLE_RUN_AT value: {value}") from error
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise RuntimeError(f"Invalid PEOPLE_RUN_AT value: {value}")
    return hour, minute


def next_run_at(now: datetime, hour: int, minute: int) -> datetime:
    try:
        zone = ZoneInfo(TIMEZONE)
    except ZoneInfoNotFoundError as error:
        raise RuntimeError(f"Unknown PEOPLE_TIMEZONE: {TIMEZONE}") from error
    local = now.astimezone(zone)
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


async def run(args: argparse.Namespace) -> int:
    limit = args.limit if args.limit and args.limit > 0 else LIMIT
    if args.dry_run or args.once:
        return await run_batch(limit, args.dry_run)

    hour, minute = parse_run_time(RUN_AT)
    times = [(hour, minute)]
    stop = install_stop_handlers()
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
    if catch_up_due(datetime.now(timezone.utc), times, TIMEZONE, last_success):
        logger.info("People enrichment catch-up run is due")
        try:
            await await_with_stop(run_batch(limit, False), stop)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.exception("People enrichment catch-up failed; keeping the daemon alive")
    while not stop.is_set():
        target = next_run_at(datetime.now(timezone.utc), hour, minute)
        logger.info("Next people enrichment: %s", target.isoformat())
        if await sleep_or_stop(max(1.0, (target - datetime.now(timezone.utc)).total_seconds()), stop):
            break
        try:
            await await_with_stop(run_batch(limit, False), stop)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001
            logger.exception("People enrichment failed; keeping the daemon alive")
    return 0


def main() -> None:
    logging.basicConfig(
        level=os.environ["LOG_LEVEL"].upper(),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="TMDB person enrichment worker")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--daemon", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    if not args.once and not args.daemon:
        args.once = True
    try:
        sys.exit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
