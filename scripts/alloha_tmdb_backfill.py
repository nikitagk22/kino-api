#!/usr/bin/env python3
"""Fill missing Kinopoisk ids through the Alloha TMDB lookup.

Alloha's ``/v2/movies/tmdb/{id}`` response contains the same compact card as
the full catalog.  For every local TMDB title without a KP id we ask Alloha
once and apply the card through the conservative importer:

* the incoming TMDB id must match the local row;
* a conflicting IMDb id is rejected;
* title/year/type are checked before the id is written;
* an existing KP id is never overwritten.

This is the high-yield counterpart to the keyword backfill: it does not need a
search query and works for rows with a TMDB id even when IMDb is missing.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.alloha_bulk_import import (  # noqa: E402
    APBUGALL_TOKEN,
    FILLED_KP,
    REPORT_FIELDS,
    RateLimiter,
    parse_item,
    process_item,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
DETAILS_URL = os.environ["APBUGALL_DETAILS_URL"].rstrip("/")
LIMIT = max(0, int(os.environ["ALLOHA_TMDB_LIMIT"]))
# The provider allows 120 requests per minute per token and 200 per IP.  The
# token is shared with the torrent GitHub Actions, so leave headroom below the
# 120/min ceiling.  The run starts after the torrent full update and finishes
# before its next 02:00 UTC job.
RPS = max(0.1, float(os.environ["ALLOHA_TMDB_RPS"]))
RECHECK_DAYS = max(1, int(os.environ["ALLOHA_TMDB_RECHECK_DAYS"]))
RUN_AT = os.environ["ALLOHA_TMDB_RUN_AT"]
TIMEZONE = os.environ["ALLOHA_TMDB_TIMEZONE"]
JOB_NAME = "alloha-tmdb-backfill"
PROVIDER_RETRY_LIMIT = 2
PROVIDER_RETRY_WAIT_SEC = 60.0
PROVIDER_MAX_WAIT_SEC = 120.0

logger = logging.getLogger("alloha-tmdb-backfill")


def retry_after_seconds(headers: Any, now: Optional[float] = None) -> float:
    """Read Retry-After / X-RateLimit-Reset from a 429 response."""
    now = time.time() if now is None else now
    if headers is not None:
        raw = headers.get("Retry-After")
        if raw:
            try:
                return max(1.0, float(raw))
            except (TypeError, ValueError):
                pass
        raw = headers.get("X-RateLimit-Reset")
        if raw:
            try:
                return max(1.0, float(raw) - now)
            except (TypeError, ValueError):
                pass
    return PROVIDER_RETRY_WAIT_SEC


def retry_provider_failure(status: Optional[int], attempt: int) -> bool:
    """Retry only a rate limit, and only a bounded number of times."""
    return status == 429 and attempt < PROVIDER_RETRY_LIMIT


def detail_status_is_missing(status: int) -> bool:
    """A per-title 4xx means "no card", not a provider outage."""
    return 400 <= status < 500 and status not in (401, 403, 429)

TARGETS_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year, imdb_id, popularity
FROM titles
WHERE id > 0
  AND tmdb_status IN ('done', 'ignored')
  AND kp_id IS NULL
  AND (
    alloha_tmdb_checked_at IS NULL
    OR alloha_tmdb_checked_at < NOW() - CASE
         WHEN alloha_tmdb_status = 'error' THEN INTERVAL '7 days'
         ELSE ($2::int * INTERVAL '1 day')
       END
  )
ORDER BY alloha_tmdb_checked_at NULLS FIRST, popularity DESC NULLS LAST, id
LIMIT $1
"""

MARK_ATTEMPT_SQL = """
UPDATE titles
SET alloha_tmdb_checked_at = NOW(),
    alloha_tmdb_status = $3::varchar(20)
WHERE id = $1 AND media_type = $2
"""


async def invalidate_title_cache(pool, tmdb_id: int, media_type: str) -> None:
    """Drop cached title payloads after a KP id or mapping status changes."""
    await pool.execute(
        "DELETE FROM api_response_cache WHERE cache_key LIKE $1",
        f"title:{media_type}:{tmdb_id}:%",
    )


def detail_items(payload: Any) -> List[Dict[str, Any]]:
    """Parse a ``/v2/movies/tmdb/{id}`` payload into catalog items."""
    data = payload.get("data") if isinstance(payload, dict) else payload
    entries = data if isinstance(data, list) else [data]
    items: List[Dict[str, Any]] = []
    for entry in entries:
        item = parse_item(entry)
        if item is not None:
            items.append(item)
    return items


async def fetch_details(
    session: aiohttp.ClientSession,
    tmdb_id: int,
    token: str,
    limiter: RateLimiter,
) -> Optional[Dict[str, Any]]:
    await limiter.wait()
    try:
        async with session.get(
            f"{DETAILS_URL}/{tmdb_id}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=20,
        ) as response:
            if response.status == 200:
                payload = await response.json(content_type=None)
                return payload if isinstance(payload, dict) else None
            if response.status in (401, 403, 429):
                return {
                    "_failed": True,
                    "_status": response.status,
                    "_retry_after": retry_after_seconds(response.headers),
                }
            if detail_status_is_missing(response.status):
                return None
            return {"_failed": True, "_status": response.status}
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return {"_failed": True, "_status": None}


async def run(args: argparse.Namespace) -> int:
    token = (getattr(args, "token", None) or APBUGALL_TOKEN).strip()
    if not token:
        print("APBUGALL_TOKEN is not set", file=sys.stderr, flush=True)
        return 2

    limiter = RateLimiter(float(getattr(args, "rps", RPS) or RPS))
    limit = max(0, int(getattr(args, "limit", 0) or LIMIT))
    dry_run = bool(getattr(args, "dry_run", False))
    report_path = getattr(args, "report", "") or ""

    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "alloha-tmdb-backfill"},
    )
    counts: Counter[str] = Counter()
    report_handle = None
    writer = None
    try:
        rows = [dict(row) for row in await pool.fetch(TARGETS_SQL, limit, RECHECK_DAYS)]
        print(f"targets: {len(rows)}", flush=True)
        if report_path:
            report_handle = open(report_path, "w", newline="", encoding="utf-8")
            writer = csv.DictWriter(report_handle, fieldnames=REPORT_FIELDS)
            writer.writeheader()
            report_handle.flush()

        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            stop_run = False
            for position, row in enumerate(rows, 1):
                attempt = 0
                while True:
                    payload = await fetch_details(session, int(row["id"]), token, limiter)
                    if not (payload and payload.get("_failed")):
                        break
                    status = payload.get("_status")
                    if retry_provider_failure(status, attempt):
                        attempt += 1
                        counts["rate_limited"] += 1
                        wait = float(payload.get("_retry_after") or PROVIDER_RETRY_WAIT_SEC)
                        if wait > PROVIDER_MAX_WAIT_SEC:
                            counts["provider_failed"] += 1
                            print(
                                f"provider rate limited at {row['id']}/{row['media_type']} "
                                f"(HTTP {status}, retry after {wait:.0f}s); stopping",
                                flush=True,
                            )
                            stop_run = True
                            break
                        print(
                            f"provider rate limited at {row['id']}/{row['media_type']} "
                            f"(HTTP {status}); sleeping {wait:.0f}s",
                            flush=True,
                        )
                        await asyncio.sleep(wait)
                        continue
                    counts["provider_failed"] += 1
                    print(
                        f"provider failed at {row['id']}/{row['media_type']} "
                        f"(HTTP {status})",
                        flush=True,
                    )
                    if status in (401, 403):
                        return 2
                    stop_run = True
                    break
                if stop_run:
                    break
                items = detail_items(payload) if payload else []
                chosen = next(
                    (item for item in items if item["media_type"] == row["media_type"]),
                    None,
                )
                if chosen is None:
                    counts["not_found"] += 1
                    action, reason = "not_found", "no_card"
                else:
                    try:
                        report = await process_item(
                            pool, chosen, dry_run=dry_run, only_missing_kp=True,
                        )
                        action, reason = report["action"], report["reason"]
                        counts[action] += 1
                        if writer is not None:
                            writer.writerow({key: report.get(key, "") for key in REPORT_FIELDS})
                            report_handle.flush()
                    except Exception as error:  # noqa: BLE001
                        counts["errors"] += 1
                        action, reason = "error", str(error)[:200]
                        print(f"error {row['id']}/{row['media_type']}: {reason}", flush=True)
                if not dry_run:
                    status = (
                        "filled" if action == FILLED_KP
                        else "not_found" if action == "not_found"
                        else "error" if action == "error"
                        else "skipped"
                    )
                    await pool.execute(MARK_ATTEMPT_SQL, row["id"], row["media_type"], status)
                    if action == FILLED_KP:
                        await invalidate_title_cache(pool, row["id"], row["media_type"])
                if action == FILLED_KP:
                    print(
                        f"filled {row['id']}/{row['media_type']} "
                        f"kp={chosen.get('kp_id')} {chosen.get('name') or ''}",
                        flush=True,
                    )
                if position % 500 == 0:
                    print(f"progress {position}/{len(rows)}: {dict(counts)}", flush=True)
    finally:
        if report_handle is not None:
            report_handle.close()
        await pool.close()

    print(
        "result: "
        f"filled={counts[FILLED_KP]} not_found={counts['not_found']} "
        f"provider_failed={counts['provider_failed']} "
        f"rate_limited={counts['rate_limited']} "
        f"skipped={counts['skipped']} duplicate_kp={counts['duplicate_kp']} "
        f"imdb_mismatch={counts['imdb_mismatch']} tmdb_mismatch={counts['tmdb_mismatch']} "
        f"errors={counts['errors']}",
        flush=True,
    )
    if report_path:
        print(f"report: {report_path}", flush=True)
    return 0


def parse_run_time(value: str) -> tuple[int, int]:
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
    except ValueError as error:
        raise RuntimeError(f"Invalid ALLOHA_TMDB_RUN_AT value: {value}") from error
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise RuntimeError(f"Invalid ALLOHA_TMDB_RUN_AT value: {value}")
    return hour, minute


def next_run_at(now: datetime, hour: int, minute: int, timezone_name: str) -> datetime:
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise RuntimeError(f"Unknown ALLOHA_TMDB_TIMEZONE: {timezone_name}") from error
    local = now.astimezone(zone)
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


async def run_daemon(args: argparse.Namespace) -> int:
    hour, minute = parse_run_time(getattr(args, "run_at", None) or RUN_AT)
    timezone_name = getattr(args, "timezone", None) or TIMEZONE
    while True:
        target = next_run_at(datetime.now(timezone.utc), hour, minute, timezone_name)
        logger.info("Next Alloha TMDB backfill: %s", target.isoformat())
        await asyncio.sleep(max(1.0, (target - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception:  # noqa: BLE001
            logger.exception("Alloha TMDB backfill failed; keeping the daemon alive")


def main() -> None:
    logging.basicConfig(
        level=os.environ["LOG_LEVEL"].upper(),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--rps", type=float, default=RPS)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--run-at", default="")
    parser.add_argument("--timezone", default="")
    args = parser.parse_args()
    if args.daemon:
        sys.exit(asyncio.run(run_daemon(args)))
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
