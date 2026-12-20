#!/usr/bin/env python3
"""Backfill TV season and episode air dates/names from Kinopoisk.

For each selected show the script calls
``GET /api/v2.2/films/{kp_id}/seasons`` and upserts:

* ``seasons`` by the database's natural key ``(tmdb_id, season_number)``;
* ``episodes`` by ``(season_id, episode_number)``.

The writes are deliberately conservative:

* Kinopoisk ids >= 15_000_000 are skipped before any request (the API returns
  HTTP 400 for them);
* existing non-empty names/overviews are never replaced by empty values;
* Russian text must contain Cyrillic and English names must contain Latin;
* air dates are written only when Kinopoisk supplies a valid ISO date;
* ratings, runtimes and stills are not touched.

Each real request reserves one unit of the shared KP daily budget through
``provider_quota.reserve_kp`` (``KP_DAILY_LIMIT``, 10 000/day by default).
The default batch of 500 popular TV rows therefore costs 500 requests.  The
script also takes the shared ``kp-api`` advisory lock, so it cannot run next to
the KP audit/backfill workers.

Usage:

    python3 scripts/kp_seasons_sync.py
    python3 scripts/kp_seasons_sync.py --limit 200 --dry-run
    python3 scripts/kp_seasons_sync.py --ids 1399,1668 --rps 5
"""

from __future__ import annotations

import argparse
import asyncio
import html
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cache_invalidation import invalidate_title_caches  # noqa: E402
from imdb_dataset import next_run_at  # noqa: E402
from worker_runtime import env_limit  # noqa: E402
from provider_keys import kp_api_key  # noqa: E402
from provider_quota import (  # noqa: E402
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
    reserve_kp,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

KP_API_BASE = os.environ["KP_API_BASE"].rstrip("/")
KP_API_KEY = kp_api_key()
KP_AUDIT_RPS = max(0.5, float(os.environ["KP_AUDIT_RPS"]))
DEFAULT_LIMIT = env_limit("KP_SEASONS_LIMIT", 1500)
RECHECK_DAYS = max(1, int(os.environ["KP_SEASONS_RECHECK_DAYS"]))
RUN_AT = os.environ["KP_SEASONS_RUN_AT"]
TIMEZONE = os.environ["KP_SEASONS_TIMEZONE"]
KP_ID_15M = 15_000_000

CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
LATIN_RE = re.compile(r"[A-Za-z]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TAG_RE = re.compile(r"<[^>]+>")

# The seasons table is TV-only (CHECK media_type = 'tv') and pg_crawler creates
# UNIQUE(tmdb_id, season_number).  Episodes are unique by (season_id,
# episode_number).  Both conflict targets below match those constraints.
TARGETS_SQL = """
SELECT id, media_type, kp_id, title_ru, title_en, popularity
FROM titles
WHERE media_type = 'tv'
  AND tmdb_status IN ('done', 'ignored')
  AND kp_id IS NOT NULL
  AND kp_id > 0
  AND (
    kp_seasons_checked_at IS NULL
    OR kp_seasons_checked_at < NOW() - make_interval(days => $3::int)
  )
  AND (cardinality($1::bigint[]) = 0 OR id = ANY($1::bigint[]))
ORDER BY kp_seasons_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id
LIMIT $2
"""

SEASON_CARDS_SQL = """
SELECT tmdb_id, season_number, kp_id, kp_season_number
FROM kp_season_cards
WHERE media_type = 'tv'
  AND tmdb_id = ANY($1::bigint[])
ORDER BY tmdb_id, season_number
"""

SEASON_UPSERT_SQL = """
INSERT INTO seasons
  (tmdb_id, media_type, season_number, name_ru, name_en, overview_ru,
   episode_count, air_date)
VALUES ($1, 'tv', $2, $3, $4, $5, $6, $7)
ON CONFLICT (tmdb_id, season_number) DO UPDATE SET
  name_ru = CASE
    WHEN seasons.name_ru IS NULL OR btrim(seasons.name_ru) = ''
      THEN EXCLUDED.name_ru
    ELSE seasons.name_ru
  END,
  name_en = CASE
    WHEN seasons.name_en IS NULL OR btrim(seasons.name_en) = ''
      THEN EXCLUDED.name_en
    ELSE seasons.name_en
  END,
  overview_ru = CASE
    WHEN seasons.overview_ru IS NULL OR btrim(seasons.overview_ru) = ''
      THEN EXCLUDED.overview_ru
    ELSE seasons.overview_ru
  END,
  episode_count = CASE
    WHEN EXCLUDED.episode_count IS NOT NULL AND EXCLUDED.episode_count > 0
      THEN EXCLUDED.episode_count
    ELSE seasons.episode_count
  END,
  air_date = COALESCE(EXCLUDED.air_date, seasons.air_date)
RETURNING id
"""

MARK_CHECKED_SQL = """
UPDATE titles
SET kp_seasons_checked_at = NOW()
WHERE id = $1 AND media_type = $2
"""

EPISODE_UPSERT_SQL = """
INSERT INTO episodes
  (season_id, episode_number, name_ru, name_en, overview_ru, air_date)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (season_id, episode_number) DO UPDATE SET
  name_ru = CASE
    WHEN episodes.name_ru IS NULL OR btrim(episodes.name_ru) = ''
      THEN EXCLUDED.name_ru
    ELSE episodes.name_ru
  END,
  name_en = CASE
    WHEN episodes.name_en IS NULL OR btrim(episodes.name_en) = ''
      THEN EXCLUDED.name_en
    ELSE episodes.name_en
  END,
  overview_ru = CASE
    WHEN episodes.overview_ru IS NULL OR btrim(episodes.overview_ru) = ''
      THEN EXCLUDED.overview_ru
    ELSE episodes.overview_ru
  END,
  air_date = COALESCE(EXCLUDED.air_date, episodes.air_date)
WHERE (episodes.name_ru IS NULL OR btrim(episodes.name_ru) = '')
      AND NULLIF(btrim(EXCLUDED.name_ru), '') IS NOT NULL
   OR (episodes.name_en IS NULL OR btrim(episodes.name_en) = '')
      AND NULLIF(btrim(EXCLUDED.name_en), '') IS NOT NULL
   OR (episodes.overview_ru IS NULL OR btrim(episodes.overview_ru) = '')
      AND NULLIF(btrim(EXCLUDED.overview_ru), '') IS NOT NULL
   OR (EXCLUDED.air_date IS NOT NULL AND episodes.air_date IS DISTINCT FROM EXCLUDED.air_date)
"""


class RateLimiter:
    """Keep requests below ``rps`` with a simple monotonic schedule."""

    def __init__(self, rps: float) -> None:
        rps = max(0.1, float(rps))
        self.interval = 1.0 / rps
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay > 0:
            await asyncio.sleep(delay)


def clean_text(value: Any) -> Optional[str]:
    """Strip HTML/extra whitespace, returning None for empty values."""
    if not isinstance(value, str):
        return None
    text = value
    for _ in range(2):
        text = html.unescape(text)
    text = TAG_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def russian_text(value: Any) -> Optional[str]:
    text = clean_text(value)
    return text if text and CYRILLIC_RE.search(text) else None


def english_text(value: Any) -> Optional[str]:
    text = clean_text(value)
    if not text or not LATIN_RE.search(text) or CYRILLIC_RE.search(text):
        return None
    return text


def valid_date(value: Any) -> Optional[str]:
    """Return a valid ISO ``YYYY-MM-DD`` date or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not DATE_RE.match(text):
        return None
    try:
        date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def normalize_seasons(payload: Any) -> List[Dict[str, Any]]:
    """Turn a KP seasons response into deterministic season/episode dicts.

    Season numbers are sorted; episodes are unique by episode number so a
    duplicated entry cannot cause two writes.  All text fields go through the
    language guards, and all dates are validated.
    """
    if not isinstance(payload, dict):
        return []
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        return []

    grouped: Dict[int, Dict[str, Any]] = {}
    for raw_season in raw_items:
        if not isinstance(raw_season, dict):
            continue
        raw_episodes = raw_season.get("episodes")
        if not isinstance(raw_episodes, list):
            raw_episodes = []

        season_number = _as_int(raw_season.get("number"))
        if season_number is None:
            for raw_episode in raw_episodes:
                if not isinstance(raw_episode, dict):
                    continue
                season_number = _as_int(raw_episode.get("seasonNumber"))
                if season_number is not None:
                    break
        if season_number is None or season_number < 0:
            continue

        season = grouped.setdefault(
            season_number,
            {
                "season_number": season_number,
                "name_ru": None,
                "name_en": None,
                "overview_ru": None,
                "release_date": None,
                "episodes": {},
            },
        )
        season["name_ru"] = season["name_ru"] or russian_text(raw_season.get("nameRu"))
        season["name_en"] = season["name_en"] or english_text(raw_season.get("nameEn"))
        season["overview_ru"] = season["overview_ru"] or russian_text(
            raw_season.get("synopsis")
        )
        season["release_date"] = season["release_date"] or valid_date(
            raw_season.get("releaseDate")
        ) or valid_date(raw_season.get("airDate"))

        for raw_episode in raw_episodes:
            if not isinstance(raw_episode, dict):
                continue
            episode_number = _as_int(raw_episode.get("episodeNumber"))
            if episode_number is None or episode_number < 0:
                continue
            season["episodes"][episode_number] = {
                "episode_number": episode_number,
                "name_ru": russian_text(raw_episode.get("nameRu")),
                "name_en": english_text(raw_episode.get("nameEn")),
                "overview_ru": russian_text(raw_episode.get("synopsis")),
                "air_date": valid_date(raw_episode.get("releaseDate")),
            }

    normalized: List[Dict[str, Any]] = []
    for season_number in sorted(grouped):
        season = grouped[season_number]
        episodes = [
            season["episodes"][number] for number in sorted(season["episodes"])
        ]
        dates = [episode["air_date"] for episode in episodes if episode["air_date"]]
        # Prefer an explicit season date; otherwise use the earliest episode.
        air_date = season["release_date"] or (min(dates) if dates else None)
        normalized.append(
            {
                "season_number": season_number,
                "name_ru": season["name_ru"],
                "name_en": season["name_en"],
                "overview_ru": season["overview_ru"],
                "episode_count": len(episodes) or None,
                "air_date": air_date,
                "episodes": episodes,
            }
        )
    return normalized


def parse_ids(values: Optional[Any]) -> List[int]:
    """Parse ``--ids`` as comma/space separated TMDB ids."""
    if values is None:
        return []
    if isinstance(values, (list, tuple, set)):
        chunks: Iterable[Any] = values
    else:
        chunks = [values]
    ids = set()
    for chunk in chunks:
        for part in re.split(r"[,\s]+", str(chunk).strip()):
            if not part:
                continue
            try:
                number = int(part)
            except ValueError:
                raise ValueError(f"invalid TMDB id: {part!r}") from None
            if number <= 0:
                raise ValueError(f"invalid TMDB id: {part!r}")
            ids.add(number)
    return sorted(ids)


async def fetch_seasons(
    session: aiohttp.ClientSession,
    kp_id: int,
    key: str,
    base: str = KP_API_BASE,
) -> tuple[Optional[Dict[str, Any]], Optional[int]]:
    """Return (payload, HTTP status); payload is None for a non-200 answer."""
    url = f"{base}/api/v2.2/films/{kp_id}/seasons"
    headers = {"X-API-KEY": key, "Accept": "application/json"}
    async with session.get(
        url, headers=headers, timeout=aiohttp.ClientTimeout(total=25)
    ) as response:
        status = response.status
        if status != 200:
            return None, status
        data = await response.json(content_type=None)
        return (data if isinstance(data, dict) else None), 200


async def sync_normalized_seasons(
    pool: asyncpg.Pool,
    tmdb_id: int,
    seasons: Sequence[Dict[str, Any]],
    dry_run: bool = False,
) -> Dict[str, int]:
    """Upsert already normalized seasons/episodes."""
    planned_episodes = sum(len(season["episodes"]) for season in seasons)
    result = {
        "seasons": len(seasons),
        "episodes": planned_episodes,
        "empty": 1 if not seasons else 0,
    }
    if dry_run or not seasons:
        return result

    written_seasons = 0
    written_episodes = 0
    async with pool.acquire() as conn:
        for season in seasons:
            season_id = await conn.fetchval(
                SEASON_UPSERT_SQL,
                tmdb_id,
                season["season_number"],
                season["name_ru"],
                season["name_en"],
                season["overview_ru"],
                season["episode_count"],
                season["air_date"],
            )
            if season_id is None:
                continue
            written_seasons += 1
            for episode in season["episodes"]:
                await conn.execute(
                    EPISODE_UPSERT_SQL,
                    season_id,
                    episode["episode_number"],
                    episode["name_ru"],
                    episode["name_en"],
                    episode["overview_ru"],
                    episode["air_date"],
                )
                written_episodes += 1
    await invalidate_title_caches(pool, "tv", tmdb_id, tv=True)
    result["seasons"] = written_seasons
    result["episodes"] = written_episodes
    return result


async def sync_show(
    pool: asyncpg.Pool,
    tmdb_id: int,
    payload: Any,
    dry_run: bool = False,
    skip_seasons: Optional[set[int]] = None,
) -> Dict[str, int]:
    """Upsert one show's KP seasons/episodes.  Does no DB work in dry-run."""
    seasons = normalize_seasons(payload)
    if skip_seasons:
        seasons = [season for season in seasons if season["season_number"] not in skip_seasons]
    return await sync_normalized_seasons(pool, tmdb_id, seasons, dry_run=dry_run)


async def sync_season_card(
    pool: asyncpg.Pool,
    tmdb_id: int,
    target_season: int,
    payload: Any,
    kp_season_number: int = 1,
    dry_run: bool = False,
) -> Dict[str, int]:
    """Write one season from a separate Kinopoisk card.

    The card normally has season number 1; it is remapped to the TMDB season
    number from ``kp_season_cards``.
    """
    seasons = normalize_seasons(payload)
    source = next(
        (season for season in seasons if season["season_number"] == kp_season_number),
        seasons[0] if seasons else None,
    )
    if source is None:
        return {"seasons": 0, "episodes": 0, "empty": 1}
    remapped = {**source, "season_number": target_season}
    return await sync_normalized_seasons(pool, tmdb_id, [remapped], dry_run=dry_run)


async def load_season_cards(
    pool: asyncpg.Pool, tmdb_ids: Sequence[int]
) -> Dict[int, Dict[int, Dict[str, int]]]:
    """Return ``tmdb_id -> season_number -> {kp_id, kp_season_number}``."""
    if not tmdb_ids:
        return {}
    rows = await pool.fetch(SEASON_CARDS_SQL, list(tmdb_ids))
    cards: Dict[int, Dict[int, Dict[str, int]]] = {}
    for row in rows:
        cards.setdefault(int(row["tmdb_id"]), {})[int(row["season_number"])] = {
            "kp_id": int(row["kp_id"]),
            "kp_season_number": int(row["kp_season_number"]),
        }
    return cards


async def load_targets(
    pool: asyncpg.Pool, ids: Sequence[int], limit: int, recheck_days: int = RECHECK_DAYS
) -> List[Mapping[str, Any]]:
    rows = await pool.fetch(
        TARGETS_SQL, list(ids), max(1, int(limit)), max(1, int(recheck_days))
    )
    return [dict(row) for row in rows]


async def run(
    args: argparse.Namespace,
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    key: Optional[str] = None,
    limiter: Optional[RateLimiter] = None,
) -> Dict[str, int]:
    """Process the selected rows.  The caller owns ``pool`` and ``session``."""
    key = (key or KP_API_KEY).strip()
    if not key:
        raise RuntimeError("KP_API_KEY is required")

    rows = await load_targets(
        pool, getattr(args, "ids", []) or [], int(args.limit),
        getattr(args, "recheck_days", RECHECK_DAYS),
    )
    limiter = limiter or RateLimiter(float(getattr(args, "rps", KP_AUDIT_RPS)))
    dry_run = bool(getattr(args, "dry_run", False))

    stats = {
        "rows": len(rows),
        "seasons": 0,
        "episodes": 0,
        "mapped_seasons": 0,
        "mapped_requests": 0,
        "skipped_15m": 0,
        "http_400": 0,
        "http_404": 0,
        "http_429": 0,
        "empty": 0,
        "errors": 0,
        "key_rejected": 0,
        "budget_exhausted": 0,
    }
    cards = await load_season_cards(pool, [int(row["id"]) for row in rows])
    print(f"rows: {len(rows)} (limit={args.limit}, dry_run={dry_run})", flush=True)

    async def request_card(kp_id: int) -> tuple[Optional[Dict[str, Any]], bool]:
        """Fetch one card; return (payload, stop_all)."""
        if kp_id >= KP_ID_15M:
            stats["skipped_15m"] += 1
            return None, False
        try:
            await reserve_kp(pool)
        except KpBudgetExhausted as error:
            stats["budget_exhausted"] = 1
            print(f"KP budget exhausted: {error}", flush=True)
            return None, True
        await limiter.wait()
        try:
            payload, status = await fetch_seasons(session, kp_id, key)
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:
            stats["errors"] += 1
            print(f"kp={kp_id}: request failed: {error!r}", flush=True)
            return None, False
        if status in (401, 403):
            stats["key_rejected"] = 1
            print(f"KP key rejected (HTTP {status}); stopping", flush=True)
            return None, True
        if status == 400:
            stats["http_400"] += 1
            return None, False
        if status == 404:
            stats["http_404"] += 1
            return None, False
        if status == 429:
            stats["http_429"] += 1
            await asyncio.sleep(1.0)
            return None, False
        if status != 200 or payload is None:
            stats["errors"] += 1
            print(f"kp={kp_id} HTTP {status}", flush=True)
            return None, False
        return payload, False

    for position, row in enumerate(rows, 1):
        tmdb_id = int(row["id"])
        kp_id = _as_int(row.get("kp_id"))
        mapped = {
            season: card
            for season, card in cards.get(tmdb_id, {}).items()
            if not (
                kp_id is not None
                and card["kp_id"] == kp_id
                and card["kp_season_number"] == season
            )
        }
        if (kp_id is None or kp_id <= 0) and not mapped:
            stats["errors"] += 1
            continue

        stop = False
        touched = kp_id is not None and 0 < kp_id < KP_ID_15M
        if kp_id is not None and kp_id > 0:
            payload, stop = await request_card(kp_id)
            if payload is not None:
                counts = await sync_show(
                    pool, tmdb_id, payload, dry_run=dry_run,
                    skip_seasons=set(mapped),
                )
                stats["seasons"] += counts["seasons"]
                stats["episodes"] += counts["episodes"]
                stats["empty"] += counts["empty"]
        if stop:
            break

        for season_number, card in sorted(mapped.items()):
            if card["kp_id"] < KP_ID_15M:
                touched = True
            payload, stop = await request_card(card["kp_id"])
            if payload is not None:
                stats["mapped_requests"] += 1
                counts = await sync_season_card(
                    pool, tmdb_id, season_number, payload,
                    kp_season_number=card["kp_season_number"],
                    dry_run=dry_run,
                )
                stats["seasons"] += counts["seasons"]
                stats["episodes"] += counts["episodes"]
                stats["mapped_seasons"] += counts["seasons"]
                stats["empty"] += counts["empty"]
            if stop:
                break
        if stop:
            break
        if touched and not dry_run:
            await pool.execute(MARK_CHECKED_SQL, tmdb_id, row["media_type"])

        if position % 100 == 0:
            print(
                f"progress: {position}/{len(rows)} seasons={stats['seasons']} "
                f"episodes={stats['episodes']} mapped={stats['mapped_seasons']}",
                flush=True,
            )

    print(
        "result: "
        f"rows={stats['rows']} seasons={stats['seasons']} "
        f"episodes={stats['episodes']} mapped_seasons={stats['mapped_seasons']} "
        f"mapped_requests={stats['mapped_requests']} "
        f"skipped_15m={stats['skipped_15m']} "
        f"http_400={stats['http_400']} empty={stats['empty']} "
        f"http_404={stats['http_404']} http_429={stats['http_429']} "
        f"errors={stats['errors']}",
        flush=True,
    )
    return stats


async def main_async(args: argparse.Namespace) -> int:
    if not KP_API_KEY:
        print("KP_API_KEY is not configured", file=sys.stderr, flush=True)
        return 1

    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=3,
        server_settings={"application_name": "kp-seasons-sync"},
    )
    lock_connection = None
    try:
        lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
        if lock_connection is None:
            print("another KP job is running; skipping seasons sync", flush=True)
            return 0
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            stats = await run(args, pool, session)
        return 1 if stats.get("key_rejected") else 0
    finally:
        if lock_connection is not None:
            await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next KP seasons sync: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await main_async(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"KP seasons sync failed: {error!r}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync Kinopoisk seasons/episode air dates into Postgres"
    )
    parser.add_argument(
        "--ids",
        default="",
        help="Comma/space separated TMDB ids (default: popular TV rows)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help=f"Maximum rows to process (default: {DEFAULT_LIMIT}, or all --ids)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report without writing")
    parser.add_argument(
        "--rps",
        type=float,
        default=KP_AUDIT_RPS,
        help=f"Kinopoisk requests per second (default: {KP_AUDIT_RPS:g})",
    )
    parser.add_argument(
        "--recheck-days", type=int, default=RECHECK_DAYS,
        help=f"Recheck a show after this many days (default: {RECHECK_DAYS})",
    )
    parser.add_argument("--daemon", action="store_true", help="Run daily at KP_SEASONS_RUN_AT")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.ids = parse_ids(args.ids)
    except ValueError as error:
        parser.error(str(error))
    if args.limit is None or args.limit <= 0:
        args.limit = len(args.ids) or DEFAULT_LIMIT
    args.rps = max(0.1, float(args.rps))
    try:
        if args.daemon:
            return asyncio.run(daemon(args))
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
