#!/usr/bin/env python3
"""
Background Worker for TheIntroDB (OpenAPI v3.0.0 compliant)
Continuously enriches the database with skip timestamps (intro, recap, credits, preview).
Prioritizes movies and TV series by rating from highest to lowest.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import signal
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import asyncpg

from skip_marker_utils import build_introdb_markers, markers_for_sql
from provider_quota import (
    INTRODB_BACKGROUND_LIMIT,
    INTRODB_DAILY_LIMIT,
    acquire_token,
    available_key,
    clear_key_cooldown,
    mark_key_exhausted,
    media_available,
    record_media_response,
    record_response,
    reserve_request,
    retry_after_from_headers,
)

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [IntroDB] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("introdb_worker")

# Environment & Configuration
DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
DATABASE_URL = os.environ["DATABASE_URL"]

# API Configuration
RAW_API_BASE = os.environ["INTRODB_API_BASE"]
INTRODB_API_BASE = RAW_API_BASE.strip().rstrip("/").removesuffix("/v3")
INTRODB_API_URL = f"{INTRODB_API_BASE}/v3/media"

# Support multiple API keys for automatic rotation on quota exhaustion
RAW_KEYS = os.environ["INTRODB_API_KEYS"]
API_KEYS: List[str] = [k.strip() for k in re.split(r"[,;\s]+", RAW_KEYS) if k.strip()]

# Worker enable flag (default: false, so requests are reserved for Lazy Cache)
ENABLE_INTRODB_WORKER = os.environ["ENABLE_INTRODB_WORKER"].lower() in ("true", "1", "yes")

# Rate limit configuration: OpenAPI spec allows 30 req / 10s (= 3.0 RPS)
DEFAULT_RPS = float(os.environ["INTRODB_RPS"])
BATCH_SIZE = int(os.environ["INTRODB_BATCH_SIZE"])


class TokenBucketLimiter:
    """Async token bucket rate limiter to stay strictly within API limits."""
    def __init__(self, rps: float, max_burst: float = 5.0):
        self.rate = rps
        self.capacity = max_burst
        self.tokens = max_burst
        self.last_update = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self):
        async with self._lock:
            while True:
                now = time.monotonic()
                elapsed = now - self.last_update
                self.last_update = now
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)

                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait_time = (1.0 - self.tokens) / self.rate
                await asyncio.sleep(wait_time)


class KeyManager:
    """Manages active API keys and rotation upon hitting daily limits."""
    def __init__(self, keys: List[str]):
        self.keys = list(keys)
        self.current_index = 0
        self.exhausted_until: Dict[str, float] = {}

    def get_current_key(self) -> Optional[str]:
        if not self.keys:
            return None
        now = time.monotonic()
        # Find next available non-exhausted key
        for _ in range(len(self.keys)):
            key = self.keys[self.current_index]
            reset_at = self.exhausted_until.get(key, 0.0)
            if now >= reset_at:
                return key
            self.current_index = (self.current_index + 1) % len(self.keys)
        # All keys currently exhausted
        return None

    def mark_exhausted(self, key: str, duration_sec: float):
        self.exhausted_until[key] = time.monotonic() + max(60.0, duration_sec)
        logger.warning(
            f"API Key {key[:10]}... exhausted. Pausing this key for {duration_sec:.0f}s. "
            f"Available keys remaining: {self.available_count()}"
        )
        self.current_index = (self.current_index + 1) % len(self.keys)

    def available_count(self) -> int:
        now = time.monotonic()
        return sum(1 for k in self.keys if now >= self.exhausted_until.get(k, 0.0))

    def min_wait_time(self) -> float:
        now = time.monotonic()
        if not self.exhausted_until:
            return 60.0
        waits = [max(0.0, reset_at - now) for reset_at in self.exhausted_until.values()]
        return min(waits) if waits else 60.0


class IntroDbWorker:
    def __init__(self, pool: asyncpg.Pool, key_mgr: KeyManager, rps: float = DEFAULT_RPS):
        self.pool = pool
        self.key_mgr = key_mgr
        self.limiter = TokenBucketLimiter(rps)
        self.running = True
        self.session: Optional[aiohttp.ClientSession] = None
        self.stats = {
            "processed": 0,
            "found": 0,
            "not_found": 0,
            "failed": 0,
            "movies_checked": 0,
            "episodes_checked": 0,
        }

    async def init_session(self):
        connector = aiohttp.TCPConnector(limit=10)
        timeout = aiohttp.ClientTimeout(total=20)
        self.session = aiohttp.ClientSession(connector=connector, timeout=timeout)

    async def close_session(self):
        if self.session and not self.session.closed:
            await self.session.close()

    async def fetch_media(
        self,
        tmdb_id: int,
        season: Optional[int] = None,
        episode: Optional[int] = None,
        imdb_id: Optional[str] = None,
    ) -> Tuple[str, Optional[Dict[str, Any]]]:
        """
        Queries TheIntroDB /v3/media.
        Returns:
            ("found", data_dict)
            ("not_found", None)
            ("rate_limited", None)
            ("error", None)
        """
        key = await available_key(self.pool, "introdb", self.key_mgr.keys)
        if self.key_mgr.keys and key is None:
            logger.warning("All IntroDB API keys are cooling down; stopping this pass.")
            return "rate_limited", None

        if not await media_available(self.pool, "introdb", tmdb_id, season, episode):
            logger.warning(f"IntroDB per-episode limit reached for tmdb_id={tmdb_id}.")
            return "rate_limited", None

        reservation = await reserve_request(
            self.pool, "introdb", True, INTRODB_DAILY_LIMIT, INTRODB_BACKGROUND_LIMIT
        )
        if reservation != "ok":
            logger.warning(f"IntroDB budget unavailable ({reservation}); stopping this pass.")
            return "rate_limited", None

        await acquire_token(self.pool, "introdb")

        headers = {
            "Accept": "application/json",
            "User-Agent": "KinoAPI-IntroDB-Worker/1.0",
        }
        if key:
            headers["Authorization"] = f"Bearer {key}"
            headers["api-key"] = key

        params: Dict[str, Any] = {"tmdb_id": tmdb_id, "details": "true"}
        if season is not None:
            params["season"] = season
        if episode is not None:
            params["episode"] = episode

        try:
            assert self.session is not None
            async with self.session.get(INTRODB_API_URL, params=params, headers=headers) as resp:
                await record_response(self.pool, "introdb", resp.headers)
                await record_media_response(self.pool, "introdb", tmdb_id, season, episode, resp.headers)

                if resp.status == 200:
                    await clear_key_cooldown(self.pool, "introdb", key)
                    return "found", await resp.json()

                if resp.status == 404:
                    # Fallback to IMDb ID if available and valid. This is a
                    # second HTTP request and must consume a second quota slot.
                    if imdb_id and re.match(r"^tt\d{5,12}$", imdb_id):
                        fallback_reservation = await reserve_request(
                            self.pool, "introdb", True, INTRODB_DAILY_LIMIT, INTRODB_BACKGROUND_LIMIT
                        )
                        if fallback_reservation != "ok":
                            return "rate_limited", None
                        await acquire_token(self.pool, "introdb")
                        fallback_params: Dict[str, Any] = {"imdb_id": imdb_id, "details": "true"}
                        if season is not None:
                            fallback_params["season"] = season
                        if episode is not None:
                            fallback_params["episode"] = episode
                        async with self.session.get(INTRODB_API_URL, params=fallback_params, headers=headers) as fb_resp:
                            await record_response(self.pool, "introdb", fb_resp.headers)
                            await record_media_response(self.pool, "introdb", tmdb_id, season, episode, fb_resp.headers)
                            if fb_resp.status == 200:
                                await clear_key_cooldown(self.pool, "introdb", key)
                                return "found", await fb_resp.json()
                            if fb_resp.status == 429:
                                return await self._handle_429(fb_resp, key)
                    return "not_found", None

                if resp.status == 429:
                    return await self._handle_429(resp, key)

                logger.warning(f"Unexpected HTTP {resp.status} for tmdb_id={tmdb_id}: {await resp.text()[:200]}")
                return "error", None

        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            logger.warning(f"Network error querying tmdb_id={tmdb_id}: {err}")
            return "error", None
        except Exception as err:
            logger.error(f"Unexpected exception querying tmdb_id={tmdb_id}: {err}")
            return "error", None

    async def _handle_429(self, resp: aiohttp.ClientResponse, key: Optional[str]) -> Tuple[str, None]:
        body = {}
        try:
            body = await resp.json()
        except Exception:
            pass

        wait = retry_after_from_headers(resp.headers, 10.0)
        code = body.get("code", "")
        if code == "usage_limit_exceeded":
            wait = max(wait, 3600.0)

        await mark_key_exhausted(self.pool, "introdb", key, wait, "rate_limited")
        logger.warning(f"IntroDB 429 ({code or 'rate limit'}). Key paused for {wait:.0f}s.")
        return "rate_limited", None

    async def save_timestamps(
        self,
        tmdb_id: int,
        media_type: str,
        season_number: Optional[int],
        episode_number: Optional[int],
        data: Dict[str, Any],
    ) -> bool:
        """Parses every segment, validates it and upserts the canonical row."""
        parsed = build_introdb_markers(data)
        markers = markers_for_sql(parsed)
        flags = parsed["flags"]
        if parsed["markers"] is None and not any(flags.values()):
            return False

        intro_start, intro_end, recap_start, recap_end, credits_start, credits_end, preview_start, preview_end = markers
        duration_ms = parsed.get("group_duration_ms")
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO skip_timestamps (
                    tmdb_id, media_type, season_number, episode_number,
                    intro_start, intro_end, recap_start, recap_end,
                    credits_start, credits_end, preview_start, preview_end,
                    duration_ms, source, updated_at, variants, no_intro, no_recap, no_credits, no_preview
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                        $13, 'theintrodb', NOW(), $14::jsonb, $15, $16, $17, $18)
                ON CONFLICT (tmdb_id, media_type, season_number, episode_number) DO UPDATE SET
                    intro_start = EXCLUDED.intro_start,
                    intro_end = EXCLUDED.intro_end,
                    recap_start = EXCLUDED.recap_start,
                    recap_end = EXCLUDED.recap_end,
                    credits_start = EXCLUDED.credits_start,
                    credits_end = EXCLUDED.credits_end,
                    preview_start = EXCLUDED.preview_start,
                    preview_end = EXCLUDED.preview_end,
                    duration_ms = EXCLUDED.duration_ms,
                    source = 'theintrodb',
                    updated_at = NOW(),
                    variants = EXCLUDED.variants,
                    no_intro = EXCLUDED.no_intro,
                    no_recap = EXCLUDED.no_recap,
                    no_credits = EXCLUDED.no_credits,
                    no_preview = EXCLUDED.no_preview;
            """, tmdb_id, media_type, season_number, episode_number,
                 intro_start, intro_end, recap_start, recap_end,
                 credits_start, credits_end, preview_start, preview_end, duration_ms,
                 json.dumps(parsed["variants"]), flags["no_intro"], flags["no_recap"],
                 flags["no_credits"], flags["no_preview"])
        return True

    async def update_movie_status(self, tmdb_id: int, status: str):
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE titles SET
                    introdb_status = $1,
                    introdb_updated_at = NOW(),
                    is_fully_scanned = (
                        tmdb_status IN ('done', 'ignored', 'failed')
                        AND apbugall_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND kp_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND shikimori_status IN ('done', 'ignored', 'failed')
                        AND myanimelist_status IN ('done', 'ignored', 'failed')
                    )
                WHERE id = $2 AND media_type = 'movie'
            """, status, tmdb_id)

    async def update_episode_status(self, ep_id: int, status: str):
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE episodes SET introdb_status = $1, introdb_updated_at = NOW() WHERE id = $2", status, ep_id)

    async def finalize_tv_show(self, tmdb_id: int):
        """When all episodes of a show are finished, set show's status to done or not_found."""
        async with self.pool.acquire() as conn:
            has_timestamps = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM skip_timestamps WHERE tmdb_id = $1 AND media_type = 'tv')",
                tmdb_id,
            )
            final_status = "done" if has_timestamps else "not_found"
            await conn.execute("""
                UPDATE titles SET
                    introdb_status = $1,
                    introdb_updated_at = NOW(),
                    is_fully_scanned = (
                        tmdb_status IN ('done', 'ignored', 'failed')
                        AND apbugall_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND kp_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND shikimori_status IN ('done', 'ignored', 'failed')
                        AND myanimelist_status IN ('done', 'ignored', 'failed')
                    )
                WHERE id = $2 AND media_type = 'tv'
            """, final_status, tmdb_id)

    async def process_movie(self, movie: asyncpg.Record) -> bool:
        tmdb_id = movie["id"]
        imdb_id = movie["imdb_id"]
        title = movie["title_ru"] or movie["title_en"] or f"Movie #{tmdb_id}"
        rating = movie["rating"] or 0.0

        status_result, data = await self.fetch_media(tmdb_id, imdb_id=imdb_id)
        if status_result == "rate_limited" and self.key_mgr.get_current_key():
            logger.info("Rotating to next active API key for movie...")
            status_result, data = await self.fetch_media(tmdb_id, imdb_id=imdb_id)

        if status_result == "found" and data:
            self.stats["processed"] += 1
            self.stats["movies_checked"] += 1
            saved = await self.save_timestamps(tmdb_id, "movie", None, None, data)
            if saved:
                await self.update_movie_status(tmdb_id, "done")
                self.stats["found"] += 1
                logger.info(f"✅ Found timestamps for movie '{title}' ({movie['year']}) [Rating: {rating:.1f}]")
                return True
            else:
                await self.update_movie_status(tmdb_id, "not_found")
                self.stats["not_found"] += 1
                return True

        elif status_result == "not_found":
            self.stats["processed"] += 1
            self.stats["movies_checked"] += 1
            await self.update_movie_status(tmdb_id, "not_found")
            self.stats["not_found"] += 1
            return True

        elif status_result == "rate_limited":
            return False

        else:
            self.stats["failed"] += 1
            # Leave pending for retry later
            await asyncio.sleep(2.0)
            return False

    async def process_tv_show(self, show: asyncpg.Record, max_items: Optional[int] = None) -> bool:
        tmdb_id = show["id"]
        title = show["title_ru"] or show["title_en"] or f"Series #{tmdb_id}"
        rating = show["rating"] or 0.0

        # Fetch pending episodes for this show
        async with self.pool.acquire() as conn:
            episodes = await conn.fetch("""
                SELECT e.id as ep_id, e.episode_number, s.season_number, s.tmdb_id, im.imdb_id,
                       e.name_ru, e.name_en
                FROM episodes e
                JOIN seasons s ON e.season_id = s.id
                JOIN titles im ON s.tmdb_id = im.id AND s.media_type = im.media_type
                WHERE s.tmdb_id = $1 AND s.media_type = 'tv' AND e.introdb_status = 'pending'
                ORDER BY s.season_number ASC, e.episode_number ASC
                LIMIT 100;
            """, tmdb_id)

        if not episodes:
            # No pending episodes exist for this show
            await self.finalize_tv_show(tmdb_id)
            return True

        logger.info(
            f"📺 Checking {len(episodes)} pending episodes for series '{title}' ({show['year']}) [Rating: {rating:.1f}]"
        )

        for ep in episodes:
            if not self.running:
                return False
            if max_items and self.stats["processed"] >= max_items:
                return False

            status_result, data = await self.fetch_media(
                tmdb_id=ep["tmdb_id"],
                season=ep["season_number"],
                episode=ep["episode_number"],
                imdb_id=ep["imdb_id"],
            )
            if status_result == "rate_limited" and self.key_mgr.get_current_key():
                logger.info("Rotating to next active API key for episode...")
                status_result, data = await self.fetch_media(
                    tmdb_id=ep["tmdb_id"],
                    season=ep["season_number"],
                    episode=ep["episode_number"],
                    imdb_id=ep["imdb_id"],
                )

            if status_result == "found" and data:
                self.stats["processed"] += 1
                self.stats["episodes_checked"] += 1
                saved = await self.save_timestamps(
                    ep["tmdb_id"], "tv", ep["season_number"], ep["episode_number"], data
                )
                if saved:
                    await self.update_episode_status(ep["ep_id"], "done")
                    self.stats["found"] += 1
                    ep_name = ep["name_ru"] or ep["name_en"] or f"S{ep['season_number']}E{ep['episode_number']}"
                    logger.info(f"  └─ ✅ S{ep['season_number']:02d}E{ep['episode_number']:02d}: '{ep_name}' found")
                else:
                    await self.update_episode_status(ep["ep_id"], "not_found")
                    self.stats["not_found"] += 1

            elif status_result == "not_found":
                self.stats["processed"] += 1
                self.stats["episodes_checked"] += 1
                await self.update_episode_status(ep["ep_id"], "not_found")
                self.stats["not_found"] += 1

            elif status_result == "rate_limited":
                return False

            else:
                self.stats["failed"] += 1
                await asyncio.sleep(2.0)

        # Check if more pending episodes remain for this show
        async with self.pool.acquire() as conn:
            remaining_count = await conn.fetchval("""
                SELECT count(*)
                FROM episodes e
                JOIN seasons s ON e.season_id = s.id
                WHERE s.tmdb_id = $1 AND s.media_type = 'tv' AND e.introdb_status = 'pending'
            """, tmdb_id)

        if remaining_count == 0:
            await self.finalize_tv_show(tmdb_id)

        return True

    async def get_next_targets(self) -> Tuple[Optional[asyncpg.Record], Optional[asyncpg.Record]]:
        """
        Retrieves the highest rated pending movie and TV show.
        Uses partial rating indexes for sub-millisecond lookups.
        """
        async with self.pool.acquire() as conn:
            movie = await conn.fetchrow("""
                SELECT id, imdb_id, title_ru, title_en, year,
                       GREATEST(COALESCE(rating_kp, 0::real), COALESCE(rating_imdb, 0::real), COALESCE(rating_tmdb, 0::real)) as rating,
                       COALESCE(popularity, 0::real) as popularity
                FROM titles
                WHERE media_type = 'movie' AND tmdb_status = 'done' AND introdb_status = 'pending'
                ORDER BY
                  GREATEST(COALESCE(rating_kp, 0::real), COALESCE(rating_imdb, 0::real), COALESCE(rating_tmdb, 0::real)) DESC,
                  popularity DESC NULLS LAST,
                  id ASC
                LIMIT 1;
            """)

            show = await conn.fetchrow("""
                SELECT id, imdb_id, title_ru, title_en, year,
                       GREATEST(COALESCE(rating_kp, 0::real), COALESCE(rating_imdb, 0::real), COALESCE(rating_tmdb, 0::real)) as rating,
                       COALESCE(popularity, 0::real) as popularity
                FROM titles
                WHERE media_type = 'tv' AND tmdb_status = 'done' AND introdb_status = 'pending'
                ORDER BY
                  GREATEST(COALESCE(rating_kp, 0::real), COALESCE(rating_imdb, 0::real), COALESCE(rating_tmdb, 0::real)) DESC,
                  popularity DESC NULLS LAST,
                  id ASC
                LIMIT 1;
            """)

        return movie, show

    async def check_orphan_episodes(self) -> Optional[asyncpg.Record]:
        """Fallback check for any pending episodes whose show might have finished earlier."""
        async with self.pool.acquire() as conn:
            return await conn.fetchrow("""
                SELECT s.tmdb_id as id, im.imdb_id, im.title_ru, im.title_en, im.year,
                       GREATEST(COALESCE(im.rating_kp, 0::real), COALESCE(im.rating_imdb, 0::real), COALESCE(im.rating_tmdb, 0::real)) as rating,
                       COALESCE(im.popularity, 0::real) as popularity
                FROM episodes e
                JOIN seasons s ON e.season_id = s.id
                JOIN titles im ON s.tmdb_id = im.id AND s.media_type = im.media_type
                WHERE e.introdb_status = 'pending'
                ORDER BY
                  GREATEST(COALESCE(im.rating_kp, 0::real), COALESCE(im.rating_imdb, 0::real), COALESCE(im.rating_tmdb, 0::real)) DESC,
                  im.popularity DESC NULLS LAST
                LIMIT 1;
            """)

    async def run_loop(self, max_items: Optional[int] = None):
        """Main background loop continuously pulling items by rating."""
        logger.info("🚀 IntroDB background worker started. Sorting by rating DESC.")
        last_log = time.monotonic()
        last_reset = time.monotonic()

        while self.running:
            if max_items and self.stats["processed"] >= max_items:
                logger.info(f"Target count of {max_items} reached. Stopping.")
                break

            # If all configured keys are currently exhausted, sleep until quota reset
            if self.key_mgr.keys and not self.key_mgr.get_current_key():
                wait_time = max(10.0, self.key_mgr.min_wait_time())
                hours = wait_time / 3600.0
                logger.warning(f"⏳ Daily quota reached on all keys. Sleeping for {wait_time:.0f}s ({hours:.1f}h) until reset...")
                await asyncio.sleep(min(wait_time, 300.0))
                continue

            now = time.monotonic()
            if now - last_reset > 6 * 3600.0:
                last_reset = now
                await reset_expired_not_found(self.pool)

            movie, show = await self.get_next_targets()

            # If no pending TV shows found in titles, check for orphan pending episodes
            if not show:
                orphan = await self.check_orphan_episodes()
                if orphan:
                    show = orphan

            if not movie and not show:
                reset_counts = await reset_expired_not_found(self.pool)
                if any(v > 0 for v in reset_counts.values()):
                    logger.info("Found expired not_found records; resuming processing queue.")
                    continue
                logger.info("All movies and TV series have been processed! Sleeping for 60 seconds...")
                await asyncio.sleep(60)
                continue

            # Decide whether to process movie or series based on highest rating & popularity
            if movie and show:
                movie_score = (movie["rating"] or 0.0, movie["popularity"] or 0.0)
                show_score = (show["rating"] or 0.0, show["popularity"] or 0.0)
                if movie_score >= show_score:
                    await self.process_movie(movie)
                else:
                    await self.process_tv_show(show, max_items=max_items)
            elif movie:
                await self.process_movie(movie)
            else:
                assert show is not None
                await self.process_tv_show(show, max_items=max_items)

            # Periodic status log
            now = time.monotonic()
            if now - last_log > 30.0:
                last_log = now
                p = self.stats["processed"]
                f = self.stats["found"]
                nf = self.stats["not_found"]
                hit_rate = (f / p * 100) if p > 0 else 0.0
                logger.info(
                    f"📊 Status: processed={p} | found={f} ({hit_rate:.1f}%) | "
                    f"not_found={nf} | movies={self.stats['movies_checked']} | episodes={self.stats['episodes_checked']}"
                )


async def print_stats(pool: asyncpg.Pool):
    """Outputs current IntroDB coverage across database."""
    async with pool.acquire() as conn:
        movie_stats = await conn.fetch("""
            SELECT introdb_status, count(*) as count
            FROM titles
            WHERE media_type = 'movie'
            GROUP BY introdb_status
            ORDER BY count DESC;
        """)

        tv_show_stats = await conn.fetch("""
            SELECT introdb_status, count(*) as count
            FROM titles
            WHERE media_type = 'tv'
            GROUP BY introdb_status
            ORDER BY count DESC;
        """)

        episode_stats = await conn.fetch("""
            SELECT introdb_status, count(*) as count
            FROM episodes
            GROUP BY introdb_status
            ORDER BY count DESC;
        """)

        total_timestamps = await conn.fetchval("SELECT count(*) FROM skip_timestamps;")

        print("\n================ INTRODB DATABASE STATS ================")
        print(f"Total Skip Timestamps Saved: {total_timestamps:,}\n")

        print("Movies (titles):")
        for r in movie_stats:
            print(f"  {r['introdb_status']:<12}: {r['count']:,}")

        print("\nTV Shows (titles):")
        for r in tv_show_stats:
            print(f"  {r['introdb_status']:<12}: {r['count']:,}")

        print("\nEpisodes (episodes):")
        for r in episode_stats:
            print(f"  {r['introdb_status']:<12}: {r['count']:,}")

        print("========================================================\n")


async def reset_expired_not_found(pool: asyncpg.Pool) -> Dict[str, int]:
    """
    Resets expired 'not_found' statuses back to 'pending'.
    - Recent titles (released within last 60 days or this year): re-checked after 3 days.
    - Older titles: re-checked after 30 days (rolling reset in batches prioritized by rating).
    """
    async with pool.acquire() as conn:
        res_m_recent = await conn.execute("""
            UPDATE titles
            SET introdb_status = 'pending', introdb_updated_at = NOW()
            WHERE introdb_status = 'not_found'
              AND introdb_updated_at < NOW() - INTERVAL '3 days'
              AND (
                (release_date IS NOT NULL AND release_date >= (CURRENT_DATE - INTERVAL '60 days')::text)
                OR (year >= EXTRACT(YEAR FROM CURRENT_DATE)::int)
              );
        """)
        res_e_recent = await conn.execute("""
            UPDATE episodes
            SET introdb_status = 'pending', introdb_updated_at = NOW()
            WHERE introdb_status = 'not_found'
              AND introdb_updated_at < NOW() - INTERVAL '3 days'
              AND (air_date IS NOT NULL AND air_date >= (CURRENT_DATE - INTERVAL '60 days')::text);
        """)

        res_m_old = await conn.execute("""
            WITH targets AS (
                SELECT id FROM titles
                WHERE introdb_status = 'not_found'
                  AND media_type = 'movie'
                  AND introdb_updated_at < NOW() - INTERVAL '30 days'
                ORDER BY GREATEST(COALESCE(rating_kp, 0), COALESCE(rating_imdb, 0), COALESCE(rating_tmdb, 0)) DESC,
                         popularity DESC NULLS LAST
                LIMIT 25000
            )
            UPDATE titles m
            SET introdb_status = 'pending', introdb_updated_at = NOW()
            FROM targets t
            WHERE m.id = t.id AND m.media_type = 'movie';
        """)

        res_tv_old = await conn.execute("""
            WITH targets AS (
                SELECT id FROM titles
                WHERE introdb_status = 'not_found'
                  AND media_type = 'tv'
                  AND introdb_updated_at < NOW() - INTERVAL '30 days'
                ORDER BY GREATEST(COALESCE(rating_kp, 0), COALESCE(rating_imdb, 0), COALESCE(rating_tmdb, 0)) DESC,
                         popularity DESC NULLS LAST
                LIMIT 10000
            )
            UPDATE titles m
            SET introdb_status = 'pending', introdb_updated_at = NOW()
            FROM targets t
            WHERE m.id = t.id AND m.media_type = 'tv';
        """)

        res_e_old = await conn.execute("""
            WITH targets AS (
                SELECT id FROM episodes
                WHERE introdb_status = 'not_found'
                  AND introdb_updated_at < NOW() - INTERVAL '30 days'
                LIMIT 50000
            )
            UPDATE episodes e
            SET introdb_status = 'pending', introdb_updated_at = NOW()
            FROM targets t
            WHERE e.id = t.id;
        """)

        res_tv_sync = await conn.execute("""
            UPDATE titles im
            SET introdb_status = 'pending', introdb_updated_at = NOW()
            WHERE im.media_type = 'tv'
              AND im.introdb_status != 'pending'
              AND EXISTS (
                SELECT 1 FROM seasons s
                JOIN episodes e ON e.season_id = s.id
                WHERE s.tmdb_id = im.id AND s.media_type = 'tv' AND e.introdb_status = 'pending'
              );
        """)

    def _parse_count(tag: str) -> int:
        parts = tag.split()
        return int(parts[-1]) if parts and parts[-1].isdigit() else 0

    counts = {
        "recent_movies": _parse_count(res_m_recent),
        "recent_episodes": _parse_count(res_e_recent),
        "old_movies": _parse_count(res_m_old),
        "old_tv": _parse_count(res_tv_old),
        "old_episodes": _parse_count(res_e_old),
        "tv_synced": _parse_count(res_tv_sync),
    }
    total_reset = sum(counts.values())
    if total_reset > 0:
        logger.info(f"🔄 Expired not_found reset: {counts} (total {total_reset} items returned to pending queue)")
    return counts


async def reset_processing(pool: asyncpg.Pool):
    async with pool.acquire() as conn:
        m_reset = await conn.execute("UPDATE titles SET introdb_status = 'pending' WHERE introdb_status = 'processing';")
        e_reset = await conn.execute("UPDATE episodes SET introdb_status = 'pending' WHERE introdb_status = 'processing';")
        logger.info(f"Reset {m_reset} movies and {e_reset} episodes back to pending.")


async def main_async():
    parser = argparse.ArgumentParser(description="TheIntroDB Background Worker")
    parser.add_argument("--daemon", action="store_true", default=True, help="Run continuously in background")
    parser.add_argument("--limit", type=int, default=None, help="Process up to N items and stop")
    parser.add_argument("--stats", action="store_true", help="Print database stats and exit")
    parser.add_argument("--reset-processing", action="store_true", help="Reset stuck 'processing' rows to 'pending'")
    parser.add_argument("--reset-expired", action="store_true", help="Reset expired 'not_found' rows to 'pending'")
    parser.add_argument("--force", action="store_true", help="Run worker even if ENABLE_INTRODB_WORKER is false")
    args = parser.parse_args()

    # Parse connection
    if DATABASE_URL:
        pool = await asyncpg.create_pool(DATABASE_URL, min_size=2, max_size=10)
    else:
        pool = await asyncpg.create_pool(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
            min_size=2,
            max_size=10,
        )

    if args.stats:
        await print_stats(pool)
        await pool.close()
        return

    if args.reset_processing:
        await reset_processing(pool)
        await pool.close()
        return

    if args.reset_expired:
        await reset_expired_not_found(pool)
        await pool.close()
        return

    if not ENABLE_INTRODB_WORKER and not args.force and not args.limit:
        logger.info("⏸ IntroDB background worker is disabled (ENABLE_INTRODB_WORKER=false). Exiting to reserve quota for Lazy Cache.")
        await pool.close()
        return

    # Check advisory lock so only one worker runs concurrently
    async with pool.acquire() as conn:
        locked = await conn.fetchval("SELECT pg_try_advisory_lock(hashtext('introdb-worker'))")
        if not locked:
            logger.error("Another introdb_worker instance is already running (advisory lock held). Exiting.")
            await pool.close()
            sys.exit(1)

    key_mgr = KeyManager(API_KEYS)
    if API_KEYS:
        logger.info(f"Configured with {len(API_KEYS)} IntroDB API key(s).")
    else:
        logger.warning("No INTRODB_API_KEY configured. Running in unauthenticated mode (500 req/day limit).")

    worker = IntroDbWorker(pool, key_mgr, rps=DEFAULT_RPS)
    await worker.init_session()

    # Signal handlers
    def stop_signal():
        logger.info("Received termination signal. Shutting down gracefully...")
        worker.running = False

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_signal)

    try:
        await worker.run_loop(max_items=args.limit)
    finally:
        await worker.close_session()
        async with pool.acquire() as conn:
            await conn.execute("SELECT pg_advisory_unlock(hashtext('introdb-worker'))")
        await pool.close()
        logger.info("👋 IntroDB background worker stopped.")


def main():
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        logger.info("Stopped by user.")


if __name__ == "__main__":
    main()
