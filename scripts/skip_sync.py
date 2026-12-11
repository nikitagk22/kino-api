"""SkipDB / AniSkip import and background sync.

SkipDB is seeded once from the full approved dump. After that, new data comes
from the SkipDB API through a priority queue (skipdb_sync_state), not from a
daily dump. AniSkip is a weekly full CSV snapshot guarded by its SHA-256.
"""

from __future__ import annotations

import os
import csv
import hashlib
import io
import json
import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import aiohttp
import asyncpg

from provider_quota import (
    SKIPDB_API_CAPACITY,
    SKIPDB_API_DAILY_LIMIT,
    SKIPDB_API_REFILL_PER_SEC,
    acquire_token,
    record_media_response,
    record_response,
    reserve_request,
    retry_after_from_headers,
)

logger = logging.getLogger("skip_sync")

SKIPDB_DUMP_URL = os.environ["SKIPDB_DUMP_URL"]
ANISKIP_DUMP_URL = os.environ["ANISKIP_DUMP_URL"]
SKIPDB_API_URL = os.environ["SKIPDB_API_URL"]
SKIPDB_POSITIVE_TTL_DAYS = 7
SKIPDB_NEGATIVE_TTL_DAYS = 14
SKIPDB_ERROR_TTL_MINUTES = 10


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_date(value: Any) -> Optional[date]:
    if not value or not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


async def _dump_state(pool: asyncpg.Pool, source: str) -> Optional[asyncpg.Record]:
    return await pool.fetchrow("SELECT * FROM external_dump_state WHERE source=$1", source)


async def _save_dump_state(
    pool: asyncpg.Pool,
    source: str,
    etag: Optional[str],
    sha256: str,
    dump_date: Optional[date],
    rows: int,
) -> None:
    await pool.execute(
        """INSERT INTO external_dump_state (source, etag, sha256, dump_date, rows, fetched_at, updated_at)
           VALUES ($1,$2,$3,$4,$5,NOW(),NOW())
           ON CONFLICT (source) DO UPDATE SET
             etag=EXCLUDED.etag, sha256=EXCLUDED.sha256, dump_date=EXCLUDED.dump_date,
             rows=EXCLUDED.rows, fetched_at=NOW(), updated_at=NOW()""",
        source, etag, sha256, dump_date, rows,
    )


async def seed_skipdb_dump(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("SkipDB: downloading full approved dump...")
    async with session.get(SKIPDB_DUMP_URL, timeout=aiohttp.ClientTimeout(total=300)) as resp:
        resp.raise_for_status()
        raw = await resp.read()
        etag = resp.headers.get("ETag")

    sha256 = hashlib.sha256(raw).hexdigest()
    state = await _dump_state(pool, "skipdb")
    if state and state["sha256"] == sha256 and (state["rows"] or 0) > 0:
        logger.info("SkipDB: dump unchanged (%s rows), skipping.", state["rows"])
        return 0

    payload = json.loads(raw.decode("utf-8"))
    segments = payload.get("segments") or []
    generated = _parse_datetime(payload.get("generated_at"))
    dump_date = generated.date() if generated else datetime.now(timezone.utc).date()
    fetched = datetime.now(timezone.utc)

    records: List[Tuple[Any, ...]] = []
    for item in segments:
        if item.get("status") and item["status"] != "approved":
            continue
        if not item.get("imdb_id"):
            continue
        if item.get("segment_type") not in ("intro", "recap", "outro", "preview"):
            continue
        duration = item.get("duration_ms")
        records.append((
            str(item.get("id")) if item.get("id") is not None else None,
            "dump",
            item.get("imdb_id"),
            item.get("media_type") or "series",
            item.get("season"),
            item.get("episode"),
            item.get("segment_type"),
            int(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
            int(item.get("start_ms") or 0),
            int(item["end_ms"]) if item.get("end_ms") is not None else None,
            None,
            None,
            None,
            int(item.get("votes_up") or 0),
            int(item.get("votes_down") or 0),
            int(item.get("score") or 0),
            _parse_datetime(item.get("updated_at")),
            fetched,
            dump_date,
        ))

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM skipdb_segments WHERE source='dump'")
            await conn.copy_records_to_table(
                "skipdb_segments",
                records=records,
                columns=[
                    "source_id", "source", "imdb_id", "media_type", "season_number",
                    "episode_number", "segment_type", "duration_ms", "start_ms", "end_ms",
                    "match", "offset_ms", "confidence", "votes_up", "votes_down", "score",
                    "source_updated_at", "fetched_at", "dump_date",
                ],
            )
            await conn.execute(
                """INSERT INTO skipdb_sync_state
                     (imdb_id, media_type, season_number, episode_number, duration_ms, priority, next_refresh_at)
                   SELECT imdb_id, media_type, COALESCE(season_number, 0), COALESCE(episode_number, 0),
                          duration_ms, 0, NOW()
                   FROM skipdb_segments
                   WHERE source='dump'
                   GROUP BY 1,2,3,4,5
                   ON CONFLICT ON CONSTRAINT skipdb_sync_state_identity DO NOTHING"""
            )
            await conn.execute(
                """UPDATE skipdb_sync_state s
                   SET priority = 50
                   FROM titles i
                   WHERE i.imdb_id = s.imdb_id
                     AND i.media_type = 'tv'
                     AND i.release_date IS NOT NULL
                     AND i.release_date >= to_char(NOW() - INTERVAL '60 days', 'YYYY-MM-DD')"""
            )

    await _save_dump_state(pool, "skipdb", etag, sha256, dump_date, len(records))
    logger.info("SkipDB: imported %s approved segments.", len(records))
    return len(records)


async def _upsert_api_segments(
    pool: asyncpg.Pool,
    row: asyncpg.Record,
    segments: Dict[str, Any],
) -> Tuple[str, Dict[str, bool]]:
    flags = {"no_intro": False, "no_recap": False, "no_outro": False, "no_preview": False}
    records: List[Tuple[Any, ...]] = []
    mapping = {"intro": "intro", "recap": "recap", "outro": "outro", "preview": "preview"}
    for key, segment_type in mapping.items():
        segment = segments.get(key)
        if not isinstance(segment, dict) or not isinstance(segment.get("start_ms"), (int, float)):
            continue
        if segment.get("start_ms") == 0 and segment.get("end_ms") == 0:
            flags["no_outro" if key == "outro" else f"no_{key}"] = True
            continue
        records.append((
            row["imdb_id"],
            row["media_type"],
            row["season_number"] if row["media_type"] == "series" else None,
            row["episode_number"] if row["media_type"] == "series" else None,
            segment_type,
            row["duration_ms"],
            int(segment["start_ms"]),
            int(segment["end_ms"]) if segment.get("end_ms") is not None else None,
            segment.get("match"),
            int(segment["offset_ms"]) if isinstance(segment.get("offset_ms"), (int, float)) else None,
            float(segment["confidence"]) if isinstance(segment.get("confidence"), (int, float)) else None,
            datetime.now(timezone.utc),
        ))

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """DELETE FROM skipdb_segments
                   WHERE imdb_id=$1 AND media_type=$2
                     AND season_number IS NOT DISTINCT FROM $3
                     AND episode_number IS NOT DISTINCT FROM $4
                     AND duration_ms IS NOT DISTINCT FROM $5
                     AND source='api'""",
                row["imdb_id"], row["media_type"],
                row["season_number"] if row["media_type"] == "series" else None,
                row["episode_number"] if row["media_type"] == "series" else None,
                row["duration_ms"],
            )
            for record in records:
                await conn.execute(
                    """INSERT INTO skipdb_segments
                         (source, imdb_id, media_type, season_number, episode_number, segment_type,
                          duration_ms, start_ms, end_ms, match, offset_ms, confidence, fetched_at)
                       VALUES ('api',$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)""",
                    *record,
                )

            has_data = bool(records) or any(flags.values())
            status = "ok" if has_data else "not_found"
            ttl = f"{SKIPDB_POSITIVE_TTL_DAYS if has_data else SKIPDB_NEGATIVE_TTL_DAYS} days"
            await conn.execute(
                """UPDATE skipdb_sync_state
                   SET status=$1, flags=$2::jsonb, fetched_at=NOW(),
                       next_refresh_at=NOW()+($3::text)::interval,
                       attempts=attempts+1, last_error=NULL, updated_at=NOW()
                   WHERE id=$4""",
                status, json.dumps(flags), ttl, row["id"],
            )

            tmdb_media = "tv" if row["media_type"] == "series" else "movie"
            tmdb = await conn.fetchrow(
                "SELECT id, media_type FROM titles WHERE imdb_id=$1 AND media_type=$2 LIMIT 1",
                row["imdb_id"], tmdb_media,
            )
            if tmdb:
                await conn.execute(
                    """DELETE FROM skip_timestamp_cuts
                       WHERE tmdb_id=$1 AND media_type=$2
                         AND season_number IS NOT DISTINCT FROM $3
                         AND episode_number IS NOT DISTINCT FROM $4
                         AND provider='skipdb'""",
                    tmdb["id"], tmdb["media_type"],
                    row["season_number"] if tmdb["media_type"] == "tv" else None,
                    row["episode_number"] if tmdb["media_type"] == "tv" else None,
                )
                await conn.execute(
                    """DELETE FROM skip_timestamp_providers
                       WHERE tmdb_id=$1 AND media_type=$2
                         AND season_number IS NOT DISTINCT FROM $3
                         AND episode_number IS NOT DISTINCT FROM $4
                         AND provider='skipdb'""",
                    tmdb["id"], tmdb["media_type"],
                    row["season_number"] if tmdb["media_type"] == "tv" else None,
                    row["episode_number"] if tmdb["media_type"] == "tv" else None,
                )
                # Keep the canonical row: skip_timestamps is the merged cache
                # and may contain TheIntroDB/AniSkip segments.  Invalidating
                # the SkipDB cuts/providers above is enough for the API to
                # rebuild the merged row on the next request.
    return status, flags


async def _enqueue_skipdb_gaps(pool: asyncpg.Pool) -> int:
    """Queues episodes of ongoing/recent shows that have no SkipDB data yet."""
    try:
        result = await pool.execute(
            """INSERT INTO skipdb_sync_state
                 (imdb_id, media_type, season_number, episode_number, duration_ms, priority, next_refresh_at)
               SELECT i.imdb_id, 'series', s.season_number, e.episode_number,
                      COALESCE(e.runtime, i.runtime) * 60000, 50, NOW()
               FROM titles i
               JOIN seasons s ON s.tmdb_id = i.id AND s.media_type = 'tv'
               JOIN episodes e ON e.season_id = s.id
               WHERE i.imdb_id IS NOT NULL AND i.imdb_id <> ''
                 AND e.air_date IS NOT NULL
                 AND e.air_date >= to_char(NOW() - INTERVAL '60 days', 'YYYY-MM-DD')
                 AND NOT EXISTS (
                   SELECT 1 FROM skipdb_segments seg
                   WHERE seg.imdb_id = i.imdb_id
                     AND seg.season_number = s.season_number
                     AND seg.episode_number = e.episode_number
                 )
               ON CONFLICT ON CONSTRAINT skipdb_sync_state_identity DO NOTHING"""
        )
        return int(result.split()[-1]) if result and result.split()[-1].isdigit() else 0
    except Exception as exc:  # noqa: BLE001
        logger.warning("SkipDB gap enqueue skipped: %s", exc)
        return 0


async def sync_skipdb_api(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    max_requests: int = SKIPDB_API_DAILY_LIMIT,
    lease_minutes: int = 15,
) -> int:
    queued = await _enqueue_skipdb_gaps(pool)
    if queued:
        logger.info("SkipDB API: queued %s gap rows.", queued)
    attempted = 0
    processed = 0
    while attempted < max_requests:
        rows = await pool.fetch(
            f"""WITH due AS (
                  SELECT id FROM skipdb_sync_state
                  WHERE next_refresh_at <= NOW()
                  ORDER BY (status='pending') DESC, priority DESC, demand_count DESC, next_refresh_at
                  LIMIT 50
                  FOR UPDATE SKIP LOCKED
                )
                UPDATE skipdb_sync_state s
                SET next_refresh_at = NOW() + INTERVAL '{int(lease_minutes)} minutes', updated_at=NOW()
                FROM due WHERE s.id=due.id
                RETURNING s.*"""
        )
        if not rows:
            logger.info("SkipDB API: no due rows.")
            break

        stop = False
        for row in rows:
            reservation = await reserve_request(
                pool, "skipdb_api", True, SKIPDB_API_DAILY_LIMIT, SKIPDB_API_DAILY_LIMIT
            )
            if reservation != "ok":
                logger.info("SkipDB API: daily budget unavailable (%s), stopping.", reservation)
                stop = True
                break

            await acquire_token(pool, "skipdb_api", SKIPDB_API_CAPACITY, SKIPDB_API_REFILL_PER_SEC)
            attempted += 1
            params: Dict[str, Any] = {"imdb_id": row["imdb_id"], "adjust": "conservative"}
            if row["media_type"] == "series":
                params["season"] = row["season_number"]
                params["episode"] = row["episode_number"]
            if row["duration_ms"]:
                params["duration"] = max(1, round(row["duration_ms"] / 1000))

            try:
                async with session.get(SKIPDB_API_URL, params=params, timeout=20) as resp:
                    await record_response(pool, "skipdb_api", resp.headers)
                    tmdb_media = "tv" if row["media_type"] == "series" else "movie"
                    tmdb_row = await pool.fetchrow(
                        "SELECT id FROM titles WHERE imdb_id=$1 AND media_type=$2 LIMIT 1",
                        row["imdb_id"], tmdb_media,
                    )
                    if tmdb_row:
                        await record_media_response(
                            pool, "skipdb_api", tmdb_row["id"],
                            row["season_number"], row["episode_number"], resp.headers,
                        )
                    if resp.status == 429:
                        wait = retry_after_from_headers(resp.headers, 60.0)
                        await pool.execute(
                            """UPDATE skipdb_sync_state
                               SET status='rate_limited', next_refresh_at=NOW()+($1::int * INTERVAL '1 second'),
                                   last_error='HTTP 429', updated_at=NOW()
                               WHERE id=$2""",
                            int(wait), row["id"],
                        )
                        stop = True
                        break
                    if resp.status != 200:
                        await pool.execute(
                            """UPDATE skipdb_sync_state
                               SET status='error', next_refresh_at=NOW()+($1::int * INTERVAL '1 minute'),
                                   last_error=$2, updated_at=NOW()
                               WHERE id=$3""",
                            SKIPDB_ERROR_TTL_MINUTES, f"HTTP {resp.status}", row["id"],
                        )
                        if attempted >= max_requests:
                            stop = True
                            break
                        continue
                    payload = await resp.json()
                    segments = payload.get("segments") or {}
                    await _upsert_api_segments(pool, row, segments)
                    processed += 1
            except Exception as exc:  # noqa: BLE001
                await pool.execute(
                    """UPDATE skipdb_sync_state
                       SET status='error', next_refresh_at=NOW()+($1::int * INTERVAL '1 minute'),
                           last_error=$2, updated_at=NOW()
                       WHERE id=$3""",
                    SKIPDB_ERROR_TTL_MINUTES, str(exc)[:500], row["id"],
                )
            if attempted >= max_requests:
                stop = True
                break

        if stop:
            break

    logger.info("SkipDB API: attempted %s, processed %s.", attempted, processed)
    return processed


async def sync_aniskip_dump(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("AniSkip: checking public CSV dump...")
    async with session.get(ANISKIP_DUMP_URL, timeout=aiohttp.ClientTimeout(total=300)) as resp:
        resp.raise_for_status()
        raw = await resp.read()
        etag = resp.headers.get("ETag")

    sha256 = hashlib.sha256(raw).hexdigest()
    state = await _dump_state(pool, "aniskip")
    if state and state["sha256"] == sha256 and (state["rows"] or 0) > 0:
        logger.info("AniSkip: dump unchanged (%s rows), skipping.", state["rows"])
        return 0

    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    fetched = datetime.now(timezone.utc)
    records: List[Tuple[Any, ...]] = []
    for item in reader:
        try:
            anime_id = int(item["anime_id"])
            episode = float(item["episode_number"])
            votes = int(float(item.get("votes") or 0))
            start = float(item["start_time"])
        except (KeyError, TypeError, ValueError):
            continue
        end = None
        if item.get("end_time") not in (None, ""):
            try:
                end = float(item["end_time"])
            except ValueError:
                end = None
        length = None
        if item.get("episode_length") not in (None, ""):
            try:
                length = float(item["episode_length"])
            except ValueError:
                length = None
        records.append((
            anime_id, episode, item.get("provider_name"), item.get("skip_type"),
            votes, start, end, length, _parse_date(item.get("submit_date")), fetched,
        ))

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                CREATE TEMP TABLE aniskip_new (
                  anime_id INTEGER NOT NULL,
                  episode_number REAL NOT NULL,
                  provider_name TEXT,
                  skip_type TEXT NOT NULL,
                  votes INTEGER NOT NULL,
                  start_time REAL NOT NULL,
                  end_time REAL,
                  episode_length REAL,
                  submit_date DATE
                ) ON COMMIT DROP
                """
            )
            await conn.copy_records_to_table(
                "aniskip_new",
                records=[
                    (anime_id, episode, provider, skip_type, votes, start, end, length, submit)
                    for anime_id, episode, provider, skip_type, votes, start, end, length, submit, _fetched in records
                ],
                columns=[
                    "anime_id", "episode_number", "provider_name", "skip_type", "votes",
                    "start_time", "end_time", "episode_length", "submit_date",
                ],
            )
            key_columns = (
                "anime_id", "episode_number", "provider_name", "skip_type", "votes",
                "start_time", "end_time", "episode_length", "submit_date",
            )
            # Without an index the DELETE's NOT EXISTS becomes a nested loop
            # over two 77k-row sets.  A plain btree on the leading columns is
            # enough for the planner to choose a hash/merge join.
            await conn.execute(
                "CREATE INDEX ON aniskip_new (anime_id, episode_number, skip_type, start_time)"
            )
            await conn.execute("ANALYZE aniskip_new")
            partition = ", ".join(key_columns)
            digest = f"md5(row_to_json(ROW({partition}))::text)"
            await conn.execute(
                f"""
                WITH new_rows AS (
                  SELECT *, row_number() OVER (PARTITION BY {partition}) AS rn,
                         {digest} AS digest
                    FROM aniskip_new
                ), old_rows AS (
                  SELECT id, {', '.join(key_columns)},
                         row_number() OVER (PARTITION BY {partition}) AS rn,
                         {digest} AS digest
                    FROM aniskip_segments
                )
                DELETE FROM aniskip_segments a
                 USING old_rows o
                 WHERE a.id = o.id
                   AND NOT EXISTS (
                     SELECT 1 FROM new_rows n
                      WHERE n.digest = o.digest AND n.rn = o.rn
                   )
                """
            )
            inserted = await conn.execute(
                f"""
                WITH new_rows AS (
                  SELECT *, row_number() OVER (PARTITION BY {partition}) AS rn,
                         {digest} AS digest
                    FROM aniskip_new
                ), old_rows AS (
                  SELECT id, {', '.join(key_columns)},
                         row_number() OVER (PARTITION BY {partition}) AS rn,
                         {digest} AS digest
                    FROM aniskip_segments
                )
                INSERT INTO aniskip_segments ({', '.join(key_columns)}, fetched_at)
                SELECT {', '.join(f'n.{column}' for column in key_columns)}, $1
                  FROM new_rows n
                 WHERE NOT EXISTS (
                   SELECT 1 FROM old_rows o
                    WHERE o.digest = n.digest AND o.rn = n.rn
                 )
                """,
                fetched,
            )
            logger.info("AniSkip: %s rows changed (multiset diff).", inserted.split()[-1])

    await _save_dump_state(pool, "aniskip", etag, sha256, datetime.now(timezone.utc).date(), len(records))
    logger.info("AniSkip: imported %s rows.", len(records))
    return len(records)
