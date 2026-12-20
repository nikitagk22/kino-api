#!/usr/bin/env python3
"""Validate IMDb ids for Kinopoisk cards that are not in titles.

Collections contain Kinopoisk cards we have not imported yet. Kinopoisk's
imdbId is sometimes a short or another edition, so the API must not expose it
blindly. This worker reads those collection-only KP ids, checks the Kinopoisk
card, verifies the IMDb id through IMDb's internal GraphQL endpoint, and
stores the result in kp_external_ids.

The API only exposes an external IMDb id when status='verified'; otherwise it
serves null. This keeps collections correct even before a card is imported.

Usage:
    python3 scripts/kp_collection_ids_audit.py --limit 200
    python3 scripts/kp_collection_ids_audit.py --ids 725190,394
    python3 scripts/kp_collection_ids_audit.py --daemon
"""

from __future__ import annotations

import argparse
import asyncio
import traceback
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp
import asyncpg

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for entry in (ROOT, SCRIPTS):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from imdb_dataset import next_run_at  # noqa: E402
from worker_runtime import env_limit  # noqa: E402
from imdb_graphql_audit import GraphqlClient, _decision, _imdb, _runtime_minutes, _search_match, _search_terms  # noqa: E402
from provider_keys import kp_api_key  # noqa: E402
from provider_quota import (  # noqa: E402
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
    reserve_request,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

KP_API_BASE = os.environ["KP_API_BASE"].rstrip("/")
KP_API_KEY = kp_api_key()
KP_RPS = max(0.5, float(os.environ["KP_COLLECTION_IDS_RPS"]))
KP_DAILY_LIMIT = max(1, int(os.environ["KP_COLLECTION_IDS_DAILY_LIMIT"]))
RUN_AT = os.environ["KP_COLLECTION_IDS_RUN_AT"]
TIMEZONE = os.environ["KP_COLLECTION_IDS_TIMEZONE"]
LIMIT = env_limit("KP_COLLECTION_IDS_LIMIT", 200)
RECHECK_DAYS = max(1, int(os.environ["KP_COLLECTION_IDS_RECHECK_DAYS"]))
IMDB_ID_RE = re.compile(r"^tt\d{5,12}$")

TARGETS_SQL = f"""
WITH collection_items AS (
  SELECT DISTINCT
    (item->'id'->>'kinopoisk')::bigint AS kp_id,
    item->>'type' AS media_type,
    item->'title'->>'ru' AS title_ru,
    item->'title'->>'en' AS title_en,
    item->'title'->>'original' AS original_title,
    (item->>'year')::int AS year
  FROM kp_collections c, jsonb_array_elements(c.payload->'data') item
  WHERE item->'id'->>'kinopoisk' ~ '^[0-9]+$'
)
SELECT ci.*
FROM collection_items ci
LEFT JOIN titles i ON i.kp_id=ci.kp_id AND i.id > 0
LEFT JOIN kp_external_ids e ON e.kp_id=ci.kp_id
WHERE (i.kp_id IS NULL OR NULLIF(i.imdb_id, '') IS NULL)
  AND (e.kp_id IS NULL OR e.checked_at IS NULL OR e.checked_at < NOW() - INTERVAL '{RECHECK_DAYS} days')
ORDER BY ci.year DESC NULLS LAST, ci.kp_id
LIMIT $1
"""

UPSERT_SQL = """
INSERT INTO kp_external_ids (kp_id, imdb_id, tmdb_id, status, source, note, checked_at, updated_at)
VALUES ($1, $2, $3, $4, 'imdb_graphql', $5,
        CASE WHEN $4 = 'pending' THEN NULL ELSE NOW() END, NOW())
ON CONFLICT (kp_id) DO UPDATE SET
  imdb_id=EXCLUDED.imdb_id,
  tmdb_id=EXCLUDED.tmdb_id,
  status=EXCLUDED.status,
  source=EXCLUDED.source,
  note=EXCLUDED.note,
  checked_at=CASE WHEN EXCLUDED.status = 'pending' THEN NULL ELSE NOW() END,
  updated_at=NOW();
"""


def kp_media_type(value: Any, fallback: Any) -> str:
    if value in ("TV_SERIES", "TV_SHOW", "MINI_SERIES"):
        return "tv"
    if value in ("FILM", "VIDEO"):
        return "movie"
    return "tv" if fallback == "tv" else "movie"


def details_row(item: Dict[str, Any], details: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "media_type": kp_media_type(details.get("type"), item.get("media_type")),
        "title_ru": str(details.get("nameRu") or item.get("title_ru") or "").strip() or None,
        "title_en": str(details.get("nameEn") or item.get("title_en") or "").strip() or None,
        "original_title": str(details.get("nameOriginal") or item.get("original_title") or "").strip() or None,
        "year": details.get("year") if isinstance(details.get("year"), int) else item.get("year"),
        "runtime": _row_runtime_minutes(details.get("filmLength")),
        "imdb_id": _imdb(details.get("imdbId")),
    }


async def reserve_collection_budget(pool: asyncpg.Pool) -> None:
    status = await reserve_request(
        pool, "kp_collection_ids", True, KP_DAILY_LIMIT, KP_DAILY_LIMIT
    )
    if status != "ok":
        raise KpBudgetExhausted(f"kp_collection_ids: {status} ({KP_DAILY_LIMIT}/day)")


async def fetch_kp(session: aiohttp.ClientSession, pool: asyncpg.Pool, kp_id: int) -> Optional[Dict[str, Any]]:
    for attempt in range(3):
        await reserve_collection_budget(pool)
        await asyncio.sleep(1.0 / KP_RPS)
        try:
            async with session.get(
                f"{KP_API_BASE}/api/v2.2/films/{kp_id}",
                headers={"X-API-KEY": KP_API_KEY, "Accept": "application/json"},
                timeout=20,
            ) as response:
                if response.status == 200:
                    data = await response.json(content_type=None)
                    return data if isinstance(data, dict) else None
                if response.status == 404:
                    return {"_404": True}
                if response.status == 400:
                    return {"_400": True}
                if response.status in (401, 402, 403, 429):
                    await asyncio.sleep(2.0 * (attempt + 1))
                    continue
                await asyncio.sleep(1.0 * (attempt + 1))
        except (asyncio.TimeoutError, aiohttp.ClientError):
            await asyncio.sleep(1.0 * (attempt + 1))
    return None


def _row_runtime_minutes(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 1000 else None


def imdb_is_match(row: Dict[str, Any], data: Dict[str, Any]) -> bool:
    """Stricter than the general audit: runtime must agree when both sides have it."""
    valid, _similarity, _year_diff, _type_ok, _title_type = _decision(row, data)
    if not valid:
        return False
    row_runtime = _row_runtime_minutes(row.get("runtime"))
    imdb_runtime = _runtime_minutes(data)
    if row_runtime is not None and imdb_runtime is not None:
        return abs(row_runtime - imdb_runtime) <= 15
    return True


async def verify_imdb(client: GraphqlClient, row: Dict[str, Any]) -> tuple[Optional[str], str]:
    kp_imdb = _imdb(row.get("imdb_id"))
    if kp_imdb:
        data = await client.title(kp_imdb)
        if data and _imdb(data.get("id")) == kp_imdb and imdb_is_match(row, data):
            return kp_imdb, "kp_imdb_valid"
    candidates = []
    for term in _search_terms(row):
        candidates.extend(await client.search(term))
    match = _search_match(row, candidates)
    if match.get("action") == "match":
        candidate = _imdb((match.get("closest") or {}).get("imdb_id"))
        if candidate:
            data = await client.title(candidate)
            if data and imdb_is_match(row, data):
                return candidate, "imdb_search"
    if kp_imdb:
        return None, "kp_imdb_rejected"
    return None, "no_imdb_match"


async def audit_one(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    client: GraphqlClient,
    item: Dict[str, Any],
    dry_run: bool,
) -> str:
    kp_id = int(item["kp_id"])
    details = await fetch_kp(session, pool, kp_id)
    if details is None:
        if not dry_run:
            await pool.execute(UPSERT_SQL, kp_id, None, None, "pending", "kp_request_failed")
        return "pending"
    if details.get("_404"):
        if not dry_run:
            await pool.execute(UPSERT_SQL, kp_id, None, None, "not_found", "kp_404")
        return "not_found"
    if details.get("_400"):
        # The unofficial provider hard-rejects Kinopoisk ids >= 15M.
        if not dry_run:
            await pool.execute(UPSERT_SQL, kp_id, None, None, "not_found", "kp_400")
        return "not_found"

    row = details_row(item, details)
    imdb_id, reason = await verify_imdb(client, row)
    status = "verified" if imdb_id else "invalid"
    if not dry_run:
        await pool.execute(UPSERT_SQL, kp_id, imdb_id, None, status, reason)
    return status


async def run(args: argparse.Namespace) -> int:
    if not KP_API_KEY:
        print("KP_API_KEY is required", file=sys.stderr, flush=True)
        return 1
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "kp-collection-ids"},
    )
    lock = await acquire_provider_lock(pool, KP_LOCK_NAME)
    if lock is None:
        print("another KP job is running; skipping collection id audit", flush=True)
        await pool.close()
        return 0
    counts = {"checked": 0, "verified": 0, "invalid": 0, "not_found": 0, "pending": 0, "errors": 0}
    try:
        ids = args.ids or None
        if ids:
            targets = [{"kp_id": value} for value in ids]
        else:
            targets = [dict(row) for row in await pool.fetch(TARGETS_SQL, args.limit)]
        print(f"collection id targets: {len(targets)}", flush=True)
        async with GraphqlClient() as client:
            async with aiohttp.ClientSession() as session:
                for item in targets:
                    counts["checked"] += 1
                    try:
                        status = await audit_one(pool, session, client, item, args.dry_run)
                        counts[status] = counts.get(status, 0) + 1
                        if counts["checked"] % 25 == 0:
                            print(f"checked {counts['checked']}/{len(targets)}", flush=True)
                    except KpBudgetExhausted as error:
                        print(f"KP budget exhausted: {error}", flush=True)
                        break
                    except Exception as error:  # noqa: BLE001
                        counts["errors"] += 1
                        print(f"{item.get('kp_id')}: {error!r}", flush=True)
                        traceback.print_exc()
        print("result: " + " ".join(f"{key}={value}" for key, value in counts.items()), flush=True)
        return 0 if counts["errors"] == 0 else 1
    finally:
        await release_provider_lock(pool, lock, KP_LOCK_NAME)
        await pool.close()


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next collection id audit: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"collection id audit failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate IMDb ids for collection-only KP cards")
    parser.add_argument("--limit", type=int, default=LIMIT)
    parser.add_argument("--ids", default="", help="comma-separated Kinopoisk ids")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    args.ids = [int(value) for value in args.ids.split(",") if value.strip().isdigit()]
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
