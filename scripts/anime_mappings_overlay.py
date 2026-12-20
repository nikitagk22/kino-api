#!/usr/bin/env python3
"""Refresh empty anime_mappings fields from community mapping overlays.

Sources are downloaded with ETag caching into ``api_response_cache`` and
parsed before use.  Overlays only fill empty columns on existing rows; any
conflicting or ambiguous row is rejected (and counted in job diagnostics).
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

from anime_mapping_overlays import (  # noqa: E402
    apply_anime_overlays,
    parse_animeapi_tsv,
    parse_kitsu_imdb_json,
    parse_trakt_anime_movies,
)
from cache_invalidation import invalidate_title_caches  # noqa: E402
from http_client import ProviderHttpClient, ProviderHttpError  # noqa: E402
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

LOG = logging.getLogger("anime-mappings-overlay")

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

ANIME_API_URL = os.environ["ANIME_OVERLAY_API_URL"]
ANIME_KITSU_URL = os.environ["ANIME_OVERLAY_KITSU_URL"]
ANIME_TRAKT_URL = os.environ["ANIME_OVERLAY_TRAKT_URL"]
TIMEOUT_SECONDS = max(1.0, float(os.environ["ANIME_OVERLAY_TIMEOUT_SECONDS"]))
MAX_BYTES = max(4096, int(os.environ["ANIME_OVERLAY_MAX_BYTES"]))
RETRIES = max(1, int(os.environ["ANIME_OVERLAY_RETRIES"]))
RUN_AT = os.environ["ANIME_OVERLAY_SYNC_RUN_AT"]
TIMEZONE = os.environ["ANIME_OVERLAY_SYNC_TIMEZONE"]
CACHE_TTL_DAYS = max(1, int(os.environ["ANIME_OVERLAY_CACHE_TTL_DAYS"]))
JOB_NAME = "anime-mappings-overlay"
CACHE_NAMESPACE = "anime-mapping-source"


@dataclass(frozen=True)
class SourceSpec:
    key: str
    url: str
    parser_name: str


@dataclass
class SourceText:
    key: str
    url: str
    text: str = ""
    state: str = "fetched"  # fetched | unchanged | cached | error
    http_status: int = 0
    error: Optional[str] = None
    etag: Optional[str] = None
    last_modified: Optional[str] = None


def sources() -> List[SourceSpec]:
    return [
        SourceSpec("animeapi", ANIME_API_URL, "animeapi"),
        SourceSpec("kitsu", ANIME_KITSU_URL, "kitsu"),
        SourceSpec("trakt", ANIME_TRAKT_URL, "trakt"),
    ]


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


async def read_source_payload(pool: asyncpg.Pool, key: str) -> Optional[Mapping[str, Any]]:
    row = await pool.fetchval(
        """SELECT payload FROM api_response_cache WHERE namespace=$1 AND cache_key=$2""",
        CACHE_NAMESPACE,
        key,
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
    source: SourceSpec,
    text: str,
    etag: Optional[str],
    last_modified: Optional[str],
) -> None:
    payload = {
        "source": source.key,
        "url": source.url,
        "etag": etag,
        "last_modified": last_modified,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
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
        source.key,
        CACHE_NAMESPACE,
        json.dumps(payload, ensure_ascii=False),
        CACHE_TTL_DAYS,
    )


async def load_cached_text(pool: asyncpg.Pool, key: str) -> Optional[str]:
    payload = await read_source_payload(pool, key)
    return _decode_cached_body(payload)


async def parse_with_cache(
    pool: asyncpg.Pool,
    results: Mapping[str, SourceText],
    stats: Mapping[str, Any],
    key: str,
    label: str,
    parser,
) -> Tuple[List[Any], int, Optional[str]]:
    """Parse a fetched body, falling back to the last good cached body.

    Returns ``(rows, invalid, error)``.  ``error`` is set when parsing failed
    without a usable cache and the caller should treat the source as failed.
    On a successful cached fallback the source state becomes ``cached`` so the
    broken upstream body is never saved over the good cache.
    """
    result = results[key]
    text = result.text
    if not text:
        return [], 0, None
    try:
        rows, invalid = parser(text)
        if not rows:
            raise ValueError(f"no valid {label} rows")
        return rows, invalid, None
    except Exception as error:  # noqa: BLE001
        cached_text = await load_cached_text(pool, key)
        if cached_text:
            try:
                rows, invalid = parser(cached_text)
                if not rows:
                    raise ValueError(f"no valid {label} rows")
            except Exception as cache_error:  # noqa: BLE001
                LOG.error("%s cached parse failed: %s", label, cache_error)
            else:
                result.text = cached_text
                result.state = "cached"
                result.error = str(error)
                stats["sources"][key].update({
                    "state": "cached",
                    "bytes": len(cached_text.encode("utf-8")),
                    "error": str(error),
                })
                LOG.warning("%s parse failed (%s); using cached dataset", label, error)
                return rows, invalid, None
        result.state = "error"
        result.error = str(error)
        stats["sources"][key].update({"state": "error", "error": str(error)})
        LOG.error("%s parse failed: %s", label, error)
        return [], 0, str(error)


async def fetch_source(
    client: ProviderHttpClient,
    pool: asyncpg.Pool,
    source: SourceSpec,
) -> SourceText:
    result = SourceText(key=source.key, url=source.url)
    cached = await read_source_payload(pool, source.key)
    cached_text = _decode_cached_body(cached)
    cached_etag = None if cached is None else cached.get("etag")
    cached_modified = None if cached is None else cached.get("last_modified")
    headers = {"Accept": "*/*"}
    if cached_etag:
        headers["If-None-Match"] = str(cached_etag)
    if cached_modified:
        headers["If-Modified-Since"] = str(cached_modified)
    try:
        response = await client.request("GET", source.url, headers=headers, max_bytes=MAX_BYTES)
        if response.status == 304 and cached_text is None:
            response = await client.request("GET", source.url, headers={"Accept": "*/*"}, max_bytes=MAX_BYTES)
    except ProviderHttpError as error:
        result.error = str(error)
        if cached_text is not None:
            result.text = cached_text
            result.state = "cached"
            LOG.warning("%s: download failed (%s); using cached dataset", source.key, error)
        else:
            result.state = "error"
            LOG.error("%s: download failed without cache: %s", source.key, error)
        return result

    result.http_status = response.status
    if response.status == 304 and cached_text is not None:
        result.text = cached_text
        result.state = "unchanged"
        result.etag = str(cached_etag) if cached_etag else None
        result.last_modified = str(cached_modified) if cached_modified else None
        return result
    if response.status != 200:
        result.error = f"HTTP {response.status}"
        if cached_text is not None:
            result.text = cached_text
            result.state = "cached"
            LOG.warning("%s: HTTP %s; using cached dataset", source.key, response.status)
        else:
            result.state = "error"
            LOG.error("%s: HTTP %s without cache", source.key, response.status)
        return result
    try:
        result.text = response.body.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        result.error = f"invalid UTF-8: {error}"
        if cached_text is not None:
            result.text = cached_text
            result.state = "cached"
        else:
            result.state = "error"
        return result
    result.state = "fetched"
    result.etag = _header(response.headers, "etag")
    result.last_modified = _header(response.headers, "last-modified")
    return result


async def apply_updates(pool: asyncpg.Pool, updates: List[Dict[str, Any]]) -> int:
    if not updates:
        return 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.executemany(
                """UPDATE anime_mappings
                   SET anidb_id=COALESCE(anidb_id, $2::integer),
                       anilist_id=COALESCE(anilist_id, $3::integer),
                       kitsu_id=COALESCE(kitsu_id, $4::integer),
                       tvdb_id=COALESCE(tvdb_id, $5::integer),
                       updated_at=NOW()
                   WHERE id=$1""",
                [
                    (
                        update["id"],
                        update.get("anidb_id"),
                        update.get("anilist_id"),
                        update.get("kitsu_id"),
                        update.get("tvdb_id"),
                    )
                    for update in updates
                ],
            )
            rows = await conn.fetch(
                """SELECT DISTINCT tmdb_id, media_type FROM anime_mappings
                   WHERE id = ANY($1::bigint[])""",
                [int(update["id"]) for update in updates],
            )
            for row in rows:
                if row["tmdb_id"] is None:
                    continue
                await invalidate_title_caches(
                    conn,
                    str(row["media_type"]),
                    int(row["tmdb_id"]),
                    tv=str(row["media_type"]) == "tv",
                )
    return len(updates)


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
    except Exception as error:  # noqa: BLE001
        LOG.warning("failed to record scheduled_job_runs details: %s", error)


async def run_once(args: argparse.Namespace) -> int:
    started = datetime.now(timezone.utc)
    started_mono = time.monotonic()
    specs = sources()
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=2,
        server_settings={"application_name": "anime-mappings-overlay"},
    )
    stats: Dict[str, Any] = {"sources": {}, "dry_run": bool(args.dry_run)}
    errors = 0
    results: Dict[str, SourceText] = {}
    try:
        if not args.dry_run:
            await mark_stale_running_failed(pool, JOB_NAME)
        async with ProviderHttpClient(
            "anime-mappings",
            timeout=float(args.timeout or TIMEOUT_SECONDS),
            max_bytes=MAX_BYTES,
            max_attempts=RETRIES,
            backoff_base=0.75,
            max_backoff=20.0,
            user_agent="kino-api-anime-overlays/1.0 (+https://github.com/nikitagk22/kino-api)",
        ) as client:
            for spec in specs:
                fetched = await fetch_source(client, pool, spec)
                results[spec.key] = fetched
                stats["sources"][spec.key] = {
                    "state": fetched.state,
                    "status": fetched.http_status,
                    "bytes": len(fetched.text.encode("utf-8")),
                    "error": fetched.error,
                }
                if fetched.state == "error":
                    errors += 1
                LOG.info(
                    "source=%s state=%s http=%s bytes=%s%s",
                    spec.key, fetched.state, fetched.http_status,
                    len(fetched.text.encode("utf-8")),
                    f" error={fetched.error}" if fetched.error else "",
                )
            stats["http"] = client.stats.as_dict()

        api_rows, api_invalid, api_error = await parse_with_cache(
            pool, results, stats, "animeapi", "animeApi", parse_animeapi_tsv,
        )
        kitsu_rows, kitsu_invalid, kitsu_error = await parse_with_cache(
            pool, results, stats, "kitsu", "Kitsu", parse_kitsu_imdb_json,
        )
        trakt_rows, trakt_invalid, trakt_error = await parse_with_cache(
            pool, results, stats, "trakt", "Trakt", parse_trakt_anime_movies,
        )
        errors += sum(1 for value in (api_error, kitsu_error, trakt_error) if value)

        rows = await pool.fetch(
            """SELECT m.id, m.tmdb_id, m.media_type, m.mal_id, m.anidb_id,
                      m.anilist_id, m.kitsu_id, m.tvdb_id, i.imdb_id AS title_imdb_id
               FROM anime_mappings m
               LEFT JOIN titles i ON i.id = m.tmdb_id AND i.media_type = m.media_type
               ORDER BY m.id"""
        )
        updates, overlay_stats = apply_anime_overlays(
            [dict(row) for row in rows],
            api_rows if api_error is None else [],
            kitsu_rows if kitsu_error is None else [],
            trakt_rows if trakt_error is None else [],
        )
        overlay_stats.api_rows = len(api_rows) if api_error is None else 0
        overlay_stats.api_invalid = api_invalid if api_error is None else 0
        overlay_stats.kitsu_rows = len(kitsu_rows) if kitsu_error is None else 0
        overlay_stats.kitsu_invalid = kitsu_invalid if kitsu_error is None else 0
        overlay_stats.trakt_rows = len(trakt_rows) if trakt_error is None else 0
        overlay_stats.trakt_invalid = trakt_invalid if trakt_error is None else 0
        stats["api"] = {"rows": overlay_stats.api_rows, "invalid": overlay_stats.api_invalid, "error": api_error}
        stats["kitsu"] = {"rows": overlay_stats.kitsu_rows, "invalid": overlay_stats.kitsu_invalid, "error": kitsu_error}
        stats["trakt"] = {"rows": overlay_stats.trakt_rows, "invalid": overlay_stats.trakt_invalid, "error": trakt_error}
        stats["overlay"] = overlay_stats.as_dict()
        stats["updates"] = len(updates)

        if not args.dry_run:
            applied = await apply_updates(pool, updates)
            stats["updated_rows"] = applied
            for spec in specs:
                result = results[spec.key]
                if result.state == "fetched" and result.text and result.error is None:
                    await save_source_payload(pool, spec, result.text, result.etag, result.last_modified)
        stats["duration_ms"] = int((time.monotonic() - started_mono) * 1000)
        LOG.info("result: %s", json.dumps(stats, ensure_ascii=False))
        if not args.dry_run:
            await record_job_run(
                pool,
                "failed" if errors else "succeeded",
                started,
                stats,
                "one or more overlay sources failed" if errors else None,
            )
        return 1 if errors else 0
    except asyncio.CancelledError:
        if not args.dry_run:
            try:
                await record_job_run(pool, "failed", started, stats, "interrupted by shutdown")
            except Exception:  # noqa: BLE001
                LOG.exception("Could not record interrupted anime overlay sync")
        raise
    except Exception as error:  # noqa: BLE001
        stats["duration_ms"] = int((time.monotonic() - started_mono) * 1000)
        stats["error"] = repr(error)
        LOG.exception("anime mappings overlay sync failed")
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
        LOG.info("anime mappings overlay catch-up run is due")
        try:
            await await_with_stop(run_once(args), stop)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            LOG.exception("anime mappings overlay catch-up failed")
    while not stop.is_set():
        next_at = next_run_at(datetime.now(timezone.utc), args.run_at, args.timezone)
        LOG.info("next anime mappings overlay: %s (%s %s)", next_at.isoformat(), args.run_at, args.timezone)
        if await sleep_or_stop(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()), stop):
            break
        try:
            await await_with_stop(run_once(args), stop)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001
            LOG.exception("anime mappings overlay failed")
    return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Overlay animeApi/Kitsu/Trakt mappings onto anime_mappings")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one overlay sync and exit (default)")
    mode.add_argument("--daemon", action="store_true", help="Run daily at the configured schedule")
    parser.add_argument("--dry-run", action="store_true")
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
