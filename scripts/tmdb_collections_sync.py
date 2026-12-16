#!/usr/bin/env python3
"""Keep TMDB movie franchise collections in durable ``kp_collections`` pages.

TMDB exposes movie franchises through ``belongs_to_collection`` on movie
details and ``/collection/{id}`` for the ordered list of parts.  The metadata
worker saves the compact collection reference on ``titles.tmdb_collection``;
this worker fetches the collection details and stores a normal API collection
payload under ``kp_collections.collection = 'tmdb-collection-<id>'``.  Reusing
the existing synced collection table keeps older catalog-sync targets working
without a new synced table or migration in the manifest.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import aiohttp
import asyncpg

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from imdb_dataset import next_run_at  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

TMDB_API_BASE = os.environ["TMDB_API_BASE"].rstrip("/")
TMDB_API_KEY = os.environ["TMDB_API_KEY"].strip()
TMDB_PROXY = os.environ.get("TMDB_PROXY", "").strip() or None
TMDB_IMAGE_BASE = os.environ.get("TMDB_IMAGE_BASE", "https://image.tmdb.org/t/p/original").rstrip("/")

LIMIT = max(1, int(os.environ.get("TMDB_COLLECTIONS_LIMIT", "5000")))
RPS = max(0.1, float(os.environ.get("TMDB_COLLECTIONS_RPS", "10")))
RECHECK_DAYS = max(1, int(os.environ.get("TMDB_COLLECTIONS_RECHECK_DAYS", "30")))
RUN_AT = os.environ.get("TMDB_COLLECTIONS_RUN_AT", "12:30")
TIMEZONE = os.environ.get("TMDB_COLLECTIONS_TIMEZONE", "Europe/Minsk")

COLLECTION_PREFIX = "tmdb-collection-"
CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

TARGETS_SQL = """
WITH refs AS (
  SELECT (tmdb_collection->>'id')::bigint AS collection_id,
         count(*) AS refs,
         max(COALESCE(popularity, 0)) AS popularity
  FROM titles
  WHERE tmdb_collection IS NOT NULL
    AND tmdb_collection ? 'id'
    AND tmdb_collection->>'id' ~ '^[0-9]+$'
  GROUP BY 1
)
SELECT r.collection_id, r.refs, r.popularity
FROM refs r
LEFT JOIN kp_collections c
  ON c.collection = $3 || r.collection_id::text
 AND c.page = 1
WHERE c.fetched_at IS NULL
   OR c.fetched_at < NOW() - ($2::int * INTERVAL '1 day')
ORDER BY (c.fetched_at IS NOT NULL),
         r.popularity DESC NULLS LAST,
         r.refs DESC,
         r.collection_id
LIMIT $1
"""

SAVE_SQL = """
INSERT INTO kp_collections
  (collection, page, payload, item_count, fetched_at, last_error_at, last_error)
VALUES ($1, 1, $2::jsonb, $3, NOW(), NULL, NULL)
ON CONFLICT (collection, page) DO UPDATE SET
  payload = EXCLUDED.payload,
  item_count = EXCLUDED.item_count,
  fetched_at = NOW(),
  last_error_at = NULL,
  last_error = NULL
"""

SAVE_ERROR_SQL = """
INSERT INTO kp_collections
  (collection, page, payload, item_count, fetched_at, last_error_at, last_error)
VALUES ($1, 1, $2::jsonb, 0, NOW(), NOW(), $3)
ON CONFLICT (collection, page) DO UPDATE SET
  last_error_at = NOW(),
  last_error = EXCLUDED.last_error
"""


def text(value: Any) -> Optional[str]:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def positive_int(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def positive_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def valid_date(value: Any) -> Optional[str]:
    result = text(value)
    if not result or not DATE_RE.match(result[:10]):
        return None
    try:
        datetime.strptime(result[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return result[:10]


def image_url(value: Any, image_base: str = TMDB_IMAGE_BASE) -> Optional[str]:
    path = text(value)
    if not path:
        return None
    if path.startswith(("http://", "https://")):
        return path
    if not path.startswith("/"):
        return None
    return f"{image_base.rstrip('/')}{path}"


def collection_alias(collection_id: int) -> str:
    return f"{COLLECTION_PREFIX}{int(collection_id)}"


def parse_collection_id(alias: str) -> Optional[int]:
    value = str(alias or "").strip()
    if not value.startswith(COLLECTION_PREFIX):
        return None
    suffix = value[len(COLLECTION_PREFIX):]
    if not suffix.isdigit():
        return None
    number = int(suffix)
    return number if number > 0 else None


def title_fields(title: Optional[str], original: Optional[str]) -> Dict[str, Optional[str]]:
    result: Dict[str, Optional[str]] = {}
    if title:
        if CYRILLIC_RE.search(title):
            result["ru"] = title
        else:
            result["en"] = title
    original_value = original or title
    if original_value:
        result["original"] = original_value
    return result


def card_from_part(part: Mapping[str, Any], image_base: str = TMDB_IMAGE_BASE) -> Optional[Dict[str, Any]]:
    if not isinstance(part, Mapping):
        return None
    tmdb_id = positive_int(part.get("id"))
    if not tmdb_id:
        return None
    title = text(part.get("title")) or text(part.get("original_title")) or text(part.get("name"))
    original = text(part.get("original_title")) or title
    release_date = valid_date(part.get("release_date"))
    year = int(release_date[:4]) if release_date else None
    rating = positive_float(part.get("vote_average"))
    card: Dict[str, Any] = {
        "id": {"tmdb": tmdb_id, "imdb": None, "kinopoisk": None},
        "type": "movie",
        "title": title_fields(title, original),
        "year": year,
        "releaseDate": release_date,
        "ratings": {"tmdb": rating, "imdb": None, "kinopoisk": None},
        "poster": image_url(part.get("poster_path"), image_base),
        "description": text(part.get("overview")),
    }
    backdrop = image_url(part.get("backdrop_path"), image_base)
    if backdrop:
        card["backdrop"] = backdrop
    return card


def build_collection_payload(
    payload: Mapping[str, Any],
    image_base: str = TMDB_IMAGE_BASE,
) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return None
    collection_id = positive_int(payload.get("id"))
    if not collection_id:
        return None
    parts = payload.get("parts")
    raw_parts = parts if isinstance(parts, list) else []
    cards: List[Dict[str, Any]] = []
    seen: set[int] = set()
    for part in raw_parts:
        card = card_from_part(part, image_base)
        if not card:
            continue
        tmdb_id = card["id"]["tmdb"]
        if tmdb_id in seen:
            continue
        seen.add(tmdb_id)
        cards.append(card)
    name = text(payload.get("name")) or f"Collection {collection_id}"
    meta: Dict[str, Any] = {
        "collection": collection_alias(collection_id),
        "collectionId": collection_id,
        "source": "tmdb",
        "name": name,
        "page": 1,
        "count": len(cards),
        "total": len(cards),
        "totalPages": 1,
    }
    overview = text(payload.get("overview"))
    if overview:
        meta["overview"] = overview
    poster = image_url(payload.get("poster_path"), image_base)
    if poster:
        meta["poster"] = poster
    backdrop = image_url(payload.get("backdrop_path"), image_base)
    if backdrop:
        meta["backdrop"] = backdrop
    return {"data": cards, "meta": meta}


async def fetch_collection(
    session: aiohttp.ClientSession,
    collection_id: int,
    api_key: str,
) -> Tuple[Optional[int], Optional[Mapping[str, Any]], Optional[str]]:
    if not api_key:
        return 0, None, "TMDB_API_KEY is empty"
    url = f"{TMDB_API_BASE}/collection/{collection_id}"
    params = {"api_key": api_key, "language": "ru-RU"}
    try:
        async with session.get(
            url,
            params=params,
            proxy=TMDB_PROXY,
            timeout=aiohttp.ClientTimeout(total=25),
        ) as response:
            if response.status == 404:
                return 404, None, None
            if response.status != 200:
                return response.status, None, f"HTTP {response.status}"
            payload = await response.json(content_type=None)
            if not isinstance(payload, Mapping):
                return 200, None, "invalid payload"
            return 200, payload, None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
        return 0, None, repr(error)


async def run_once(args: argparse.Namespace) -> int:
    api_key = (args.api_key or TMDB_API_KEY).strip()
    if not api_key:
        print("TMDB collections sync: TMDB_API_KEY is empty", file=sys.stderr, flush=True)
        return 1
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=2,
        server_settings={"application_name": "tmdb-collections-sync"},
    )
    stats = {"targets": 0, "updated": 0, "not_found": 0, "errors": 0, "parts": 0}
    try:
        rows = await pool.fetch(TARGETS_SQL, args.limit, args.recheck_days, COLLECTION_PREFIX)
        stats["targets"] = len(rows)
        print(f"targets={len(rows)} limit={args.limit} rps={args.rps}", flush=True)
        if args.dry_run:
            for row in rows[:10]:
                print(f"collection={row['collection_id']} refs={row['refs']}", flush=True)
            return 0
        timeout = aiohttp.ClientTimeout(total=30)
        interval = 1.0 / max(0.1, args.rps)
        last_request = 0.0
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for row in rows:
                collection_id = int(row["collection_id"])
                elapsed = time.monotonic() - last_request
                if elapsed < interval:
                    await asyncio.sleep(interval - elapsed)
                last_request = time.monotonic()
                status, payload, error = await fetch_collection(session, collection_id, api_key)
                alias = collection_alias(collection_id)
                if status == 404:
                    stats["not_found"] += 1
                    empty = {
                        "data": [],
                        "meta": {
                            "collection": alias,
                            "collectionId": collection_id,
                            "source": "tmdb",
                            "name": "",
                            "page": 1,
                            "count": 0,
                            "total": 0,
                            "totalPages": 1,
                        },
                    }
                    await pool.execute(
                        SAVE_ERROR_SQL, alias, json.dumps(empty, ensure_ascii=False), "not_found",
                    )
                    continue
                if payload is None:
                    stats["errors"] += 1
                    print(f"collection={collection_id} error={error}", flush=True)
                    continue
                built = build_collection_payload(payload)
                if not built:
                    stats["errors"] += 1
                    print(f"collection={collection_id} error=invalid payload", flush=True)
                    continue
                await pool.execute(
                    SAVE_SQL,
                    alias,
                    json.dumps(built, ensure_ascii=False),
                    len(built["data"]),
                )
                stats["updated"] += 1
                stats["parts"] += len(built["data"])
        print(
            "result: "
            + " ".join(f"{key}={value}" for key, value in stats.items()),
            flush=True,
        )
        return 1 if stats["errors"] else 0
    finally:
        await pool.close()


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), args.run_at, args.timezone)
        print(
            f"next TMDB collections sync: {next_at.isoformat()} "
            f"({args.run_at} {args.timezone})",
            flush=True,
        )
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run_once(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"TMDB collections sync failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync TMDB movie collections to kp_collections")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one batch and exit (default)")
    mode.add_argument("--daemon", action="store_true", help="Run daily at --run-at")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=LIMIT)
    parser.add_argument("--rps", type=float, default=RPS)
    parser.add_argument("--recheck-days", type=int, default=RECHECK_DAYS)
    parser.add_argument("--run-at", default=RUN_AT)
    parser.add_argument("--timezone", default=TIMEZONE)
    parser.add_argument("--api-key", default="")
    args = parser.parse_args()
    if not args.once and not args.daemon:
        args.once = True
    try:
        sys.exit(asyncio.run(daemon(args) if args.daemon else run_once(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
