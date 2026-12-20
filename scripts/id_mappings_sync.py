#!/usr/bin/env python3
"""Fill missing TheTVDB/TVmaze ids from DINS + Wikidata mapping datasets.

The worker downloads validated mapping CSVs with ETag conditional requests,
parses them before persisting, merges primary DINS rows with restricted
Wikidata backfill, and fills only missing ``titles.tvdb_id`` /
``titles.tvmaze_id`` values.  Existing ids and conflicting rows are never
overwritten.  Each source body is cached in ``api_response_cache`` so a 304 or
an upstream outage reuses the last good dataset without a separate volume.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import asyncpg

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cache_invalidation import invalidate_title_caches  # noqa: E402
from http_client import ProviderHttpClient, ProviderHttpError  # noqa: E402
from id_mapping_data import (  # noqa: E402
    MappingRecord,
    ParsedMappings,
    merge_mappings,
    parse_mapping_csv,
    stage_rows_for_db,
)
from imdb_dataset import next_run_at  # noqa: E402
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

LOG = logging.getLogger("id-mappings-sync")

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

DINS_BASE_URL = os.environ["ID_MAPPINGS_DINS_BASE_URL"].rstrip("/")
WIKIDATA_BASE_URL = os.environ["ID_MAPPINGS_WIKIDATA_BASE_URL"].rstrip("/")
TIMEOUT_SECONDS = max(1.0, float(os.environ["ID_MAPPINGS_SYNC_TIMEOUT_SECONDS"]))
MAX_BYTES = max(1024, int(os.environ["ID_MAPPINGS_SYNC_MAX_BYTES"]))
RETRIES = max(1, int(os.environ["ID_MAPPINGS_SYNC_RETRIES"]))
RUN_AT = os.environ["ID_MAPPINGS_SYNC_RUN_AT"]
TIMEZONE = os.environ["ID_MAPPINGS_SYNC_TIMEZONE"]
CACHE_TTL_DAYS = max(1, int(os.environ["ID_MAPPINGS_CACHE_TTL_DAYS"]))
JOB_NAME = "id-mappings-sync"
CACHE_NAMESPACE = "id-mapping-source"


@dataclass(frozen=True)
class MappingSource:
    name: str
    media_type: str
    role: str
    url: str


def mapping_sources() -> Dict[str, MappingSource]:
    return {
        "dins_tv": MappingSource("dins_tv", "tv", "primary", f"{DINS_BASE_URL}/tv_mappings.csv"),
        "dins_movie": MappingSource("dins_movie", "movie", "primary", f"{DINS_BASE_URL}/movie_mappings.csv"),
        "wikidata_tv": MappingSource("wikidata_tv", "tv", "backfill", f"{WIKIDATA_BASE_URL}/tv_mappings.csv"),
    }


@dataclass
class SourceResult:
    name: str
    media_type: str
    role: str
    rows: List[MappingRecord] = field(default_factory=list)
    invalid: int = 0
    state: str = "fetched"  # fetched | unchanged | cached
    http_status: int = 0
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    body: str = ""
    error: Optional[str] = None


def _header(headers: Mapping[str, str], name: str) -> Optional[str]:
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return str(value)
    return None


def _decode_cached_body(payload: Any) -> Optional[str]:
    if not isinstance(payload, Mapping):
        return None
    encoded = payload.get("body_b64")
    if not isinstance(encoded, str) or not encoded:
        return None
    try:
        return base64.b64decode(encoded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


async def read_source_meta(pool: asyncpg.Pool, name: str) -> Dict[str, Optional[str]]:
    row = await pool.fetchrow(
        """SELECT payload->>'etag' AS etag, payload->>'last_modified' AS last_modified
           FROM api_response_cache WHERE namespace=$1 AND cache_key=$2""",
        CACHE_NAMESPACE,
        name,
    )
    return {
        "etag": str(row["etag"]) if row and row["etag"] is not None else None,
        "last_modified": str(row["last_modified"]) if row and row["last_modified"] is not None else None,
    }


async def read_source_payload(pool: asyncpg.Pool, name: str) -> Optional[Mapping[str, Any]]:
    row = await pool.fetchval(
        """SELECT payload FROM api_response_cache WHERE namespace=$1 AND cache_key=$2""",
        CACHE_NAMESPACE,
        name,
    )
    if row is None:
        return None
    if isinstance(row, str):
        try:
            row = json.loads(row)
        except ValueError:
            return None
    return row if isinstance(row, Mapping) else None


async def save_source_payload(
    pool: asyncpg.Pool,
    name: str,
    source: MappingSource,
    text: str,
    etag: Optional[str],
    last_modified: Optional[str],
    parsed_rows: int,
) -> None:
    payload = {
        "source": name,
        "url": source.url,
        "etag": etag,
        "last_modified": last_modified,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "rows": parsed_rows,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "body_b64": base64.b64encode(text.encode("utf-8")).decode("ascii"),
    }
    await pool.execute(
        """INSERT INTO api_response_cache (cache_key, namespace, payload, expires_at)
           VALUES ($1, $2, $3::jsonb, NOW() + make_interval(days => $4::int))
           ON CONFLICT (namespace, cache_key) DO UPDATE SET
             payload=EXCLUDED.payload,
             expires_at=EXCLUDED.expires_at,
             last_accessed_at=NOW()""",
        name,
        CACHE_NAMESPACE,
        json.dumps(payload, ensure_ascii=False),
        CACHE_TTL_DAYS,
    )


def _parse_or_raise(text: str, media_type: str, label: str) -> ParsedMappings:
    parsed = parse_mapping_csv(text, media_type)
    if parsed.invalid:
        LOG.warning("%s: skipped %s invalid rows", label, parsed.invalid)
    if not parsed.rows:
        raise ValueError("mapping CSV has no valid rows")
    return parsed


async def fetch_source(
    client: ProviderHttpClient,
    pool: asyncpg.Pool,
    source: MappingSource,
) -> SourceResult:
    result = SourceResult(name=source.name, media_type=source.media_type, role=source.role)
    meta = await read_source_meta(pool, source.name)
    cached_etag = meta.get("etag")
    cached_modified = meta.get("last_modified")
    cached_text: Optional[str] = None

    async def load_cached() -> Optional[str]:
        nonlocal cached_text
        if cached_text is None:
            payload = await read_source_payload(pool, source.name)
            cached_text = _decode_cached_body(payload)
        return cached_text

    headers = {"Accept": "text/csv,text/plain,*/*"}
    if cached_etag:
        headers["If-None-Match"] = str(cached_etag)
    if cached_modified:
        headers["If-Modified-Since"] = str(cached_modified)

    response = None
    try:
        response = await client.request("GET", source.url, headers=headers, max_bytes=MAX_BYTES)
        if response.status == 304 and await load_cached() is None:
            # The cached body expired or was evicted; ask again unconditionally.
            response = await client.request("GET", source.url, headers={"Accept": "text/csv,text/plain,*/*"}, max_bytes=MAX_BYTES)
    except ProviderHttpError as error:
        result.error = str(error)
        fallback_text = await load_cached()
        if fallback_text is not None:
            parsed = _parse_or_raise(fallback_text, source.media_type, source.name)
            result.rows = parsed.rows
            result.invalid = parsed.invalid
            result.state = "cached"
            result.etag = str(cached_etag) if cached_etag else None
            result.last_modified = str(cached_modified) if cached_modified else None
            LOG.warning("%s: download failed (%s); used cached dataset", source.name, error)
            return result
        result.state = "error"
        LOG.error("%s: download failed without cache: %s", source.name, error)
        return result

    if response is None:
        result.error = "no response"
        result.state = "error"
        return result
    result.http_status = response.status
    if response.status == 304 and await load_cached() is not None:
        parsed = _parse_or_raise(await load_cached() or "", source.media_type, source.name)
        result.rows = parsed.rows
        result.invalid = parsed.invalid
        result.state = "unchanged"
        result.etag = str(cached_etag) if cached_etag else None
        result.last_modified = str(cached_modified) if cached_modified else None
        return result

    if response.status != 200:
        result.error = f"HTTP {response.status}"
        fallback_text = await load_cached()
        if fallback_text is not None:
            parsed = _parse_or_raise(fallback_text, source.media_type, source.name)
            result.rows = parsed.rows
            result.invalid = parsed.invalid
            result.state = "cached"
            result.etag = str(cached_etag) if cached_etag else None
            result.last_modified = str(cached_modified) if cached_modified else None
            LOG.warning("%s: HTTP %s; used cached dataset", source.name, response.status)
            return result
        result.state = "error"
        LOG.error("%s: HTTP %s without cache", source.name, response.status)
        return result

    try:
        text = response.body.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        result.error = f"invalid UTF-8: {error}"
        fallback_text = await load_cached()
        if fallback_text is not None:
            parsed = _parse_or_raise(fallback_text, source.media_type, source.name)
            result.rows = parsed.rows
            result.invalid = parsed.invalid
            result.state = "cached"
            return result
        result.state = "error"
        return result

    try:
        parsed = _parse_or_raise(text, source.media_type, source.name)
    except Exception as error:  # noqa: BLE001 - keep last good mapping on broken upstream
        result.error = f"parse failed: {error}"
        LOG.error("%s: %s", source.name, result.error)
        fallback_text = await load_cached()
        if fallback_text is not None:
            fallback = _parse_or_raise(fallback_text, source.media_type, source.name)
            result.rows = fallback.rows
            result.invalid = fallback.invalid
            result.state = "cached"
            return result
        result.state = "error"
        return result

    result.rows = parsed.rows
    result.invalid = parsed.invalid
    result.state = "fetched"
    result.etag = _header(response.headers, "etag")
    result.last_modified = _header(response.headers, "last-modified")
    result.body = text
    return result


async def apply_external_ids(
    pool: asyncpg.Pool,
    rows_by_media: Mapping[str, List[Dict[str, Any]]],
) -> Tuple[int, int, int]:
    """Fill missing tvdb/tvmaze ids using one set-based transaction.

    Returns ``(updated_titles, conflicting_matches, matched_stage_rows)``.
    """
    stage_rows: List[Tuple[str, Optional[str], Optional[int], Optional[int], Optional[int]]] = []
    for media_type, rows in rows_by_media.items():
        stage_rows.extend(stage_rows_for_db(rows, media_type))
    if not stage_rows:
        return 0, 0, 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """CREATE TEMP TABLE _id_map_stage (
                     stage_id SERIAL PRIMARY KEY,
                     media_type TEXT NOT NULL,
                     imdb_id TEXT,
                     tmdb_id BIGINT,
                     tvdb_id BIGINT,
                     tvmaze_id BIGINT
                   ) ON COMMIT DROP"""
            )
            await conn.executemany(
                """INSERT INTO _id_map_stage (media_type, imdb_id, tmdb_id, tvdb_id, tvmaze_id)
                   VALUES ($1, $2, $3, $4, $5)""",
                stage_rows,
            )
            await conn.execute("CREATE INDEX ON _id_map_stage (media_type, imdb_id)")
            await conn.execute("CREATE INDEX ON _id_map_stage (media_type, tmdb_id)")
            matches_common = """
                  SELECT t.id, t.media_type, s.stage_id AS stage_row,
                         (
                           (s.tmdb_id IS NOT NULL AND t.id <> s.tmdb_id)
                           OR (s.imdb_id IS NOT NULL AND t.imdb_id IS NOT NULL AND t.imdb_id <> s.imdb_id)
                         ) AS identity_conflict,
                         (
                           (t.tvdb_id IS NOT NULL AND s.tvdb_id IS NOT NULL AND t.tvdb_id <> s.tvdb_id)
                           OR (t.tvmaze_id IS NOT NULL AND s.tvmaze_id IS NOT NULL AND t.tvmaze_id <> s.tvmaze_id)
                         ) AS value_conflict
                  FROM titles t
                  JOIN _id_map_stage s
                    ON s.media_type = t.media_type
                   AND {join_condition}
                  WHERE t.id > 0
                    AND t.tmdb_status <> 'failed'
                    AND (t.tvdb_id IS NULL OR t.tvmaze_id IS NULL)
                    AND (s.tvdb_id IS NOT NULL OR s.tvmaze_id IS NOT NULL)"""
            matches_sql = f"""
                WITH matches AS (
                  {matches_common.format(join_condition="t.id = s.tmdb_id")}
                  UNION ALL
                  {matches_common.format(join_condition="t.imdb_id = s.imdb_id")}
                )
                SELECT id, media_type,
                       count(DISTINCT stage_row) AS n,
                       bool_or(identity_conflict OR value_conflict) AS conflict
                FROM matches GROUP BY id, media_type
            """
            conflicts = int(await conn.fetchval(
                f"SELECT count(*) FROM ({matches_sql}) q WHERE q.n > 1 OR q.conflict"
            ) or 0)
            matched = int(await conn.fetchval(
                f"SELECT count(*) FROM ({matches_sql}) q"
            ) or 0)
            update_sql = f"""WITH matches AS (
                       {matches_common.format(join_condition="t.id = s.tmdb_id")}
                       UNION ALL
                       {matches_common.format(join_condition="t.imdb_id = s.imdb_id")}
                     ),
                     picked AS (
                       SELECT id, media_type, min(stage_row) AS stage_row
                       FROM matches GROUP BY id, media_type
                       HAVING count(DISTINCT stage_row) = 1
                          AND NOT bool_or(identity_conflict OR value_conflict)
                     )
                     UPDATE titles t
                     SET tvdb_id = COALESCE(t.tvdb_id, s.tvdb_id),
                         tvmaze_id = COALESCE(t.tvmaze_id, s.tvmaze_id),
                         updated_at = NOW()
                     FROM picked p
                     JOIN _id_map_stage s ON s.stage_id = p.stage_row
                     WHERE t.id = p.id AND t.media_type = p.media_type
                       AND (t.tvdb_id IS NULL OR s.tvdb_id IS NULL OR t.tvdb_id = s.tvdb_id)
                       AND (t.tvmaze_id IS NULL OR s.tvmaze_id IS NULL OR t.tvmaze_id = s.tvmaze_id)
                       AND ((t.tvdb_id IS NULL AND s.tvdb_id IS NOT NULL)
                            OR (t.tvmaze_id IS NULL AND s.tvmaze_id IS NOT NULL))
                     RETURNING t.id, t.media_type"""
            updated_rows = await conn.fetch(update_sql)
            for row in updated_rows:
                await invalidate_title_caches(
                    conn,
                    str(row["media_type"]),
                    int(row["id"]),
                )
            updated = len(updated_rows)
    return updated, conflicts, matched


async def record_job_run(
    pool: asyncpg.Pool,
    status: str,
    started_at: datetime,
    details: Mapping[str, Any],
    error_message: Optional[str] = None,
) -> None:
    try:
        run_date = local_run_date(TIMEZONE)
        await pool.execute(
            """INSERT INTO scheduled_job_runs
                 (job_name, run_date, status, started_at, finished_at, details, error_message)
               VALUES ($1, $2, $3, $4, NOW(), $5::jsonb, $6)
               ON CONFLICT (job_name, run_date) DO UPDATE SET
                 status=EXCLUDED.status,
                 started_at=EXCLUDED.started_at,
                 finished_at=EXCLUDED.finished_at,
                 details=EXCLUDED.details,
                 error_message=EXCLUDED.error_message""",
            JOB_NAME,
            run_date,
            status,
            started_at,
            json.dumps(details, ensure_ascii=False),
            error_message,
        )
    except Exception as error:  # noqa: BLE001 - metrics must not hide the result
        LOG.warning("failed to record scheduled_job_runs details: %s", error)


async def run_once(args: argparse.Namespace) -> int:
    started = datetime.now(timezone.utc)
    started_monotonic = time.monotonic()
    sources = mapping_sources()
    results: Dict[str, SourceResult] = {}
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=3,
        server_settings={"application_name": "id-mappings-sync"},
    )
    stats: Dict[str, Any] = {
        "sources": {},
        "media": {},
        "updated_titles": 0,
        "conflicting_matches": 0,
        "matched_titles": 0,
        "dry_run": bool(args.dry_run),
    }
    errors = 0
    try:
        if not args.dry_run:
            await mark_stale_running_failed(pool, JOB_NAME)
        timeout = float(args.timeout or TIMEOUT_SECONDS)
        async with ProviderHttpClient(
            "id-mappings",
            timeout=timeout,
            max_bytes=MAX_BYTES,
            max_attempts=RETRIES,
            backoff_base=0.75,
            max_backoff=20.0,
            user_agent="kino-api-id-mappings/1.0 (+https://github.com/nikitagk22/kino-api)",
        ) as client:
            for source in sources.values():
                result = await fetch_source(client, pool, source)
                results[source.name] = result
                stats["sources"][source.name] = {
                    "state": result.state,
                    "status": result.http_status,
                    "rows": len(result.rows),
                    "invalid": result.invalid,
                    "error": result.error,
                }
                LOG.info(
                    "source=%s state=%s http=%s rows=%s invalid=%s%s",
                    source.name,
                    result.state,
                    result.http_status,
                    len(result.rows),
                    result.invalid,
                    f" error={result.error}" if result.error else "",
                )
                if result.error and not result.rows:
                    errors += 1
            stats["http"] = client.stats.as_dict()

        rows_by_media: Dict[str, List[Dict[str, Any]]] = {}
        pending_states: List[SourceResult] = []
        for media_type, primary_name, backfill_name in (
            ("tv", "dins_tv", "wikidata_tv"),
            ("movie", "dins_movie", None),
        ):
            primary = results.get(primary_name)
            backfill = results.get(backfill_name) if backfill_name else None
            if primary is None or not primary.rows:
                LOG.warning("%s: primary source unavailable; skipped", media_type)
                stats["media"][media_type] = {"skipped": True, "reason": "primary source empty"}
                continue
            merged, merge_stats = merge_mappings(
                media_type,
                primary.rows,
                backfill.rows if backfill is not None else [],
            )
            rows_by_media[media_type] = merged
            stats["media"][media_type] = merge_stats.as_dict()
            LOG.info(
                "%s: parsed primary=%s backfill=%s merged=%s conflicts=%s filled_tvdb=%s filled_tvmaze=%s",
                media_type,
                merge_stats.primary_rows,
                merge_stats.backfilled_rows,
                merge_stats.total_rows,
                merge_stats.conflicts,
                merge_stats.filled_tvdb,
                merge_stats.filled_tvmaze,
            )
            for result in (primary, backfill):
                if result is not None and result.state == "fetched" and result.body and result.error is None:
                    pending_states.append(result)

        if args.dry_run:
            stats["duration_ms"] = int((time.monotonic() - started_monotonic) * 1000)
            LOG.info("dry-run result: %s", json.dumps(stats, ensure_ascii=False))
            return 0

        updated, conflicts, matched = await apply_external_ids(pool, rows_by_media)
        stats["updated_titles"] = updated
        stats["conflicting_matches"] = conflicts
        stats["matched_titles"] = matched
        for result in pending_states:
            source = sources[result.name]
            await save_source_payload(
                pool,
                result.name,
                source,
                result.body,
                result.etag,
                result.last_modified,
                len(result.rows),
            )
        stats["duration_ms"] = int((time.monotonic() - started_monotonic) * 1000)
        LOG.info(
            "result: updated_titles=%s matched_titles=%s conflicting_matches=%s duration_ms=%s",
            updated,
            matched,
            conflicts,
            stats["duration_ms"],
        )
        await record_job_run(
            pool,
            "failed" if errors else "succeeded",
            started,
            stats,
            "some mapping sources unavailable" if errors else None,
        )
        return 1 if errors else 0
    except asyncio.CancelledError:
        if not args.dry_run:
            try:
                await record_job_run(pool, "failed", started, stats, "interrupted by shutdown")
            except Exception:  # noqa: BLE001
                LOG.exception("Could not record interrupted ID mapping sync")
        raise
    except Exception as error:  # noqa: BLE001
        stats["duration_ms"] = int((time.monotonic() - started_monotonic) * 1000)
        stats["error"] = repr(error)
        LOG.exception("id mapping sync failed")
        if not args.dry_run:
            await record_job_run(pool, "failed", started, stats, repr(error)[:2000])
        return 1
    finally:
        await pool.close()


async def daemon(args: argparse.Namespace) -> int:
    stop = install_stop_handlers()
    times = parse_run_times(args.run_at)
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
        LOG.warning("catch-up check failed: %s", error)
    if catch_up_due(datetime.now(timezone.utc), times, args.timezone, last_success):
        LOG.info("ID mapping sync catch-up run is due")
        try:
            await await_with_stop(run_once(args), stop)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            LOG.exception("ID mapping sync catch-up failed")
    while not stop.is_set():
        next_at = next_run_at(datetime.now(timezone.utc), args.run_at, args.timezone)
        LOG.info("next ID mapping sync: %s (%s %s)", next_at.isoformat(), args.run_at, args.timezone)
        if await sleep_or_stop(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()), stop):
            break
        try:
            await await_with_stop(run_once(args), stop)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001 - keep the scheduler alive
            LOG.exception("ID mapping sync failed")
    return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync external ID mappings into titles (TVDB/TVmaze)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one sync and exit (default)")
    mode.add_argument("--daemon", action="store_true", help="Run daily at the configured schedule")
    parser.add_argument("--dry-run", action="store_true", help="Download and validate without writing")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_SECONDS)
    parser.add_argument("--run-at", default=RUN_AT)
    parser.add_argument("--timezone", default=TIMEZONE)
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    args = parse_args(argv)
    if args.daemon:
        return asyncio.run(daemon(args))
    return asyncio.run(run_once(args))


if __name__ == "__main__":
    raise SystemExit(main())
