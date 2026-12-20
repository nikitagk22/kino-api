#!/usr/bin/env python3
"""Audit Kinopoisk mappings and refresh ratings, votes and premiere metadata.

The worker is deliberately conservative:

* exact IMDb ids are trusted, even when Kinopoisk uses a different premiere year;
* a conflicting IMDb id always rejects the mapping;
* suspicious mappings (low rating/low votes on popular titles) are re-searched
  and the best candidate is chosen by ``score_kp_details``;
* invalid mappings are cleared and, when possible, replaced in the same run;
* ratings/votes/year/date and a missing IMDb id are copied from Kinopoisk.

Default budget is 10 000 cards per day.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import aiohttp
import asyncpg

from cache_invalidation import invalidate_title_caches
from image_validation import clean_image_map, valid_image_url
from imdb_dataset import next_run_at
from mapping_validation import kp_type_matches, score_kp_details, titles_match, validate_kp_details
from text_validation import russian_text
from worker_runtime import (
    await_with_stop,
    catch_up_due,
    fetch_last_successful_run_at,
    install_stop_handlers,
    local_run_date,
    mark_stale_running_failed,
    parse_run_times,
    sleep_or_stop,
)
from provider_keys import kp_api_key
from provider_quota import (
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
    reserve_kp,
)

logger = logging.getLogger("kp_audit_worker")

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

KP_API_BASE = os.environ["KP_API_BASE"].rstrip("/")
KP_API_KEY = kp_api_key()
KP_RPS = max(1.0, float(os.environ["KP_AUDIT_RPS"]))
KP_LIMIT = max(1, int(os.environ["KP_AUDIT_LIMIT"]))
RUN_AT = os.environ["KP_AUDIT_RUN_AT"]
TIMEZONE = os.environ["KP_AUDIT_TIMEZONE"]
JOB_NAME = "kp-data-audit"

IMDB_RE = re.compile(r"^tt\d{5,12}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

QUEUE_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year, runtime, imdb_id,
       kp_id, kp_status, mapping_status, rating_kp, votes_kp, popularity,
       kp_release_date, kp_rating_checked_at
FROM titles
WHERE tmdb_status IN ('done', 'ignored')
  AND kp_id IS NOT NULL
  AND kp_status IN ('done', 'pending')
  AND (
    kp_rating_checked_at IS NULL
    OR (kp_status = 'done' AND kp_rating_checked_at < NOW() - INTERVAL '30 days')
    OR (kp_status = 'pending' AND kp_rating_checked_at < NOW() - INTERVAL '7 days')
    OR (
      kp_status = 'done'
      AND COALESCE(votes_kp, 0) = 0
      AND kp_rating_checked_at < NOW() - INTERVAL '7 days'
    )
    OR (
      kp_status = 'done'
      AND popularity >= 5
      AND (rating_kp < 6 OR COALESCE(votes_kp, 0) < 1000)
      AND kp_rating_checked_at < NOW() - INTERVAL '7 days'
    )
  )
ORDER BY
  (kp_rating_checked_at IS NULL) DESC,
  (COALESCE(votes_kp, 0) = 0) DESC,
  (popularity >= 5 AND (rating_kp < 6 OR COALESCE(votes_kp, 0) < 1000)) DESC,
  kp_rating_checked_at ASC NULLS FIRST,
  popularity DESC NULLS LAST,
  id
LIMIT $1
"""

APPLY_SQL = """
UPDATE titles SET
  kp_id = $1,
  kp_status = 'done',
  mapping_status = 'verified',
  mapping_conflict = NULL,
  mapping_checked_at = NOW(),
  rating_kp = COALESCE($2::real, rating_kp),
  votes_kp = COALESCE($3::int, votes_kp),
  imdb_id = COALESCE(NULLIF(imdb_id, ''), $4::text),
  rating_imdb = CASE
    WHEN COALESCE(NULLIF(imdb_id, ''), $4::text) IS NULL THEN NULL
    WHEN kp_id IS DISTINCT FROM $1 AND $9::real IS NOT NULL THEN $9::real
    ELSE COALESCE($9::real, rating_imdb)
  END,
  votes_imdb = CASE
    WHEN COALESCE(NULLIF(imdb_id, ''), $4::text) IS NULL THEN NULL
    WHEN kp_id IS DISTINCT FROM $1 AND $10::int IS NOT NULL THEN $10::int
    ELSE COALESCE($10::int, votes_imdb)
  END,
  omdb_ratings = CASE WHEN kp_id IS DISTINCT FROM $1 THEN NULL ELSE omdb_ratings END,
  rating_critics = CASE WHEN kp_id IS DISTINCT FROM $1 THEN NULL ELSE rating_critics END,
  votes_critics = CASE WHEN kp_id IS DISTINCT FROM $1 THEN NULL ELSE votes_critics END,
  kp_year = CASE
    WHEN kp_id IS DISTINCT FROM $1 THEN $5::smallint
    ELSE COALESCE($5::smallint, kp_year)
  END,
  kp_release_date = CASE
    WHEN kp_id IS DISTINCT FROM $1 THEN $6::date
    ELSE COALESCE($6::date, kp_release_date)
  END,
  kp_rating_checked_at = NOW(),
  updated_at = CASE
    WHEN kp_id IS DISTINCT FROM $1
      OR rating_kp IS DISTINCT FROM COALESCE($2::real, rating_kp)
      OR votes_kp IS DISTINCT FROM COALESCE($3::int, votes_kp)
      OR (COALESCE(NULLIF(imdb_id, ''), '') = '' AND $4::text IS NOT NULL)
      OR kp_year IS DISTINCT FROM COALESCE($5::smallint, kp_year)
      OR kp_release_date IS DISTINCT FROM COALESCE($6::date, kp_release_date)
      OR (COALESCE(NULLIF(imdb_id, ''), $4::text) IS NOT NULL AND $9::real IS NOT NULL AND rating_imdb IS DISTINCT FROM $9::real)
      OR (COALESCE(NULLIF(imdb_id, ''), $4::text) IS NOT NULL AND $10::int IS NOT NULL AND votes_imdb IS DISTINCT FROM $10::int)
    THEN NOW() ELSE updated_at
  END
WHERE id = $7 AND media_type = $8
  AND kp_id IS NOT DISTINCT FROM $11
"""

CLEAR_SQL = """
UPDATE titles SET
  kp_id = NULL,
  kp_status = 'pending',
  mapping_status = 'conflict',
  mapping_conflict = $1,
  rating_kp = NULL,
  votes_kp = NULL,
  rating_imdb = NULL,
  votes_imdb = NULL,
  omdb_ratings = NULL,
  rating_critics = NULL,
  votes_critics = NULL,
  cover_url = NULL,
  logo_url = NULL,
  kp_images = '{}'::jsonb,
  short_description_ru = NULL,
  kp_year = NULL,
  kp_release_date = NULL,
  kp_rating_checked_at = NOW(),
  mapping_checked_at = NOW(),
  updated_at = NOW()
WHERE id = $2 AND media_type = $3
  AND kp_id IS NOT DISTINCT FROM $4
"""

CHECKED_SQL = """
UPDATE titles SET
  kp_rating_checked_at = NOW(),
  mapping_conflict = COALESCE(mapping_conflict, $1)
WHERE id = $2 AND media_type = $3
  AND kp_id IS NOT DISTINCT FROM $4
"""


class KpUnavailable(RuntimeError):
    pass


def _int(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number


def _rating(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= 10 else None


def _votes(value: Any) -> Optional[int]:
    number = _int(value)
    return number if number is not None and number >= 0 else None


def _imdb(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if IMDB_RE.match(text) else None


def _russian_text(value: Any) -> Optional[str]:
    return russian_text(value)


def _kp_images_payload(details: Dict[str, Any]) -> str:
    images = clean_image_map({
        "poster": details.get("posterUrl"),
        "poster_preview": details.get("posterUrlPreview"),
        "cover": details.get("coverUrl"),
        "logo": details.get("logoUrl"),
    })
    return json.dumps(images, ensure_ascii=False) if images else "{}"


async def _apply_kp_media(connection: Any, row: Dict[str, Any], details: Dict[str, Any]) -> None:
    # The audit fetches the same /films/{id} card as kp_description_worker.
    # Write every Russian text field here and mark kp_description_checked_at,
    # so the description worker does not request the same card again.  The
    # CASE conditions are identical to kp_description_worker.UPDATE_SQL: an
    # empty or non-Russian value is replaced, a real Russian value is kept.
    await connection.execute(
        """
        UPDATE titles SET
            kp_images = CASE WHEN $3::jsonb <> '{}'::jsonb THEN $3::jsonb ELSE kp_images END,
            cover_url = CASE WHEN $4::text IS NOT NULL THEN $4::text ELSE cover_url END,
            logo_url = CASE WHEN $5::text IS NOT NULL THEN $5::text ELSE logo_url END,
            title_ru = CASE
              WHEN (title_ru IS NULL OR btrim(title_ru) = '' OR title_ru !~ '[А-Яа-яЁё]')
               AND $6::text ~ '[А-Яа-яЁё]' THEN $6
              ELSE title_ru
            END,
            overview_ru = CASE
              WHEN (overview_ru IS NULL OR btrim(overview_ru) = '' OR overview_ru !~ '[А-Яа-яЁё]')
               AND $7::text ~ '[А-Яа-яЁё]' THEN $7
              ELSE overview_ru
            END,
            short_description_ru = CASE
              WHEN (short_description_ru IS NULL OR btrim(short_description_ru) = '' OR short_description_ru !~ '[А-Яа-яЁё]')
               AND $8::text ~ '[А-Яа-яЁё]' THEN $8
              ELSE short_description_ru
            END,
            tagline_ru = CASE
              WHEN (tagline_ru IS NULL OR btrim(tagline_ru) = '' OR tagline_ru !~ '[А-Яа-яЁё]')
               AND $9::text ~ '[А-Яа-яЁё]' THEN $9
              ELSE tagline_ru
            END,
            kp_description_checked_at = NOW(),
            updated_at = NOW()
        WHERE id = $1 AND media_type = $2
        """,
        row["id"],
        row["media_type"],
        _kp_images_payload(details),
        valid_image_url(details.get("coverUrl")),
        valid_image_url(details.get("logoUrl")),
        _russian_text(details.get("nameRu")),
        _russian_text(details.get("description")),
        _russian_text(details.get("shortDescription")),
        _russian_text(details.get("slogan")),
    )
    await invalidate_title_caches(connection, row["media_type"], row["id"])


async def apply_kp_media(pool: asyncpg.Pool, row: Dict[str, Any], details: Dict[str, Any]) -> None:
    async with pool.acquire() as connection:
        await _apply_kp_media(connection, row, details)


def _date(value: Any) -> Optional[date]:
    text = str(value or "").strip()
    if not DATE_RE.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _release_date(details: Dict[str, Any]) -> Optional[date]:
    return _date(details.get("premiereRu")) or _date(details.get("premiereWorld"))


def _score_for(row: Dict[str, Any], details: Dict[str, Any]) -> float:
    return score_kp_details(
        details,
        row["media_type"],
        row.get("imdb_id"),
        row.get("year"),
        row.get("title_ru"),
        row.get("original_title"),
        runtime=row.get("runtime"),
    )


def _needs_distribution_date(
    row: Dict[str, Any],
    details: Dict[str, Any],
    kp_id: Optional[int] = None,
) -> bool:
    if _release_date(details):
        return False
    same_mapping = kp_id is None or _int(row.get("kp_id")) == int(kp_id)
    if same_mapping and row.get("kp_release_date"):
        # A known date for the same Kinopoisk card is stable.  Do not spend a
        # /distributions request on every 30-day audit just to get it again.
        return False
    if (row.get("popularity") or 0) >= 5:
        return True
    kp_year = _int(details.get("year"))
    row_year = row.get("year")
    return kp_year is not None and row_year is not None and kp_year != row_year


def _needs_search(row: Dict[str, Any], details: Dict[str, Any]) -> bool:
    if (row.get("popularity") or 0) < 5:
        return False
    if not _imdb(row.get("imdb_id")):
        return False
    rating = _rating(details.get("ratingKinopoisk"))
    votes = _votes(details.get("ratingKinopoiskVoteCount")) or 0
    return (rating is not None and rating < 6) or votes < 1000


async def fetch_kp(
    session: aiohttp.ClientSession,
    kp_id: int,
    pool: Optional[asyncpg.Pool] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    url = f"{KP_API_BASE}/api/v2.2/films/{kp_id}"
    for attempt in range(3):
        if pool is not None:
            await reserve_kp(pool)
        await asyncio.sleep(1.0 / KP_RPS)
        try:
            async with session.get(url, headers={"X-API-KEY": KP_API_KEY}, timeout=20) as response:
                if response.status == 200:
                    data = await response.json(content_type=None)
                    return (data if isinstance(data, dict) else None), 200
                if response.status in (401, 403):
                    raise KpUnavailable(f"Kinopoisk key rejected: HTTP {response.status}")
                if response.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                return None, response.status
        except asyncio.TimeoutError:
            await asyncio.sleep(1.0 * (attempt + 1))
        except aiohttp.ClientError:
            await asyncio.sleep(1.0 * (attempt + 1))
    return None, None


async def fetch_distribution_date(
    session: aiohttp.ClientSession,
    kp_id: int,
    pool: Optional[asyncpg.Pool] = None,
) -> Optional[date]:
    url = f"{KP_API_BASE}/api/v2.2/films/{kp_id}/distributions"
    if pool is not None:
        await reserve_kp(pool)
    await asyncio.sleep(1.0 / KP_RPS)
    try:
        async with session.get(url, headers={"X-API-KEY": KP_API_KEY}, timeout=20) as response:
            if response.status != 200:
                return None
            data = await response.json(content_type=None)
    except (asyncio.TimeoutError, aiohttp.ClientError):
        return None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    candidates = []
    for item in items:
        if not isinstance(item, dict):
            continue
        value = _date(item.get("date"))
        if not value:
            continue
        country = item.get("country") if isinstance(item.get("country"), dict) else {}
        candidates.append((
            value,
            country.get("country") == "Россия",
            item.get("type") == "PREMIERE",
        ))
    if not candidates:
        return None
    candidates.sort(key=lambda value: (value[1], value[2]), reverse=True)
    return candidates[0][0]


async def search_kp(
    session: aiohttp.ClientSession,
    query: str,
    pool: Optional[asyncpg.Pool] = None,
) -> List[int]:
    query = (query or "").strip()
    if len(query) < 2:
        return []
    for attempt in range(3):
        if pool is not None:
            await reserve_kp(pool)
        await asyncio.sleep(1.0 / KP_RPS)
        try:
            async with session.get(
                f"{KP_API_BASE}/api/v2.1/films/search-by-keyword",
                params={"keyword": query, "page": 1},
                headers={"X-API-KEY": KP_API_KEY},
                timeout=20,
            ) as response:
                if response.status == 200:
                    data = await response.json(content_type=None)
                    return [
                        int(film["filmId"])
                        for film in (data.get("films") or [])
                        if film.get("filmId")
                    ][:8]
                if response.status in (401, 403):
                    raise KpUnavailable(f"Kinopoisk key rejected: HTTP {response.status}")
                if response.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                return []
        except (asyncio.TimeoutError, aiohttp.ClientError):
            await asyncio.sleep(1.0 * (attempt + 1))
    return []


async def fetch_kp_by_imdb(
    session: aiohttp.ClientSession,
    imdb_id: str,
    pool: Optional[asyncpg.Pool] = None,
) -> List[Dict[str, Any]]:
    """Return lightweight Kinopoisk cards for an exact IMDb id.

    This is only a candidate finder.  The caller still fetches the full card
    and validates type, title and year; a stored IMDb id can be stale.
    """
    imdb_id = str(imdb_id or "").strip()
    if not IMDB_RE.match(imdb_id):
        return []
    url = f"{KP_API_BASE}/api/v2.2/films"
    for attempt in range(3):
        if pool is not None:
            await reserve_kp(pool)
        await asyncio.sleep(1.0 / KP_RPS)
        try:
            async with session.get(
                url,
                params={"imdbId": imdb_id, "page": 1},
                headers={"X-API-KEY": KP_API_KEY},
                timeout=20,
            ) as response:
                if response.status == 200:
                    data = await response.json(content_type=None)
                    items = data.get("items") if isinstance(data, dict) else None
                    return [item for item in (items or []) if isinstance(item, dict)]
                if response.status in (401, 403):
                    raise KpUnavailable(f"Kinopoisk key rejected: HTTP {response.status}")
                if response.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                return []
        except asyncio.TimeoutError:
            await asyncio.sleep(1.0 * (attempt + 1))
        except aiohttp.ClientError:
            await asyncio.sleep(1.0 * (attempt + 1))
    return []


def _listing_matches(row: Dict[str, Any], item: Dict[str, Any], year_tolerance: int = 2) -> bool:
    """Cheap title/year/type check for an IMDb search result.

    The full card is validated later.  This filter only avoids fetching cards
    that cannot possibly belong to the row.
    """
    if not kp_type_matches(row["media_type"], item.get("type")):
        return False
    row_year = row.get("year")
    item_year = item.get("year")
    if row_year is not None and item_year is not None:
        try:
            if abs(int(item_year) - int(row_year)) > year_tolerance:
                return False
        except (TypeError, ValueError):
            return False
    title_ru = row.get("title_ru")
    original_title = row.get("original_title")
    titles = (item.get("nameRu"), item.get("nameOriginal"), item.get("nameEn"))
    if (title_ru or original_title) and any(value for value in titles):
        if not (
            titles_match(title_ru, item.get("nameRu"))
            or titles_match(original_title, item.get("nameOriginal"))
            or titles_match(original_title, item.get("nameEn"))
        ):
            return False
    return True


async def _best_candidate(
    session: aiohttp.ClientSession,
    row: Dict[str, Any],
    candidate_ids: List[int],
    current_imdb: Optional[str],
    current_details: Optional[Dict[str, Any]],
    pool: Optional[asyncpg.Pool],
    require_title_year: bool,
) -> Optional[Tuple[int, Dict[str, Any], float]]:
    current_votes = _votes((current_details or {}).get("ratingKinopoiskVoteCount")) or 0
    best: Optional[Tuple[int, Dict[str, Any], float]] = None
    for candidate_id in candidate_ids[:12]:
        details, _status = await fetch_kp(session, candidate_id, pool)
        if not details:
            continue
        ok, _reason = validate_kp_details(
            details,
            row["media_type"],
            row.get("imdb_id"),
            row.get("year"),
            row.get("title_ru"),
            row.get("original_title"),
            require_title_year=require_title_year,
            runtime=row.get("runtime"),
        )
        if not ok:
            continue
        score = _score_for(row, details)
        candidate_imdb = _imdb(details.get("imdbId"))
        candidate_votes = _votes(details.get("ratingKinopoiskVoteCount")) or 0
        if current_imdb and candidate_imdb == current_imdb and candidate_votes > max(current_votes * 2, current_votes + 1000):
            score += 100
        if best is None or score > best[2]:
            best = (candidate_id, details, score)
    return best


async def resolve_candidate(
    session: aiohttp.ClientSession,
    row: Dict[str, Any],
    current_details: Optional[Dict[str, Any]] = None,
    pool: Optional[asyncpg.Pool] = None,
) -> Optional[Tuple[int, Dict[str, Any], float]]:
    current_imdb = _imdb(row.get("imdb_id"))

    # 1. Exact IMDb lookup: one list request + one full-card request instead
    # of a keyword search and up to twelve detail requests.  Results are still
    # checked by type/title/year because a stored IMDb id may be stale.
    attempted: set[int] = set()
    if current_imdb:
        imdb_ids: List[int] = []
        for item in await fetch_kp_by_imdb(session, current_imdb, pool):
            candidate_id = _int(item.get("kinopoiskId"))
            if candidate_id and _listing_matches(row, item) and candidate_id not in imdb_ids:
                imdb_ids.append(candidate_id)
        best = await _best_candidate(
            session, row, imdb_ids, current_imdb, current_details, pool,
            require_title_year=True,
        )
        if best is not None:
            return best
        attempted = set(imdb_ids)

    # 2. Keyword fallback for cards whose IMDb id is missing, stale or absent
    # from Kinopoisk.  The same title/year check is applied whenever the row
    # already has an IMDb id.
    queries = []
    for value in (row.get("original_title"), row.get("title_ru"), row.get("title_en")):
        value = (value or "").strip()
        if len(value) >= 2 and value not in queries:
            queries.append(value)
    candidate_ids: List[int] = []
    for query in queries[:3]:
        for candidate_id in await search_kp(session, query, pool):
            if candidate_id not in attempted and candidate_id not in candidate_ids:
                candidate_ids.append(candidate_id)
    return await _best_candidate(
        session, row, candidate_ids, current_imdb, current_details, pool,
        require_title_year=bool(current_imdb),
    )


async def apply_details(
    pool: asyncpg.Pool,
    row: Dict[str, Any],
    kp_id: int,
    details: Dict[str, Any],
    release_date: Optional[date] = None,
) -> str:
    row_imdb = _imdb(row.get("imdb_id"))
    kp_imdb = _imdb(details.get("imdbId"))
    # A runtime-confirmed mapping may still have a wrong Kinopoisk IMDb id
    # (for example a short film). Keep the canonical row id and do not copy
    # ratings that belong to the other title.
    trust_kp_imdb = not row_imdb or not kp_imdb or row_imdb == kp_imdb
    async with pool.acquire() as connection:
        status = await connection.execute(
            APPLY_SQL,
            kp_id,
            _rating(details.get("ratingKinopoisk")),
            _votes(details.get("ratingKinopoiskVoteCount")),
            kp_imdb if trust_kp_imdb else None,
            _int(details.get("year")),
            release_date or _release_date(details),
            row["id"],
            row["media_type"],
            _rating(details.get("ratingImdb")) if trust_kp_imdb else None,
            _votes(details.get("ratingImdbVoteCount")) if trust_kp_imdb else None,
            row.get("kp_id"),
        )
        await _apply_kp_media(connection, row, details)
        return status


async def clear_mapping(pool: asyncpg.Pool, row: Dict[str, Any], reason: str) -> None:
    async with pool.acquire() as connection:
        await connection.execute(CLEAR_SQL, reason[:200], row["id"], row["media_type"], row.get("kp_id"))
        await invalidate_title_caches(connection, row["media_type"], row["id"], credits=True)


async def mark_checked(pool: asyncpg.Pool, row: Dict[str, Any], note: str) -> None:
    async with pool.acquire() as connection:
        await connection.execute(CHECKED_SQL, note[:200], row["id"], row["media_type"], row.get("kp_id"))


async def process_row(pool: asyncpg.Pool, session: aiohttp.ClientSession, row: Dict[str, Any]) -> str:
    kp_id = int(row["kp_id"])
    details, status = await fetch_kp(session, kp_id, pool)

    if details is None:
        if status == 400:
            # The unofficial provider does not know very new Kinopoisk ids yet.
            # Keep the id and retry later instead of hiding a valid mapping.
            await mark_checked(pool, row, "kp_400_retry")
            return "retry"
        if status == 404:
            await clear_mapping(pool, row, "kp_404")
            return "cleared"
        await mark_checked(pool, row, f"kp_error_{status or 'network'}")
        return "error"

    ok, reason = validate_kp_details(
        details,
        row["media_type"],
        row.get("imdb_id"),
        row.get("year"),
        row.get("title_ru"),
        row.get("original_title"),
        runtime=row.get("runtime"),
    )

    release_date = _release_date(details)
    if _needs_distribution_date(row, details, kp_id):
        release_date = await fetch_distribution_date(session, kp_id, pool)

    if not ok:
        replacement = await resolve_candidate(session, row, details, pool)
        if replacement:
            candidate_id, candidate_details, _score = replacement
            replacement_date = _release_date(candidate_details)
            if _needs_distribution_date(row, candidate_details, candidate_id):
                replacement_date = await fetch_distribution_date(session, candidate_id, pool)
            await apply_details(pool, row, candidate_id, candidate_details, replacement_date)
            return "remapped"
        await clear_mapping(pool, row, reason or "kp_validation_failed")
        return "cleared"

    if _needs_search(row, details):
        replacement = await resolve_candidate(session, row, details, pool)
        if replacement and replacement[2] > _score_for(row, details) + 10:
            candidate_id, candidate_details, _score = replacement
            replacement_date = _release_date(candidate_details)
            if _needs_distribution_date(row, candidate_details, candidate_id):
                replacement_date = await fetch_distribution_date(session, candidate_id, pool)
            await apply_details(pool, row, candidate_id, candidate_details, replacement_date)
            return "remapped"

    await apply_details(pool, row, kp_id, details, release_date)
    return "ok"


async def record_job_run(pool: asyncpg.Pool, status: str, error: Optional[str] = None) -> None:
    run_date = local_run_date(TIMEZONE)
    async with pool.acquire() as connection:
        await connection.execute(
            """
            INSERT INTO scheduled_job_runs
              (job_name, run_date, status, started_at, finished_at, error_message)
            VALUES ($1, $2, $3, NOW(),
                    CASE WHEN $3 = 'running' THEN NULL ELSE NOW() END, $4)
            ON CONFLICT (job_name, run_date) DO UPDATE SET
              status = EXCLUDED.status,
              started_at = CASE WHEN EXCLUDED.status = 'running' THEN NOW() ELSE scheduled_job_runs.started_at END,
              finished_at = EXCLUDED.finished_at,
              error_message = EXCLUDED.error_message
            """,
            JOB_NAME,
            run_date,
            status,
            (error or "")[:2000] or None,
        )


async def run_once(limit: int) -> int:
    if not KP_API_KEY:
        logger.error("KP_API_KEY is not configured")
        return 1

    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=4,
        server_settings={"application_name": "kp-audit-worker"},
    )
    started = time.monotonic()
    counts = {"ok": 0, "remapped": 0, "cleared": 0, "retry": 0, "error": 0}
    lock_connection = None
    fatal = False
    try:
        lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
        if lock_connection is None:
            logger.info("Another KP job is running; skipping this audit batch")
            return 0
        await mark_stale_running_failed(pool, JOB_NAME)
        await record_job_run(pool, "running")
        async with pool.acquire() as connection:
            rows = await connection.fetch(QUEUE_SQL, limit)
        logger.info("Kinopoisk audit queue: %s rows (limit %s)", len(rows), limit)

        async with aiohttp.ClientSession() as session:
            for position, row in enumerate(rows, 1):
                try:
                    result = await process_row(pool, session, row)
                    counts[result] = counts.get(result, 0) + 1
                except KpBudgetExhausted as error:
                    logger.info("%s; stopping this batch", error)
                    counts["budget_exhausted"] = counts.get("budget_exhausted", 0) + 1
                    break
                except KpUnavailable as error:
                    logger.error("%s; stopping this batch", error)
                    fatal = True
                    counts["error"] += len(rows) - position + 1
                    break
                except Exception:  # noqa: BLE001
                    logger.exception("KP audit failed for %s/%s", row["media_type"], row["id"])
                    counts["error"] += 1
                if position % 500 == 0:
                    logger.info("Kinopoisk audit progress: %s/%s %s", position, len(rows), counts)

        status = "failed" if fatal else "succeeded"
        note = ", ".join(f"{key}={value}" for key, value in counts.items() if value) or None
        await record_job_run(pool, status, note)
        logger.info(
            "Kinopoisk audit done in %.1fs: %s",
            time.monotonic() - started,
            counts,
        )
        return 1 if fatal else 0
    except asyncio.CancelledError:
        try:
            await record_job_run(pool, "failed", "interrupted by shutdown")
        except Exception:  # noqa: BLE001
            logger.exception("Could not record interrupted KP audit")
        raise
    except Exception as error:  # noqa: BLE001
        logger.exception("Kinopoisk audit failed")
        try:
            await record_job_run(pool, "failed", str(error))
        except Exception:  # noqa: BLE001
            logger.exception("Could not record the failed KP audit job")
        return 1
    finally:
        if lock_connection is not None:
            await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()


async def daemon() -> int:
    stop = install_stop_handlers()
    times = parse_run_times(RUN_AT)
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
        logger.warning("Catch-up check failed: %s", error)
    if catch_up_due(datetime.now(timezone.utc), times, TIMEZONE, last_success):
        logger.info("Kinopoisk audit catch-up run is due")
        try:
            await await_with_stop(run_once(KP_LIMIT), stop)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.exception("Kinopoisk audit catch-up failed; keeping daemon alive")
    while not stop.is_set():
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        logger.info("Next Kinopoisk audit: %s (%s %s)", next_at.isoformat(), RUN_AT, TIMEZONE)
        if await sleep_or_stop(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()), stop):
            break
        try:
            await await_with_stop(run_once(KP_LIMIT), stop)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001
            logger.exception("Kinopoisk audit failed; keeping daemon alive")
    return 0


def main() -> None:
    logging.basicConfig(
        level=os.environ["LOG_LEVEL"].upper(),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="Kinopoisk mapping and rating audit")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one batch and exit")
    mode.add_argument("--daemon", action="store_true", help="Run daily at KP_AUDIT_RUN_AT")
    parser.add_argument("--limit", type=int, default=0, help="Override the batch size")
    args = parser.parse_args()
    limit = args.limit if args.limit > 0 else KP_LIMIT
    try:
        if args.daemon:
            sys.exit(asyncio.run(daemon()))
        sys.exit(asyncio.run(run_once(limit)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
