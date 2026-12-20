#!/usr/bin/env python3
"""Daily sync of the official IMDb non-commercial datasets.

Source: https://datasets.imdbws.com/

The sync is deliberately additive and conservative:

* ``episodes.imdb_id`` is filled only when it is NULL;
* ``episodes.rating_imdb`` is written only for ``0 < rating <= 10``;
* ``item_title_aliases`` is insert-only;
* nothing is deleted and ``titles.updated_at`` is never touched;
* talk, news and reality formats are not episode-mapped: their episode
  ordering often differs between TMDB and IMDb, so OMDb remains the source
  for those ratings;
* by default a season is mapped only when every TMDB episode number has a
  matching IMDb episode, so a missing or offset episode cannot silently receive
  a wrong rating.

Files are downloaded to ``IMDB_DATASET_DIR`` and removed after a successful
run unless ``IMDB_DATASET_KEEP_FILES=true``.  ``title.akas.tsv.gz`` is shared
with ``scripts/resolve_imdb_ids.py``: it is kept by default
(``IMDB_DATASET_KEEP_AKAS=true``) and reused when it is younger than
``IMDB_DATASET_AKAS_REUSE_HOURS`` (26 hours by default), so the same ~500 MB
file is not downloaded twice.  Rows are loaded into UNLOGGED staging tables
and the live tables are updated in short, idempotent transactions.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import logging
import os
import sys
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import aiohttp
import asyncpg

from cache_invalidation import invalidate_title_caches_many  # noqa: E402
from worker_runtime import (
    await_with_stop,
    install_stop_handlers,
    local_run_date,
    mark_stale_running_failed,
    sleep_or_stop,
)
from imdb_dataset import (
    AKAS_COLUMNS,
    EPISODE_COLUMNS,
    MAX_EPISODE_NUMBER,
    RATINGS_COLUMNS,
    catch_up_due,
    dataset_is_fresh,
    interval_due,
    next_run_at,
    parse_akas_row,
    parse_episode_row,
    parse_imdb_id,
    parse_rating_row,
    season_is_covered,
    split_header,
    validate_header,
)

logger = logging.getLogger("imdb_dataset_worker")

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

DATASET_BASE_URL = os.environ["IMDB_DATASET_BASE_URL"].rstrip("/")
DATASET_DIR = Path(os.environ["IMDB_DATASET_DIR"])
RUN_AT = os.environ["IMDB_DATASET_RUN_AT"]
TIMEZONE = os.environ["IMDB_DATASET_TIMEZONE"]
AKAS_ENABLED = os.environ["IMDB_DATASET_AKAS_ENABLED"].strip().lower() in (
    "1", "true", "yes", "on",
)
TITLE_RATINGS_ENABLED = os.environ["IMDB_DATASET_TITLE_RATINGS_ENABLED"].strip().lower() in ("1", "true", "yes", "on")
REQUIRE_COVERAGE = os.environ["IMDB_DATASET_REQUIRE_SEASON_COVERAGE"].strip().lower() in ("1", "true", "yes", "on")
KEEP_FILES = os.environ["IMDB_DATASET_KEEP_FILES"].strip().lower() in (
    "1", "true", "yes", "on",
)
KEEP_AKAS = os.environ["IMDB_DATASET_KEEP_AKAS"].strip().lower() in (
    "1", "true", "yes", "on",
)
# The resolver downloads the same file daily.  Reusing a file up to 26 hours
# old lets the weekly alias import skip its own 500 MB download even when the
# resolver last ran the previous morning.
AKAS_REUSE_HOURS = max(1.0, float(os.environ["IMDB_DATASET_AKAS_REUSE_HOURS"]))
BATCH_SIZE = max(1000, int(os.environ["IMDB_DATASET_BATCH_SIZE"]))
CATCH_UP_MINUTES = max(0, int(os.environ["IMDB_DATASET_CATCH_UP_MINUTES"]))
AKAS_INTERVAL_DAYS = max(0, int(os.environ["IMDB_DATASET_AKAS_INTERVAL_DAYS"]))
AKAS_STATE_KEY = "akas_last_run"

JOB_NAME = "imdb-dataset-sync"
USER_AGENT = "kino-api-imdb-dataset-worker/1.0"

# Conservative guards against a truncated download or an unexpected schema.
@dataclass(frozen=True)
class DatasetSpec:
    name: str
    columns: Tuple[str, ...]
    min_bytes: int
    min_file_rows: int


DATASETS = {
    "ratings": DatasetSpec("title.ratings.tsv.gz", RATINGS_COLUMNS, 3_000_000, 1_000_000),
    "episodes": DatasetSpec("title.episode.tsv.gz", EPISODE_COLUMNS, 20_000_000, 5_000_000),
    "akas": DatasetSpec("title.akas.tsv.gz", AKAS_COLUMNS, 100_000_000, 10_000_000),
}

MIN_FULL_RATINGS_ROWS = 1_000_000
MIN_FULL_EPISODE_ROWS = 100_000
MIN_FULL_AKAS_ROWS = 10_000


@dataclass
class DownloadInfo:
    name: str
    path: Path
    bytes: int
    last_modified: str
    elapsed: float
    reused: bool = False


@dataclass
class FileStats:
    name: str
    total_rows: int = 0
    valid_rows: int = 0
    skipped_rows: int = 0
    elapsed: float = 0.0


@dataclass
class EligibleTitle:
    id: int
    media_type: str
    imdb_id: str
    popularity: float = 0.0


@dataclass
class SyncResult:
    status: str = "succeeded"
    error: Optional[str] = None
    ratings_rows: int = 0
    episode_rows: int = 0
    alias_rows: int = 0
    mapped_new: int = 0
    ratings_updated: int = 0
    title_ratings_updated: int = 0
    aliases_inserted: int = 0
    aliases_total: int = 0


def _affected(result: str) -> int:
    try:
        return int(str(result).split()[-1])
    except (IndexError, TypeError, ValueError):
        return 0


def _pool_kwargs() -> Dict[str, Any]:
    return {
        "host": DB_HOST,
        "port": DB_PORT,
        "user": DB_USER,
        "password": DB_PASSWORD,
        "database": DB_NAME,
        "min_size": 1,
        "max_size": 4,
        "server_settings": {"application_name": "imdb-dataset-worker"},
    }


async def create_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(**_pool_kwargs())


async def record_job_run(
    pool: asyncpg.Pool,
    status: str,
    error_message: Optional[str] = None,
) -> None:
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
            (error_message or "")[:2000] or None,
        )


async def fetch_eligible_titles(
    pool: asyncpg.Pool,
    only_ids: Optional[Set[str]] = None,
    limit_series: int = 0,
) -> List[EligibleTitle]:
    rows = await pool.fetch(
        """
        SELECT id, media_type, imdb_id, popularity
        FROM titles
        WHERE imdb_id ~ '^tt[0-9]{5,12}$'
          AND COALESCE(mapping_status, '') <> 'conflict'
          AND media_type = ANY($1::text[])
        ORDER BY popularity DESC NULLS LAST, id
        """,
        ["tv", "movie"],
    )
    titles = [
        EligibleTitle(
            id=row["id"],
            media_type=row["media_type"],
            imdb_id=row["imdb_id"],
            popularity=float(row["popularity"] or 0.0),
        )
        for row in rows
        if not only_ids or row["imdb_id"] in only_ids
    ]
    if limit_series > 0:
        tv = [title for title in titles if title.media_type == "tv"][:limit_series]
        titles = tv
    return titles


async def akas_due(pool: asyncpg.Pool) -> bool:
    row = await pool.fetchrow(
        "SELECT updated_at FROM imdb_dataset_state WHERE key = $1",
        AKAS_STATE_KEY,
    )
    return interval_due(
        row["updated_at"] if row else None,
        datetime.now(timezone.utc),
        AKAS_INTERVAL_DAYS,
    )


async def mark_akas_run(pool: asyncpg.Pool) -> None:
    await pool.execute(
        """
        INSERT INTO imdb_dataset_state (key, value, updated_at)
        VALUES ($1, NOW()::text, NOW())
        ON CONFLICT (key) DO UPDATE SET
          value = EXCLUDED.value,
          updated_at = EXCLUDED.updated_at
        """,
        AKAS_STATE_KEY,
    )


@contextmanager
def open_dataset(path: Path, spec: DatasetSpec) -> Iterator[Any]:
    handle = gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="")
    try:
        header = handle.readline()
        validate_header(split_header(header), spec.columns, spec.name)
        yield handle
    finally:
        handle.close()


def cached_download(
    spec: DatasetSpec,
    directory: Path,
    max_age_hours: float,
) -> Optional[DownloadInfo]:
    """Return a reusable download when the shared file is still fresh."""
    if max_age_hours <= 0:
        return None
    dest = directory / spec.name
    if not dataset_is_fresh(dest, spec.min_bytes, max_age_hours):
        return None
    stat = dest.stat()
    age_hours = max(0.0, (time.time() - stat.st_mtime) / 3600.0)
    logger.info(
        "Reusing %s (%s bytes, %.1fh old, max %sh)",
        spec.name,
        f"{stat.st_size:,}",
        age_hours,
        max_age_hours,
    )
    return DownloadInfo(
        name=spec.name,
        path=dest,
        bytes=stat.st_size,
        last_modified=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        elapsed=0.0,
        reused=True,
    )


async def download_dataset(
    session: aiohttp.ClientSession,
    spec: DatasetSpec,
    directory: Path,
    max_age_hours: float = 0.0,
) -> DownloadInfo:
    directory.mkdir(parents=True, exist_ok=True)
    cached = cached_download(spec, directory, max_age_hours)
    if cached is not None:
        return cached
    dest = directory / spec.name
    part = dest.with_name(dest.name + ".part")
    url = f"{DATASET_BASE_URL}/{spec.name}"
    started = time.monotonic()
    last_error: Optional[BaseException] = None

    for attempt in range(1, 4):
        try:
            async with session.get(
                url,
                headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
            ) as response:
                if response.status != 200:
                    raise RuntimeError(f"{spec.name}: HTTP {response.status}")
                content_length = int(response.headers.get("Content-Length") or 0)
                if content_length and content_length < spec.min_bytes:
                    raise RuntimeError(
                        f"{spec.name}: Content-Length {content_length} is below {spec.min_bytes}"
                    )
                written = 0
                with part.open("wb") as handle:
                    async for chunk in response.content.iter_chunked(1 << 20):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        written += len(chunk)
                if written < spec.min_bytes:
                    raise RuntimeError(
                        f"{spec.name}: downloaded {written} bytes, expected at least {spec.min_bytes}"
                    )
                part.replace(dest)
                elapsed = time.monotonic() - started
                logger.info(
                    "Downloaded %s: %s bytes in %.1fs (last-modified %s)",
                    spec.name,
                    written,
                    elapsed,
                    response.headers.get("Last-Modified", "unknown"),
                )
                return DownloadInfo(
                    name=spec.name,
                    path=dest,
                    bytes=written,
                    last_modified=response.headers.get("Last-Modified", ""),
                    elapsed=elapsed,
                )
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, RuntimeError) as error:
            last_error = error
            part.unlink(missing_ok=True)
            if attempt < 3:
                delay = 2 ** attempt
                logger.warning(
                    "Download %s failed (attempt %s/3): %s; retrying in %ss",
                    spec.name,
                    attempt,
                    error,
                    delay,
                )
                await asyncio.sleep(delay)
    raise RuntimeError(f"{spec.name}: download failed: {last_error}") from last_error


def cleanup_downloads(
    downloads: Dict[str, DownloadInfo],
    *,
    keep_files: bool = KEEP_FILES,
    keep_akas: bool = KEEP_AKAS,
) -> None:
    """Remove temporary datasets after a run, preserving the shared aliases."""
    if keep_files:
        return
    for key, info in downloads.items():
        if key == "akas" and keep_akas:
            continue
        info.path.unlink(missing_ok=True)


def scan_ratings(path: Path, spec: DatasetSpec) -> FileStats:
    stats = FileStats(spec.name)
    started = time.monotonic()
    with open_dataset(path, spec) as handle:
        for line in handle:
            stats.total_rows += 1
            if parse_rating_row(line) is None:
                stats.skipped_rows += 1
            else:
                stats.valid_rows += 1
            if stats.total_rows % 1_000_000 == 0:
                logger.info("%s: scanned %s rows", spec.name, f"{stats.total_rows:,}")
    stats.elapsed = time.monotonic() - started
    return stats


def scan_episodes(
    path: Path,
    spec: DatasetSpec,
    allowed_parents: Set[str],
) -> Tuple[FileStats, Counter, Dict[Tuple[str, int], int]]:
    stats = FileStats(spec.name)
    counts: Counter = Counter()
    masks: Dict[Tuple[str, int], int] = {}
    started = time.monotonic()
    with open_dataset(path, spec) as handle:
        for line in handle:
            stats.total_rows += 1
            row = parse_episode_row(line, allowed_parents)
            if row is None:
                stats.skipped_rows += 1
            else:
                stats.valid_rows += 1
                pair = (row[1], row[2])
                counts[pair] += 1
                masks[pair] = masks.get(pair, 0) | (1 << row[3])
            if stats.total_rows % 1_000_000 == 0:
                logger.info("%s: scanned %s rows", spec.name, f"{stats.total_rows:,}")
    stats.elapsed = time.monotonic() - started
    return stats, counts, masks


def scan_akas(
    path: Path,
    spec: DatasetSpec,
    allowed_ids: Set[str],
) -> Tuple[FileStats, Set[str]]:
    stats = FileStats(spec.name)
    titles: Set[str] = set()
    started = time.monotonic()
    with open_dataset(path, spec) as handle:
        for line in handle:
            stats.total_rows += 1
            row = parse_akas_row(line, allowed_ids)
            if row is None:
                stats.skipped_rows += 1
            else:
                stats.valid_rows += 1
                titles.add(row[0])
            if stats.total_rows % 5_000_000 == 0:
                logger.info("%s: scanned %s rows", spec.name, f"{stats.total_rows:,}")
    stats.elapsed = time.monotonic() - started
    return stats, titles


async def copy_ratings(pool: asyncpg.Pool, path: Path, spec: DatasetSpec) -> FileStats:
    stats = FileStats(spec.name)
    started = time.monotonic()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("TRUNCATE stg_imdb_ratings")
            batch: List[Tuple[str, float, int]] = []
            with open_dataset(path, spec) as handle:
                for line in handle:
                    stats.total_rows += 1
                    row = parse_rating_row(line)
                    if row is None:
                        stats.skipped_rows += 1
                        continue
                    stats.valid_rows += 1
                    batch.append(row)
                    if len(batch) >= BATCH_SIZE:
                        await conn.copy_records_to_table(
                            "stg_imdb_ratings",
                            records=batch,
                            columns=["tconst", "average_rating", "num_votes"],
                        )
                        batch.clear()
                    if stats.total_rows % 1_000_000 == 0:
                        logger.info("%s: loaded %s rows", spec.name, f"{stats.valid_rows:,}")
            if batch:
                await conn.copy_records_to_table(
                    "stg_imdb_ratings",
                    records=batch,
                    columns=["tconst", "average_rating", "num_votes"],
                )
        await conn.execute("ANALYZE stg_imdb_ratings")
    stats.elapsed = time.monotonic() - started
    return stats


async def copy_episodes(
    pool: asyncpg.Pool,
    path: Path,
    spec: DatasetSpec,
    allowed_parents: Set[str],
) -> Tuple[FileStats, Dict[Tuple[str, int], int]]:
    stats = FileStats(spec.name)
    masks: Dict[Tuple[str, int], int] = {}
    started = time.monotonic()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("TRUNCATE stg_imdb_episodes")
            batch: List[Tuple[str, str, int, int]] = []
            with open_dataset(path, spec) as handle:
                for line in handle:
                    stats.total_rows += 1
                    row = parse_episode_row(line, allowed_parents)
                    if row is None:
                        stats.skipped_rows += 1
                        continue
                    stats.valid_rows += 1
                    pair = (row[1], row[2])
                    masks[pair] = masks.get(pair, 0) | (1 << row[3])
                    batch.append(row)
                    if len(batch) >= BATCH_SIZE:
                        await conn.copy_records_to_table(
                            "stg_imdb_episodes",
                            records=batch,
                            columns=["tconst", "parent_tconst", "season_number", "episode_number"],
                        )
                        batch.clear()
                    if stats.total_rows % 1_000_000 == 0:
                        logger.info("%s: loaded %s rows", spec.name, f"{stats.valid_rows:,}")
            if batch:
                await conn.copy_records_to_table(
                    "stg_imdb_episodes",
                    records=batch,
                    columns=["tconst", "parent_tconst", "season_number", "episode_number"],
                )
        await conn.execute("ANALYZE stg_imdb_episodes")
    stats.elapsed = time.monotonic() - started
    return stats, masks


async def copy_akas(
    pool: asyncpg.Pool,
    path: Path,
    spec: DatasetSpec,
    allowed_ids: Set[str],
) -> FileStats:
    stats = FileStats(spec.name)
    started = time.monotonic()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("TRUNCATE stg_imdb_akas")
            batch: List[Tuple[str, str, Optional[str], Optional[str]]] = []
            with open_dataset(path, spec) as handle:
                for line in handle:
                    stats.total_rows += 1
                    row = parse_akas_row(line, allowed_ids)
                    if row is None:
                        stats.skipped_rows += 1
                        continue
                    stats.valid_rows += 1
                    batch.append(row)
                    if len(batch) >= BATCH_SIZE:
                        await conn.copy_records_to_table(
                            "stg_imdb_akas",
                            records=batch,
                            columns=["tconst", "title", "region", "language"],
                        )
                        batch.clear()
                    if stats.total_rows % 5_000_000 == 0:
                        logger.info("%s: loaded %s rows", spec.name, f"{stats.valid_rows:,}")
            if batch:
                await conn.copy_records_to_table(
                    "stg_imdb_akas",
                    records=batch,
                    columns=["tconst", "title", "region", "language"],
                )
        await conn.execute("ANALYZE stg_imdb_akas")
    stats.elapsed = time.monotonic() - started
    return stats


MAPPING_SQL_ALL = """
WITH unique_ep AS (
    SELECT DISTINCT ON (parent_tconst, season_number, episode_number)
           tconst, parent_tconst, season_number, episode_number
    FROM stg_imdb_episodes
    ORDER BY parent_tconst, season_number, episode_number, tconst
)
UPDATE episodes e
SET imdb_id = ep.tconst,
    rating_imdb = COALESCE(r.average_rating, e.rating_imdb)
FROM unique_ep ep
JOIN titles i
  ON i.imdb_id = ep.parent_tconst
 AND i.media_type = 'tv'
 AND COALESCE(i.mapping_status, '') <> 'conflict'
 AND COALESCE(i.genres_ru, '') NOT ILIKE '%Новости%'
 AND COALESCE(i.genres_ru, '') NOT ILIKE '%Ток-шоу%'
 AND COALESCE(i.genres_ru, '') NOT ILIKE '%Реалити-шоу%'
JOIN seasons s
  ON s.tmdb_id = i.id
 AND s.media_type = 'tv'
 AND s.season_number = ep.season_number
LEFT JOIN stg_imdb_ratings r
  ON r.tconst = ep.tconst
 AND r.average_rating > 0
 AND r.average_rating <= 10
WHERE e.season_id = s.id
  AND e.episode_number = ep.episode_number
  AND e.imdb_id IS NULL
RETURNING i.id, i.media_type
"""

MAPPING_SQL_COVERED = """
WITH unique_ep AS (
    SELECT DISTINCT ON (parent_tconst, season_number, episode_number)
           tconst, parent_tconst, season_number, episode_number
    FROM stg_imdb_episodes
    ORDER BY parent_tconst, season_number, episode_number, tconst
)
UPDATE episodes e
SET imdb_id = ep.tconst,
    rating_imdb = COALESCE(r.average_rating, e.rating_imdb)
FROM unique_ep ep
JOIN titles i
  ON i.imdb_id = ep.parent_tconst
 AND i.media_type = 'tv'
 AND COALESCE(i.mapping_status, '') <> 'conflict'
 AND COALESCE(i.genres_ru, '') NOT ILIKE '%Новости%'
 AND COALESCE(i.genres_ru, '') NOT ILIKE '%Ток-шоу%'
 AND COALESCE(i.genres_ru, '') NOT ILIKE '%Реалити-шоу%'
JOIN seasons s
  ON s.tmdb_id = i.id
 AND s.media_type = 'tv'
 AND s.season_number = ep.season_number
JOIN stg_imdb_covered_seasons c ON c.season_id = s.id
LEFT JOIN stg_imdb_ratings r
  ON r.tconst = ep.tconst
 AND r.average_rating > 0
 AND r.average_rating <= 10
WHERE e.season_id = s.id
  AND e.episode_number = ep.episode_number
  AND e.imdb_id IS NULL
RETURNING i.id, i.media_type
"""

RATING_UPDATE_SQL = """
UPDATE episodes e
SET rating_imdb = r.average_rating
FROM stg_imdb_ratings r, seasons s, titles i
WHERE e.imdb_id = r.tconst
  AND s.id = e.season_id
  AND i.id = s.tmdb_id
  AND i.media_type = 'tv'
  AND COALESCE(i.genres_ru, '') NOT ILIKE '%Новости%'
  AND COALESCE(i.genres_ru, '') NOT ILIKE '%Ток-шоу%'
  AND COALESCE(i.genres_ru, '') NOT ILIKE '%Реалити-шоу%'
  AND r.average_rating > 0
  AND r.average_rating <= 10
  AND e.rating_imdb IS DISTINCT FROM r.average_rating
RETURNING i.id, i.media_type
"""

TITLE_RATING_UPDATE_SQL = """
UPDATE titles i
SET rating_imdb = r.average_rating,
    votes_imdb = r.num_votes
FROM stg_imdb_ratings r
WHERE i.imdb_id = r.tconst
  AND COALESCE(i.mapping_status, '') <> 'conflict'
  AND r.average_rating > 0
  AND r.average_rating <= 10
  AND r.num_votes >= 1
  AND (i.rating_imdb IS DISTINCT FROM r.average_rating
       OR i.votes_imdb IS DISTINCT FROM r.num_votes)
RETURNING i.id, i.media_type
"""

ALIAS_INSERT_SQL = """
WITH candidates AS (
    SELECT DISTINCT i.id AS tmdb_id, i.media_type, btrim(a.title) AS alias
    FROM stg_imdb_akas a
    JOIN titles i ON i.imdb_id = a.tconst
    WHERE COALESCE(i.mapping_status, '') <> 'conflict'
      AND btrim(a.title) <> ''
      AND length(btrim(a.title)) <= 400
)
INSERT INTO item_title_aliases (tmdb_id, media_type, alias, source)
SELECT tmdb_id, media_type, alias, 'imdb'
FROM candidates
ON CONFLICT DO NOTHING
"""

ASYNC_COUNTS_SQL = """
SELECT
  (SELECT count(*) FROM episodes WHERE rating_imdb IS NOT NULL) AS episodes_with_rating,
  (SELECT count(*) FROM episodes WHERE imdb_id IS NOT NULL) AS episodes_with_imdb,
  (SELECT count(*) FROM item_title_aliases) AS aliases
"""

STAGING_COUNTS_SQL = """
SELECT
  (SELECT count(*) FROM stg_imdb_ratings) AS ratings,
  (SELECT count(*) FROM stg_imdb_episodes) AS episodes,
  (SELECT count(*) FROM stg_imdb_akas) AS akas,
  (SELECT count(*) FROM stg_imdb_covered_seasons) AS covered_seasons
"""


async def live_counts(pool: asyncpg.Pool) -> Dict[str, int]:
    row = await pool.fetchrow(ASYNC_COUNTS_SQL)
    return {
        "episodes_with_rating": int(row["episodes_with_rating"]),
        "episodes_with_imdb": int(row["episodes_with_imdb"]),
        "aliases": int(row["aliases"]),
    }


async def staging_counts(pool: asyncpg.Pool) -> Dict[str, int]:
    row = await pool.fetchrow(STAGING_COUNTS_SQL)
    return {
        "ratings": int(row["ratings"]),
        "episodes": int(row["episodes"]),
        "akas": int(row["akas"]),
        "covered_seasons": int(row["covered_seasons"]),
    }


async def apply_episode_updates(
    pool: asyncpg.Pool,
    require_coverage: bool,
) -> Tuple[int, int]:
    mapping_sql = MAPPING_SQL_COVERED if require_coverage else MAPPING_SQL_ALL
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = '45min'")
            await conn.execute("SET LOCAL lock_timeout = '30s'")
            mapped_rows = await conn.fetch(mapping_sql)
            rating_rows = await conn.fetch(RATING_UPDATE_SQL)
            touched = {
                (str(row["media_type"]), int(row["id"]))
                for row in (*mapped_rows, *rating_rows)
            }
            if touched:
                await invalidate_title_caches_many(conn, touched, tv=True)
        await conn.execute("ANALYZE episodes")
    return len(mapped_rows), len(rating_rows)


async def apply_title_ratings(pool: asyncpg.Pool) -> int:
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = '30min'")
            await conn.execute("SET LOCAL lock_timeout = '30s'")
            rows = await conn.fetch(TITLE_RATING_UPDATE_SQL)
            if rows:
                touched = {(str(row["media_type"]), int(row["id"])) for row in rows}
                await invalidate_title_caches_many(conn, touched)
            return len(rows)


async def apply_aliases(pool: asyncpg.Pool) -> int:
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = '30min'")
            await conn.execute("SET LOCAL lock_timeout = '30s'")
            return _affected(await conn.execute(ALIAS_INSERT_SQL))


async def truncate_staging(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE stg_imdb_ratings, stg_imdb_episodes, stg_imdb_akas, stg_imdb_covered_seasons"
        )


async def fetch_tmdb_season_masks(
    pool: asyncpg.Pool,
    imdb_ids: Sequence[str],
) -> Tuple[Dict[int, int], Dict[int, Tuple[str, int]]]:
    """Return ``season_id -> episode-number bitmask`` and season metadata.

    A bitmask lets the worker verify that every TMDB episode number exists in
    the matching IMDb season without a 3-million-row anti-join in PostgreSQL.
    """
    masks: Dict[int, int] = {}
    meta: Dict[int, Tuple[str, int]] = {}
    if not imdb_ids:
        return masks, meta
    async with pool.acquire() as conn:
        async with conn.transaction():
            cursor = conn.cursor(
                """
                SELECT s.id AS season_id, i.imdb_id, s.season_number, e.episode_number
                FROM titles i
                JOIN seasons s ON s.tmdb_id = i.id AND s.media_type = 'tv'
                JOIN episodes e ON e.season_id = s.id
                WHERE i.media_type = 'tv'
                  AND i.imdb_id = ANY($1::text[])
                  AND COALESCE(i.mapping_status, '') <> 'conflict'
                  AND COALESCE(i.genres_ru, '') NOT ILIKE '%Новости%'
                  AND COALESCE(i.genres_ru, '') NOT ILIKE '%Ток-шоу%'
                  AND COALESCE(i.genres_ru, '') NOT ILIKE '%Реалити-шоу%'
                  AND s.season_number > 0
                  AND e.episode_number > 0
                """,
                list(imdb_ids),
                prefetch=5000,
            )
            async for row in cursor:
                season_id = int(row["season_id"])
                episode_number = int(row["episode_number"])
                if episode_number > MAX_EPISODE_NUMBER:
                    continue
                masks[season_id] = masks.get(season_id, 0) | (1 << episode_number)
                meta[season_id] = (row["imdb_id"], int(row["season_number"]))
    return masks, meta


async def populate_covered_seasons(
    pool: asyncpg.Pool,
    imdb_ids: Sequence[str],
    imdb_masks: Dict[Tuple[str, int], int],
) -> Tuple[int, int]:
    """Fill ``stg_imdb_covered_seasons`` from TMDB and IMDb episode bitmasks."""
    tmdb_masks, meta = await fetch_tmdb_season_masks(pool, imdb_ids)
    covered: List[Tuple[int]] = []
    covered_episodes = 0
    for season_id, tmdb_mask in tmdb_masks.items():
        parent, season_number = meta[season_id]
        imdb_mask = imdb_masks.get((parent, season_number), 0)
        if season_is_covered(tmdb_mask, imdb_mask):
            covered.append((season_id,))
            covered_episodes += tmdb_mask.bit_count()

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("TRUNCATE stg_imdb_covered_seasons")
            for offset in range(0, len(covered), BATCH_SIZE):
                await conn.copy_records_to_table(
                    "stg_imdb_covered_seasons",
                    records=covered[offset : offset + BATCH_SIZE],
                    columns=["season_id"],
                )
        await conn.execute("ANALYZE stg_imdb_covered_seasons")
    return len(covered), covered_episodes


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{seconds:02d}s"
    if minutes:
        return f"{minutes}m{seconds:02d}s"
    return f"{seconds}s"


async def dry_run(
    pool: asyncpg.Pool,
    eligible: List[EligibleTitle],
    downloads: Dict[str, DownloadInfo],
    akas_enabled: bool,
) -> None:
    started = time.monotonic()
    tv_ids = [title.imdb_id for title in eligible if title.media_type == "tv"]
    allowed_parents = set(tv_ids)
    allowed_ids = {title.imdb_id for title in eligible}

    ratings_stats = scan_ratings(downloads["ratings"].path, DATASETS["ratings"])
    episodes_stats, episode_counts, imdb_masks = scan_episodes(
        downloads["episodes"].path, DATASETS["episodes"], allowed_parents
    )
    tmdb_masks, tmdb_meta = await fetch_tmdb_season_masks(pool, tv_ids)
    tmdb_counts = {
        tmdb_meta[season_id]: mask.bit_count()
        for season_id, mask in tmdb_masks.items()
    }
    tmdb_episodes = sum(tmdb_counts.values())
    known_rows = sum(
        count for pair, count in episode_counts.items() if pair in tmdb_counts
    )

    covered_pairs: Set[Tuple[str, int]] = set()
    covered_rows = 0
    for season_id, tmdb_mask in tmdb_masks.items():
        parent, season_number = tmdb_meta[season_id]
        imdb_mask = imdb_masks.get((parent, season_number), 0)
        if season_is_covered(tmdb_mask, imdb_mask):
            covered_pairs.add((parent, season_number))
            covered_rows += tmdb_mask.bit_count()
    covered_series = len({pair[0] for pair in covered_pairs})

    exact_pairs = {
        pair for pair, count in episode_counts.items()
        if tmdb_counts.get(pair) == count
    }
    exact_rows = sum(episode_counts[pair] for pair in exact_pairs)

    present_pairs = [pair for pair in episode_counts if pair in tmdb_counts]
    diff_histogram: Counter = Counter()
    imdb_ge_tmdb_rows = 0
    imdb_lt_tmdb_rows = 0
    for pair in present_pairs:
        dataset_count = episode_counts[pair]
        tmdb_count = tmdb_counts[pair]
        diff_histogram[dataset_count - tmdb_count] += 1
        if dataset_count >= tmdb_count:
            imdb_ge_tmdb_rows += dataset_count
        else:
            imdb_lt_tmdb_rows += dataset_count
    top_diffs = ", ".join(
        f"{diff:+d}:{count:,}" for diff, count in diff_histogram.most_common(8)
    )

    logger.info(
        "Dry run ratings: %s rows, %s valid, %s skipped in %s",
        f"{ratings_stats.total_rows:,}",
        f"{ratings_stats.valid_rows:,}",
        f"{ratings_stats.skipped_rows:,}",
        format_duration(ratings_stats.elapsed),
    )
    logger.info(
        "Dry run episodes: %s rows scanned, %s belong to eligible series, %s in %s seasons",
        f"{episodes_stats.total_rows:,}",
        f"{episodes_stats.valid_rows:,}",
        f"{known_rows:,}",
        f"{len(tmdb_counts):,}",
    )
    logger.info(
        "Dry run coverage: %s episodes in %s seasons from %s series have every TMDB episode number "
        "in IMDb; %s TMDB episodes across eligible series",
        f"{covered_rows:,}",
        f"{len(covered_pairs):,}",
        f"{covered_series:,}",
        f"{tmdb_episodes:,}",
    )
    logger.info(
        "Dry run exact count: %s episodes in %s seasons",
        f"{exact_rows:,}",
        f"{len(exact_pairs):,}",
    )
    logger.info(
        "Dry run eligible: %s titles (%s TV, %s movies)",
        f"{len(eligible):,}",
        f"{sum(1 for t in eligible if t.media_type == 'tv'):,}",
        f"{sum(1 for t in eligible if t.media_type == 'movie'):,}",
    )
    logger.info(
        "Dry run season-count differences (IMDb minus TMDB): %s",
        top_diffs or "none",
    )
    logger.info(
        "Dry run count split: %s episodes in IMDb>=TMDB seasons, %s in IMDb<TMDB seasons, "
        "%s in seasons absent from TMDB",
        f"{imdb_ge_tmdb_rows:,}",
        f"{imdb_lt_tmdb_rows:,}",
        f"{episodes_stats.valid_rows - known_rows:,}",
    )
    if tmdb_episodes:
        logger.info(
            "Dry run estimated covered share: %.2f%% of eligible TMDB episodes",
            100.0 * covered_rows / tmdb_episodes,
        )

    if akas_enabled:
        akas_stats, alias_titles = scan_akas(
            downloads["akas"].path, DATASETS["akas"], allowed_ids
        )
        logger.info(
            "Dry run akas: %s rows scanned, %s useful aliases for %s titles in %s",
            f"{akas_stats.total_rows:,}",
            f"{akas_stats.valid_rows:,}",
            f"{len(alias_titles):,}",
            format_duration(akas_stats.elapsed),
        )
        current = await pool.fetchval("SELECT count(*) FROM item_title_aliases")
        logger.info("Dry run aliases: %s already stored; no rows were written", f"{current:,}")
    logger.info("Dry run finished in %s; no database rows were written", format_duration(time.monotonic() - started))


def validate_thresholds(
    args: argparse.Namespace,
    ratings_stats: FileStats,
    episodes_stats: FileStats,
    eligible_tv: int,
) -> None:
    if ratings_stats.total_rows < DATASETS["ratings"].min_file_rows:
        raise RuntimeError(
            f"title.ratings has only {ratings_stats.total_rows} rows; refusing to write"
        )
    if episodes_stats.total_rows < DATASETS["episodes"].min_file_rows:
        raise RuntimeError(
            f"title.episode has only {episodes_stats.total_rows} rows; refusing to write"
        )
    full_run = not args.only_imdb_id and not args.limit_series
    if full_run and ratings_stats.valid_rows < MIN_FULL_RATINGS_ROWS:
        raise RuntimeError(
            f"only {ratings_stats.valid_rows} usable ratings; refusing to write"
        )
    if full_run and eligible_tv > 0 and episodes_stats.valid_rows < MIN_FULL_EPISODE_ROWS:
        raise RuntimeError(
            f"only {episodes_stats.valid_rows} episodes matched eligible series; refusing to write"
        )


def title_ratings_enabled(
    args: argparse.Namespace,
    env_value: Optional[bool] = None,
) -> bool:
    """Title ratings are controlled by env/config or an explicit CLI flag."""
    enabled = TITLE_RATINGS_ENABLED if env_value is None else bool(env_value)
    return bool(getattr(args, "title_ratings", False) or enabled)


async def run_sync(
    args: argparse.Namespace,
    pool: Optional[asyncpg.Pool] = None,
) -> int:
    owns_pool = pool is None
    pool = pool or await create_pool()
    lock_conn = await pool.acquire()
    locked = False
    started = time.monotonic()
    result = SyncResult()
    record_job = not args.dry_run and not args.only_imdb_id and not args.limit_series
    try:
        locked = bool(
            await lock_conn.fetchval(
                "SELECT pg_try_advisory_lock(hashtext($1))", JOB_NAME
            )
        )
        if not locked:
            logger.warning("Another IMDb dataset sync is running; skipping this invocation")
            return 0

        eligible = await fetch_eligible_titles(
            pool,
            only_ids=args.only_imdb_id,
            limit_series=args.limit_series,
        )
        if not eligible:
            raise RuntimeError("no eligible titles with a valid non-conflicting IMDb id")
        eligible_tv = sum(1 for title in eligible if title.media_type == "tv")
        eligible_ids = {title.imdb_id for title in eligible}
        parent_ids = {
            title.imdb_id for title in eligible if title.media_type == "tv"
        }
        logger.info(
            "Eligible titles: %s (%s TV, %s movies); IMDb IDs: %s",
            len(eligible),
            eligible_tv,
            len(eligible) - eligible_tv,
            len(eligible_ids),
        )

        if not args.dry_run:
            if record_job:
                await mark_stale_running_failed(pool, JOB_NAME)
                await record_job_run(pool, "running")

        DATASET_DIR.mkdir(parents=True, exist_ok=True)
        timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=300)
        downloads: Dict[str, DownloadInfo] = {}
        alias_error: Optional[str] = None
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for key in ("ratings", "episodes"):
                downloads[key] = await download_dataset(session, DATASETS[key], DATASET_DIR)
            akas_enabled = bool(AKAS_ENABLED and not args.skip_akas)
            if akas_enabled and not args.force_akas and not await akas_due(pool):
                logger.info(
                    "title.akas is not due yet (interval %s days); skipping the 524 MB download",
                    AKAS_INTERVAL_DAYS,
                )
                akas_enabled = False
            if akas_enabled:
                try:
                    downloads["akas"] = await download_dataset(
                        session, DATASETS["akas"], DATASET_DIR,
                        max_age_hours=AKAS_REUSE_HOURS,
                    )
                except Exception as error:  # noqa: BLE001 - aliases are optional
                    akas_enabled = False
                    alias_error = f"alias download failed: {error}"
                    logger.exception(
                        "Alias download failed; continuing with episode ratings only"
                    )

        if args.dry_run:
            await dry_run(pool, eligible, downloads, akas_enabled)
            cleanup_downloads(downloads)
            return 0

        before = await live_counts(pool)
        logger.info("Baseline: %s", before)

        ratings_stats = await copy_ratings(
            pool, downloads["ratings"].path, DATASETS["ratings"]
        )
        episodes_stats, imdb_masks = await copy_episodes(
            pool, downloads["episodes"].path, DATASETS["episodes"], parent_ids
        )
        validate_thresholds(args, ratings_stats, episodes_stats, eligible_tv)
        result.ratings_rows = ratings_stats.valid_rows
        result.episode_rows = episodes_stats.valid_rows
        logger.info(
            "Staging loaded: ratings=%s episodes=%s",
            f"{ratings_stats.valid_rows:,}",
            f"{episodes_stats.valid_rows:,}",
        )

        if REQUIRE_COVERAGE:
            covered_seasons, covered_episodes = await populate_covered_seasons(
                pool, list(parent_ids), imdb_masks
            )
            logger.info(
                "Season coverage: %s seasons, %s TMDB episodes",
                f"{covered_seasons:,}",
                f"{covered_episodes:,}",
            )
            if covered_seasons == 0:
                raise RuntimeError("no season has complete IMDb episode coverage; refusing to map")
            full_run = not args.only_imdb_id and not args.limit_series
            if full_run and covered_episodes < MIN_FULL_EPISODE_ROWS:
                raise RuntimeError(
                    f"only {covered_episodes} covered episodes; refusing to map"
                )

        mapped, ratings_updated = await apply_episode_updates(pool, REQUIRE_COVERAGE)
        result.mapped_new = mapped
        result.ratings_updated = ratings_updated
        logger.info(
            "Episode mapping: new imdb_id=%s, ratings changed=%s (season coverage=%s)",
            f"{mapped:,}",
            f"{ratings_updated:,}",
            "required" if REQUIRE_COVERAGE else "off",
        )

        if title_ratings_enabled(args):
            result.title_ratings_updated = await apply_title_ratings(pool)
            logger.info(
                "Title ratings: updated=%s (this invalidates recommendation cache for those rows)",
                f"{result.title_ratings_updated:,}",
            )

        if akas_enabled:
            try:
                akas_stats = await copy_akas(
                    pool, downloads["akas"].path, DATASETS["akas"], eligible_ids
                )
                result.alias_rows = akas_stats.valid_rows
                full_run = not args.only_imdb_id and not args.limit_series
                if full_run and akas_stats.valid_rows < MIN_FULL_AKAS_ROWS:
                    logger.warning(
                        "Only %s useful aliases in title.akas; skipping alias import",
                        akas_stats.valid_rows,
                    )
                else:
                    result.aliases_inserted = await apply_aliases(pool)
                    logger.info(
                        "Aliases: candidates=%s, inserted=%s",
                        f"{akas_stats.valid_rows:,}",
                        f"{result.aliases_inserted:,}",
                    )
                    await mark_akas_run(pool)
            except Exception as error:  # noqa: BLE001 - aliases must not block episode data
                alias_error = f"alias import failed: {error}"
                logger.exception("Alias import failed; episode data was already applied")

        after = await live_counts(pool)
        result.aliases_total = after["aliases"]
        logger.info("After: %s", after)
        for key, label in (
            ("episodes_with_rating", "episodes with an IMDb rating"),
            ("episodes_with_imdb", "episodes with an IMDb id"),
            ("aliases", "title aliases"),
        ):
            if after[key] < before[key]:
                raise RuntimeError(
                    f"{label} decreased from {before[key]} to {after[key]}; aborting"
                )

        staging = await staging_counts(pool)
        logger.info("Staging contents before cleanup: %s", staging)

        if not alias_error:
            await truncate_staging(pool)
        cleanup_downloads(downloads)

        elapsed = time.monotonic() - started
        if alias_error:
            result.status = "failed"
            result.error = alias_error
        logger.info(
            "IMDb dataset sync finished in %s: ratings_rows=%s episode_rows=%s mapped_new=%s "
            "ratings_updated=%s aliases_inserted=%s aliases_total=%s",
            format_duration(elapsed),
            f"{result.ratings_rows:,}",
            f"{result.episode_rows:,}",
            f"{result.mapped_new:,}",
            f"{result.ratings_updated:,}",
            f"{result.aliases_inserted:,}",
            f"{result.aliases_total:,}",
        )
        if record_job:
            await record_job_run(pool, result.status, result.error)
        return 0 if result.status == "succeeded" else 1
    except asyncio.CancelledError:
        if record_job:
            try:
                await record_job_run(pool, "failed", "interrupted by shutdown")
            except Exception:  # noqa: BLE001
                logger.exception("Could not record interrupted IMDb sync")
        raise
    except Exception as error:  # noqa: BLE001 - record the failure and keep the daemon alive
        logger.exception("IMDb dataset sync failed")
        if record_job:
            try:
                await record_job_run(pool, "failed", str(error))
            except Exception:  # noqa: BLE001
                logger.exception("Could not record the failed job run")
        return 1
    finally:
        if locked:
            try:
                await lock_conn.execute(
                    "SELECT pg_advisory_unlock(hashtext($1))", JOB_NAME
                )
            except Exception:  # noqa: BLE001
                logger.exception("Could not release the advisory lock")
        await pool.release(lock_conn)
        if owns_pool:
            await pool.close()


async def daemon_should_catch_up(pool: asyncpg.Pool) -> bool:
    now = datetime.now(timezone.utc)
    if not catch_up_due(now, RUN_AT, TIMEZONE, CATCH_UP_MINUTES):
        return False
    row = await pool.fetchrow(
        "SELECT status FROM scheduled_job_runs WHERE job_name = $1 AND run_date = $2",
        JOB_NAME,
        local_run_date(TIMEZONE),
    )
    return row is None or row["status"] != "succeeded"


async def run_daemon(args: argparse.Namespace) -> int:
    pool = await create_pool()
    stop = install_stop_handlers()
    try:
        while not stop.is_set():
            if await daemon_should_catch_up(pool):
                logger.info("Catch-up window is open; running the IMDb dataset sync now")
                status = await await_with_stop(run_sync(args, pool=pool), stop)
                if stop.is_set():
                    break
                if status != 0:
                    logger.warning("Sync failed; retrying in 30 minutes while the catch-up window is open")
                    if await sleep_or_stop(30 * 60, stop):
                        break
                    continue
            next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
            delay = max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds())
            logger.info(
                "Next IMDb dataset sync: %s (%s %s)",
                next_at.isoformat(),
                RUN_AT,
                TIMEZONE,
            )
            if await sleep_or_stop(delay, stop):
                break
    finally:
        await pool.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Official IMDb dataset sync worker")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one sync and exit")
    mode.add_argument("--daemon", action="store_true", help="Run forever on the configured schedule")
    parser.add_argument("--dry-run", action="store_true", help="Download and report without writing")
    parser.add_argument(
        "--only-imdb-id",
        action="append",
        default=[],
        metavar="tt...",
        help="Restrict the run to one or more IMDb title ids (repeatable)",
    )
    parser.add_argument(
        "--limit-series",
        type=int,
        default=0,
        help="Restrict the run to the N most popular TV series",
    )
    parser.add_argument(
        "--skip-akas",
        action="store_true",
        help="Do not download or import title.akas aliases",
    )
    parser.add_argument(
        "--force-akas",
        action="store_true",
        help="Import title.akas even when the configured interval has not elapsed",
    )
    parser.add_argument(
        "--title-ratings",
        action="store_true",
        help="Also update titles.rating_imdb/votes_imdb (invalidates recommendations)",
    )
    return parser


def main() -> None:
    logging.basicConfig(
        level=os.environ["LOG_LEVEL"].upper(),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args()
    if args.daemon and args.dry_run:
        parser.error("--daemon cannot be combined with --dry-run")

    only_ids: Optional[Set[str]] = None
    if args.only_imdb_id:
        only_ids = set()
        for value in args.only_imdb_id:
            normalized = parse_imdb_id(value)
            if normalized is None:
                parser.error(f"invalid --only-imdb-id value: {value!r}")
            only_ids.add(normalized)
    args.only_imdb_id = only_ids
    if args.limit_series < 0:
        parser.error("--limit-series must be >= 0")

    if not args.once and not args.daemon:
        args.once = True
    try:
        if args.daemon:
            sys.exit(asyncio.run(run_daemon(args)))
        sys.exit(asyncio.run(run_sync(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
