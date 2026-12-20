#!/usr/bin/env python3
"""Fill TV seasons that have an expected episode_count but no episode rows.

The source is TMDB's season endpoint in Russian and English. Existing episode
fields are never replaced with empty values; only genuinely missing fields are
filled. A season is marked in ``seasons.episodes_checked_at`` even when TMDB
has no episodes, so a failed/empty season is not retried on every run.

Usage:
    python3 scripts/backfill_missing_episodes.py --limit 3000
    python3 scripts/backfill_missing_episodes.py --ids 1399,1668 --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import html
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import aiohttp
import asyncpg

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cache_invalidation import invalidate_title_caches  # noqa: E402
from imdb_dataset import next_run_at  # noqa: E402
from worker_runtime import env_limit  # noqa: E402
from text_validation import clean_text, russian_text  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

TMDB_API_BASE = os.environ["TMDB_API_BASE"].rstrip("/")
TMDB_API_KEY = (os.environ["TMDB_API_KEY"] or "").strip()
TMDB_PROXY = (os.environ["TMDB_PROXY"] or "").strip() or None
RPS = max(0.5, float(os.environ["EPISODE_BACKFILL_RPS"]))
CONCURRENCY = max(1, int(os.environ["EPISODE_BACKFILL_CONCURRENCY"]))
LIMIT = env_limit("EPISODE_BACKFILL_LIMIT", 500)
RECHECK_DAYS = max(1, int(os.environ["EPISODE_BACKFILL_RECHECK_DAYS"]))
RUN_AT = os.environ["EPISODE_BACKFILL_RUN_AT"]
TIMEZONE = os.environ["EPISODE_BACKFILL_TIMEZONE"]
LOCK_NAME = "episodes-backfill"
LATIN_RE = re.compile(r"[A-Za-z]")
CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

TARGETS_SQL = f"""
SELECT s.id AS season_id, s.tmdb_id, s.season_number, s.episode_count,
       i.title_ru, i.title_en, i.original_title
FROM seasons s
JOIN titles i ON i.id = s.tmdb_id AND i.media_type = s.media_type
WHERE s.media_type = 'tv'
  AND s.season_number > 0
  AND COALESCE(s.episode_count, 0) > 0
  AND (SELECT count(*) FROM episodes e WHERE e.season_id = s.id) < COALESCE(s.episode_count, 0)
  AND (s.episodes_checked_at IS NULL OR s.episodes_checked_at < NOW() - INTERVAL '{RECHECK_DAYS} days')
  AND (cardinality($1::bigint[]) = 0 OR s.tmdb_id = ANY($1::bigint[]))
ORDER BY i.popularity DESC NULLS LAST, s.tmdb_id, s.season_number
LIMIT $2
"""

UPSERT_EPISODE_SQL = """
INSERT INTO episodes
  (season_id, episode_number, name_ru, name_en, overview_ru, overview_en,
   air_date, rating_tmdb, runtime, still_path)
VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
ON CONFLICT (season_id, episode_number) DO UPDATE SET
  name_ru=COALESCE(EXCLUDED.name_ru, episodes.name_ru),
  name_en=COALESCE(EXCLUDED.name_en, episodes.name_en),
  overview_ru=COALESCE(EXCLUDED.overview_ru, episodes.overview_ru),
  overview_en=COALESCE(EXCLUDED.overview_en, episodes.overview_en),
  air_date=COALESCE(EXCLUDED.air_date, episodes.air_date),
  rating_tmdb=COALESCE(EXCLUDED.rating_tmdb, episodes.rating_tmdb),
  runtime=COALESCE(EXCLUDED.runtime, episodes.runtime),
  still_path=COALESCE(EXCLUDED.still_path, episodes.still_path)
WHERE (episodes.name_ru, episodes.name_en, episodes.overview_ru, episodes.overview_en,
       episodes.air_date, episodes.rating_tmdb, episodes.runtime, episodes.still_path)
      IS DISTINCT FROM
      (COALESCE(EXCLUDED.name_ru, episodes.name_ru),
       COALESCE(EXCLUDED.name_en, episodes.name_en),
       COALESCE(EXCLUDED.overview_ru, episodes.overview_ru),
       COALESCE(EXCLUDED.overview_en, episodes.overview_en),
       COALESCE(EXCLUDED.air_date, episodes.air_date),
       COALESCE(EXCLUDED.rating_tmdb, episodes.rating_tmdb),
       COALESCE(EXCLUDED.runtime, episodes.runtime),
       COALESCE(EXCLUDED.still_path, episodes.still_path))
"""

MARK_SEASON_SQL = """
UPDATE seasons SET episodes_checked_at=NOW()
WHERE id=$1
"""


def english_text(value: Any) -> Optional[str]:
    text = clean_text(value)
    if not text or not LATIN_RE.search(text) or CYRILLIC_RE.search(text):
        return None
    return text


def valid_date(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not DATE_RE.match(value.strip()):
        return None
    try:
        datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError:
        return None
    return value.strip()


def image_url(value: Any) -> Optional[str]:
    text = clean_text(value)
    if not text:
        return None
    if text.startswith("http://") or text.startswith("https://"):
        return text
    if text.startswith("/"):
        return f"{os.environ['TMDB_IMAGE_BASE_W300']}{text}"
    return None


def episode_rows(payload_ru: Any, payload_en: Any) -> List[Dict[str, Any]]:
    def by_number(payload: Any) -> Dict[int, Dict[str, Any]]:
        result: Dict[int, Dict[str, Any]] = {}
        if not isinstance(payload, dict):
            return result
        for item in payload.get("episodes") or []:
            if not isinstance(item, dict):
                continue
            number = item.get("episode_number")
            if isinstance(number, int) and number > 0:
                result[number] = item
        return result

    ru = by_number(payload_ru)
    en = by_number(payload_en)
    rows: List[Dict[str, Any]] = []
    for number in sorted(set(ru) | set(en)):
        r = ru.get(number, {})
        e = en.get(number, {})
        name_ru = russian_text(r.get("name"))
        name_en = english_text(e.get("name")) or english_text(r.get("name"))
        overview_ru = russian_text(r.get("overview"))
        overview_en = english_text(e.get("overview")) or english_text(r.get("overview"))
        air_date = valid_date(e.get("air_date")) or valid_date(r.get("air_date"))
        rating = e.get("vote_average") if isinstance(e.get("vote_average"), (int, float)) else r.get("vote_average")
        runtime = e.get("runtime") if isinstance(e.get("runtime"), int) else r.get("runtime")
        still = image_url(e.get("still_path")) or image_url(r.get("still_path"))
        rows.append({
            "episode_number": number,
            "name_ru": name_ru,
            "name_en": name_en,
            "overview_ru": overview_ru,
            "overview_en": overview_en,
            "air_date": air_date,
            "rating_tmdb": float(rating) if isinstance(rating, (int, float)) and 0 < rating <= 10 else None,
            "runtime": runtime if isinstance(runtime, int) and runtime > 0 else None,
            "still_path": still,
        })
    return rows


class Limiter:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay:
            await asyncio.sleep(delay)


async def fetch_json(
    session: aiohttp.ClientSession,
    limiter: Limiter,
    path: str,
    params: Dict[str, str],
) -> tuple[int, Any]:
    for attempt in range(3):
        await limiter.wait()
        try:
            async with session.get(f"{TMDB_API_BASE}{path}", params=params, proxy=TMDB_PROXY, timeout=25) as response:
                if response.status == 200:
                    return 200, await response.json(content_type=None)
                if response.status == 404:
                    return 404, None
                if response.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                return response.status, None
        except (asyncio.TimeoutError, aiohttp.ClientError):
            await asyncio.sleep(1.0 * (attempt + 1))
    return 0, None


async def process_season(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    limiter: Limiter,
    row: Dict[str, Any],
    dry_run: bool,
) -> Dict[str, Any]:
    tmdb_id = int(row["tmdb_id"])
    season = int(row["season_number"])
    base = {"tmdb_id": tmdb_id, "season": season, "season_id": int(row["season_id"]), "rows": 0, "empty": False, "error": ""}
    params_ru = {"api_key": TMDB_API_KEY, "language": "ru-RU"}
    params_en = {"api_key": TMDB_API_KEY, "language": "en-US"}
    status_ru, payload_ru = await fetch_json(session, limiter, f"/tv/{tmdb_id}/season/{season}", params_ru)
    if status_ru == 404:
        if not dry_run:
            await pool.execute(MARK_SEASON_SQL, row["season_id"])
        base["empty"] = True
        return base
    if status_ru != 200:
        base["error"] = f"ru_http_{status_ru}"
        return base
    _, payload_en = await fetch_json(session, limiter, f"/tv/{tmdb_id}/season/{season}", params_en)
    episodes = episode_rows(payload_ru, payload_en)
    base["rows"] = len(episodes)
    if not episodes:
        base["empty"] = True
        if not dry_run:
            await pool.execute(MARK_SEASON_SQL, row["season_id"])
        return base
    if dry_run:
        return base
    async with pool.acquire() as conn:
        async with conn.transaction():
            for episode in episodes:
                await conn.execute(
                    UPSERT_EPISODE_SQL,
                    row["season_id"], episode["episode_number"], episode["name_ru"],
                    episode["name_en"], episode["overview_ru"], episode["overview_en"],
                    episode["air_date"], episode["rating_tmdb"], episode["runtime"],
                    episode["still_path"],
                )
            await conn.execute(MARK_SEASON_SQL, row["season_id"])
    await invalidate_title_caches(pool, "tv", int(row["tmdb_id"]), tv=True)
    return base


async def run(args: argparse.Namespace) -> int:
    if not TMDB_API_KEY:
        print("TMDB_API_KEY is required", file=sys.stderr, flush=True)
        return 1
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=2, max_size=args.concurrency + 2,
        server_settings={"application_name": "episode-backfill"},
    )
    lock = await pool.fetchval("SELECT pg_try_advisory_lock(hashtext($1))", LOCK_NAME)
    if not lock:
        print("another episode backfill is running; skipping", flush=True)
        await pool.close()
        return 0
    counts = {"targets": 0, "seasons": 0, "episodes": 0, "empty": 0, "errors": 0}
    try:
        ids = args.ids or []
        targets = [dict(row) for row in await pool.fetch(TARGETS_SQL, ids, args.limit)]
        counts["targets"] = len(targets)
        print(f"episode targets: {len(targets)}", flush=True)
        limiter = Limiter(args.rps)
        sem = asyncio.Semaphore(args.concurrency)
        async with aiohttp.ClientSession() as session:
            async def worker(row: Dict[str, Any]) -> None:
                async with sem:
                    try:
                        result = await process_season(pool, session, limiter, row, args.dry_run)
                        counts["seasons"] += 1
                        counts["episodes"] += result["rows"]
                        counts["empty"] += int(result["empty"])
                        counts["errors"] += int(bool(result["error"]))
                        if result["error"]:
                            print(f"{result['tmdb_id']} s{result['season']}: {result['error']}", flush=True)
                        if counts["seasons"] % 100 == 0:
                            print("progress:", counts, flush=True)
                    except Exception as error:  # noqa: BLE001
                        counts["errors"] += 1
                        print(f"{row.get('tmdb_id')} s{row.get('season_number')}: {error!r}", flush=True)
            await asyncio.gather(*(worker(row) for row in targets))
        print("result: " + " ".join(f"{key}={value}" for key, value in counts.items()), flush=True)
        return 0 if counts["errors"] == 0 else 1
    finally:
        await pool.fetchval("SELECT pg_advisory_unlock(hashtext($1))", LOCK_NAME)
        await pool.close()


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), args.run_at, args.timezone)
        print(f"next episode backfill: {next_at.isoformat()} ({args.run_at} {args.timezone})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"episode backfill failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill episodes for seasons with a positive expected count")
    parser.add_argument("--ids", default="", help="comma-separated TMDB ids")
    parser.add_argument("--limit", type=int, default=LIMIT)
    parser.add_argument("--rps", type=float, default=RPS)
    parser.add_argument("--concurrency", type=int, default=CONCURRENCY)
    parser.add_argument("--run-at", default=RUN_AT)
    parser.add_argument("--timezone", default=TIMEZONE)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    args.ids = [int(value) for value in args.ids.split(",") if value.strip().isdigit()]
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
