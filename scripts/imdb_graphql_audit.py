#!/usr/bin/env python3
"""Canonicalize IMDb ids through the GraphQL endpoint used by IMDb clients.

This is an internal, undocumented endpoint.  It is deliberately limited to a
small audit batch and caches every id.  Old IMDb ids are resolved to the
canonical id (for example tt27125507 -> tt15787314), and a conflicting alias is
removed instead of turning a wrong correction into a permanent redirect.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mapping_validation import (  # noqa: E402
    normalize_title,
    title_similarity,
    title_similarity_translit,
    transliterate_ru,
)
from cache_invalidation import invalidate_title_caches  # noqa: E402
from imdb_dataset import next_run_at, next_weekday_run_at  # noqa: E402
from worker_runtime import await_with_stop, catch_up_due, install_stop_handlers, sleep_or_stop  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

GRAPHQL_URL = os.environ["IMDB_GRAPHQL_URL"]
IMDB_ID_RE = re.compile(r"^tt\d{5,12}$")
RPS = max(0.5, float(os.environ["IMDB_GRAPHQL_RPS"]))
MIN_YEAR = int(os.environ["IMDB_GRAPHQL_AUDIT_MIN_YEAR"])
REPORT_PATH = os.environ["IMDB_GRAPHQL_REPORT"]
RUN_AT = os.environ["IMDB_GRAPHQL_AUDIT_RUN_AT"]
TIMEZONE = os.environ["IMDB_GRAPHQL_AUDIT_TIMEZONE"]
WEEKDAY = max(0, min(6, int(os.environ["IMDB_GRAPHQL_AUDIT_WEEKDAY"])))
LIMIT = max(0, int(os.environ["IMDB_GRAPHQL_AUDIT_LIMIT"]))
ALL_LIMIT = max(0, int(os.environ["IMDB_GRAPHQL_AUDIT_ALL_LIMIT"]))
DAILY_RUN_AT = os.environ["IMDB_GRAPHQL_AUDIT_DAILY_RUN_AT"]
DAILY_LIMIT = max(0, int(os.environ["IMDB_GRAPHQL_AUDIT_DAILY_LIMIT"]))

AUDIT_REPORT_DIR = os.environ["IMDB_AUDIT_REPORT_DIR"].rstrip("/")
SEARCH_RUN_AT = os.environ["IMDB_SEARCH_RUN_AT"]
SEARCH_MIN_YEAR = int(os.environ["IMDB_SEARCH_MIN_YEAR"])
SEARCH_COUNTRY = os.environ["IMDB_SEARCH_COUNTRY"]
SEARCH_LIMIT = max(0, int(os.environ["IMDB_SEARCH_LIMIT"]))
SEARCH_DAILY_LIMIT = max(0, int(os.environ["IMDB_SEARCH_DAILY_LIMIT"]))
SEARCH_NONRU_RUN_AT = os.environ["IMDB_SEARCH_NONRU_RUN_AT"]
SEARCH_NONRU_LIMIT = max(0, int(os.environ["IMDB_SEARCH_NONRU_LIMIT"]))
SEARCH_NONRU_MIN_YEAR = int(os.environ["IMDB_SEARCH_NONRU_MIN_YEAR"])
SEARCH_NONRU_MIN_POPULARITY = float(os.environ["IMDB_SEARCH_NONRU_MIN_POPULARITY"])
SEARCH_NONRU_EXCLUDE_COUNTRY = os.environ["IMDB_SEARCH_NONRU_EXCLUDE_COUNTRY"]
SEARCH_RECHECK_DAYS = max(0, int(os.environ["IMDB_SEARCH_RECHECK_DAYS"]))
SEARCH_SIMILARITY = min(1.0, max(0.5, float(os.environ["IMDB_SEARCH_SIMILARITY"])))
SEARCH_MARGIN = max(0.0, float(os.environ["IMDB_SEARCH_MARGIN"]))
SEARCH_MAX_TERMS = max(1, min(3, int(os.environ["IMDB_SEARCH_MAX_TERMS"])))

HEADERS = {
    "Content-Type": "application/json",
    "x-imdb-client-name": "imdb-web-next",
    "x-imdb-user-country": "US",
    "x-imdb-user-language": "en-US",
    "Origin": os.environ["IMDB_ORIGIN"],
    "Referer": os.environ["IMDB_REFERER"],
}

TITLE_QUERY = """
query Title($id: ID!) {
  title(id: $id) {
    id
    titleText { text }
    originalTitleText { text }
    releaseYear { year }
    releaseDate { year }
    runtime { seconds }
    titleType { id }
    akas(first: 50) {
      edges { node { text language { id } country { id } } }
    }
  }
}
"""

SEARCH_QUERY = """
query SearchTitles($term: String!, $first: Int!) {
  mainSearch(first: $first, options: {searchTerm: $term, type: TITLE}) {
    edges {
      node {
        entity {
          ... on Title {
            id
            titleText { text }
            originalTitleText { text }
            releaseYear { year }
            releaseDate { year }
            runtime { seconds }
            titleType { id }
          }
        }
      }
    }
  }
}
"""

MOVIE_TYPES = {"movie", "tvMovie", "video", "tvSpecial", "tvMiniSeries"}
TV_TYPES = {"tvSeries", "tvMiniSeries", "tvMovie", "tvSpecial", "tvShort"}
CLEARLY_WRONG_TYPES = {"tvEpisode", "tvPilot", "podcastEpisode", "podcastSeries", "musicVideo", "videoGame"}


def _imdb(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if IMDB_ID_RE.match(text) else None


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _type_ok(media_type: str, title_type: Optional[str], runtime: Optional[int]) -> bool:
    if not title_type:
        return False
    if media_type == "movie":
        if title_type in MOVIE_TYPES:
            return True
        if title_type in ("short", "tvShort"):
            # TMDB often leaves runtime at 0; do not reject a title only
            # because the runtime is unknown.
            return runtime is None or runtime <= 40
        return False
    return title_type in TV_TYPES


def _imdb_titles(data: Dict[str, Any]) -> List[str]:
    values = [
        (data.get("titleText") or {}).get("text"),
        (data.get("originalTitleText") or {}).get("text"),
    ]
    for edge in ((data.get("akas") or {}).get("edges") or []):
        node = edge.get("node") or {}
        values.append(node.get("text"))
    return [str(value) for value in values if value]


def _title_similarity(row: Dict[str, Any], data: Dict[str, Any]) -> float:
    best = 0.0
    for db_title in (row.get("title_ru"), row.get("title_en"), row.get("original_title")):
        for imdb_title in _imdb_titles(data):
            best = max(best, title_similarity(db_title, imdb_title))
    return best


def _has_latin_title(row: Dict[str, Any]) -> bool:
    return any(
        re.search(r"[A-Za-z]", str(row.get(key) or ""))
        for key in ("title_en", "original_title")
    )


def _year_diff(row: Dict[str, Any], data: Dict[str, Any]) -> Optional[int]:
    year = row.get("year")
    if year is None:
        return None
    years = [
        (data.get("releaseYear") or {}).get("year"),
        (data.get("releaseDate") or {}).get("year"),
    ]
    diffs = [abs(int(year) - int(value)) for value in years if value is not None]
    return min(diffs) if diffs else None


def _runtime_minutes(data: Dict[str, Any]) -> int:
    seconds = (data.get("runtime") or {}).get("seconds")
    return round(seconds / 60) if seconds else 0


def _score(row: Dict[str, Any], data: Dict[str, Any]) -> float:
    title_type = (data.get("titleType") or {}).get("id")
    runtime = row.get("runtime")
    score = 100.0 if _type_ok(row["media_type"], title_type, runtime) else 0.0
    diff = _year_diff(row, data)
    if diff is not None:
        score += {0: 50.0, 1: 30.0, 2: 10.0}.get(diff, 0.0)
    score += _title_similarity(row, data) * 50.0
    return score


def _decision(row: Dict[str, Any], data: Dict[str, Any]) -> Tuple[bool, float, Optional[int], bool, Optional[str]]:
    """Conservative keep/clear decision for an existing IMDb id.

    A regional title can differ from the primary one, so the query also reads
    IMDb akas.  A type mismatch alone is not a reason to clear: TMDB movies are
    often IMDb tvSpecial/tvMovie entries, and TMDB tv cards can be tvMovie.
    """
    title_type = (data.get("titleType") or {}).get("id")
    type_ok = _type_ok(row["media_type"], title_type, row.get("runtime"))
    year_diff = _year_diff(row, data)
    similarity = _title_similarity(row, data)
    if not _has_latin_title(row):
        # A Cyrillic/Japanese-only card cannot be compared to IMDb's English
        # primary title; rely on type and year instead.
        similarity = 1.0

    tmdb_runtime = int(row.get("runtime") or 0)
    imdb_runtime = _runtime_minutes(data)

    if not title_type or title_type in CLEARLY_WRONG_TYPES:
        # A missing type or an episode/podcast/music-video id is not a valid
        # mapping for a movie or TV card.
        valid = False
    elif type_ok and (year_diff is None or year_diff <= 2):
        # Same type and close release year: translations and transliterations
        # often have a low text similarity, so do not clear on title alone.
        valid = True
    elif type_ok and tmdb_runtime and imdb_runtime:
        # A large year gap is acceptable for a re-release or a production
        # year, but only when the runtime also matches.
        valid = abs(tmdb_runtime - imdb_runtime) <= 30
    elif similarity >= 0.6:
        valid = True
    else:
        valid = False
    return valid, similarity, year_diff, type_ok, title_type


def _search_entities(payload: Any) -> List[Dict[str, Any]]:
    """Extract title entities from a ``mainSearch`` GraphQL response."""
    if not isinstance(payload, dict):
        return []
    search = ((payload.get("data") or {}).get("mainSearch") or {})
    edges = search.get("edges") if isinstance(search, dict) else None
    entities: List[Dict[str, Any]] = []
    for edge in edges or []:
        node = (edge or {}).get("node") or {}
        entity = node.get("entity") or {}
        if isinstance(entity, dict) and _imdb(entity.get("id")):
            entities.append(entity)
    return entities


def _search_terms(row: Dict[str, Any]) -> List[str]:
    """Search terms ordered from the most international title to the local one."""
    terms: List[str] = []
    seen = set()
    for key in ("title_en", "original_title", "title_ru"):
        text = str(row.get(key) or "").strip()
        normalized = normalize_title(text)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        terms.append(text)
    return terms[:SEARCH_MAX_TERMS]


def _title_tokens(value: Optional[str]) -> set:
    return {
        token
        for token in normalize_title(transliterate_ru(value)).split()
        if len(token) > 1
    }


def _tokens_subset(left: Optional[str], right: Optional[str]) -> bool:
    """True when one title's tokens are a subset of the other's.

    This is diagnostic only: a subset such as "The Mute" inside "The Cursed
    Alpha's Mute Bride" is not proof of the same title.  The acceptance gate
    uses the transliterated similarity score.
    """
    first = _title_tokens(left)
    second = _title_tokens(right)
    if len(first) < 2 or len(second) < 2:
        return False
    return first.issubset(second) or second.issubset(first)


def _search_title_similarity(row: Dict[str, Any], data: Dict[str, Any]) -> Tuple[float, bool]:
    best = 0.0
    subset = False
    imdb_titles = _imdb_titles(data)
    for db_title in (row.get("title_ru"), row.get("title_en"), row.get("original_title")):
        if not db_title:
            continue
        for imdb_title in imdb_titles:
            best = max(best, title_similarity_translit(db_title, imdb_title))
            subset = subset or _tokens_subset(db_title, imdb_title)
    return best, subset


def _search_decision(row: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    """Validate one search result against a DB row.

    The search fallback is stricter than the audit: a wrong new id is worse
    than a missing one, so type, year and runtime must all agree and the title
    must pass a transliterated similarity threshold.
    """
    title_type = (data.get("titleType") or {}).get("id")
    type_ok = _type_ok(row["media_type"], title_type, row.get("runtime"))
    year_diff = _year_diff(row, data)
    similarity, subset = _search_title_similarity(row, data)
    db_runtime = int(row.get("runtime") or 0)
    imdb_runtime = _runtime_minutes(data)
    runtime_diff = abs(db_runtime - imdb_runtime) if db_runtime and imdb_runtime else None

    if not type_ok:
        reason = "type_mismatch"
    elif year_diff is None or year_diff > 1:
        reason = "year_mismatch"
    elif runtime_diff is not None and runtime_diff > 15:
        reason = "runtime_mismatch"
    elif similarity < SEARCH_SIMILARITY:
        # A token subset alone is not enough: "The Mute" is a subset of
        # "The Cursed Alpha's Mute Bride", but those are different titles.
        # Subset is kept in the report as a diagnostic only.
        reason = "title_mismatch"
    else:
        reason = "ok"

    return {
        "ok": reason == "ok",
        "reason": reason,
        "similarity": similarity,
        "subset": subset,
        "year_diff": year_diff,
        "runtime_diff": runtime_diff,
        "type_ok": type_ok,
        "title_type": title_type,
        "title": (data.get("titleText") or {}).get("text") or "",
        "original_title": (data.get("originalTitleText") or {}).get("text") or "",
        "year": (data.get("releaseYear") or {}).get("year"),
        "imdb_id": _imdb(data.get("id")),
        "runtime": imdb_runtime,
    }


def _search_score(candidate: Dict[str, Any], rank: int) -> float:
    year_diff = candidate.get("year_diff") or 0
    return (
        candidate["similarity"] * 100.0
        + {0: 20.0, 1: 10.0}.get(year_diff, 0.0)
        + (5.0 if candidate.get("subset") else 0.0)
        + max(0.0, 10.0 - rank * 2.0)
    )


def _search_match(row: Dict[str, Any], candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pick at most one unambiguous IMDb candidate.

    Returns an action of ``match``, ``ambiguous`` or ``no_match``.  Ambiguous
    and rejected candidates are reported but never written.
    """
    evaluated: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    seen = set()
    for rank, data in enumerate(candidates):
        candidate = _search_decision(row, data)
        if not candidate["imdb_id"] or candidate["imdb_id"] in seen:
            continue
        seen.add(candidate["imdb_id"])
        candidate["rank"] = rank
        candidate["score"] = _search_score(candidate, rank)
        if candidate["ok"]:
            evaluated.append(candidate)
        else:
            rejected.append(candidate)

    if not evaluated:
        best = max(rejected, key=lambda item: item["score"], default=None)
        if best is None:
            return {"action": "no_match", "reason": "no_candidates"}
        return {
            "action": "no_match",
            "reason": best["reason"],
            "closest": best,
        }

    evaluated.sort(key=lambda item: item["score"], reverse=True)
    best = evaluated[0]
    if len(evaluated) > 1 and best["score"] - evaluated[1]["score"] < SEARCH_MARGIN:
        return {
            "action": "ambiguous",
            "reason": "similar_candidates",
            "closest": best,
            "runner_up": evaluated[1],
            "candidates": len(evaluated),
        }
    return {"action": "match", "reason": "unique", "closest": best, "candidates": len(evaluated)}


class GraphqlClient:
    def __init__(self) -> None:
        self.session: Optional[aiohttp.ClientSession] = None
        self.cache: Dict[str, Any] = {}
        self.lock = asyncio.Lock()
        self.requests = 0
        self.retries = 0
        self.failures = 0

    async def __aenter__(self):
        timeout = aiohttp.ClientTimeout(total=25, connect=15)
        self.session = aiohttp.ClientSession(timeout=timeout)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self.session:
            await self.session.close()

    async def title(self, imdb_id: str) -> Optional[Dict[str, Any]]:
        imdb_id = _imdb(imdb_id) or ""
        if not imdb_id:
            return None
        async with self.lock:
            if imdb_id in self.cache:
                return self.cache[imdb_id]
            await asyncio.sleep(1.0 / RPS)
            self.cache[imdb_id] = None
            self.requests += 1
        for attempt in range(3):
            try:
                async with self.session.post(
                    GRAPHQL_URL,
                    headers=HEADERS,
                    json={"query": TITLE_QUERY, "variables": {"id": imdb_id}},
                ) as response:
                    if response.status in (429, 500, 502, 503, 504):
                        self.retries += 1
                        await asyncio.sleep(2.0 * (attempt + 1))
                        continue
                    if response.status in (401, 403):
                        raise RuntimeError(f"IMDb GraphQL rejected the request: HTTP {response.status}")
                    payload = await response.json(content_type=None)
                    title = ((payload.get("data") or {}).get("title")) if isinstance(payload, dict) else None
                    self.cache[imdb_id] = title if isinstance(title, dict) else None
                    return self.cache[imdb_id]
            except (asyncio.TimeoutError, aiohttp.ClientError):
                self.retries += 1
                await asyncio.sleep(1.5 * (attempt + 1))
        self.failures += 1
        return None

    async def search(self, term: str, first: int = 8) -> List[Dict[str, Any]]:
        """Search IMDb titles through the same internal GraphQL endpoint."""
        term = str(term or "").strip()
        if not term:
            return []
        key = f"search:{normalize_title(term)}"
        async with self.lock:
            if key in self.cache:
                return self.cache[key] or []
            await asyncio.sleep(1.0 / RPS)
            self.cache[key] = []
            self.requests += 1
        for attempt in range(3):
            try:
                async with self.session.post(
                    GRAPHQL_URL,
                    headers=HEADERS,
                    json={"query": SEARCH_QUERY, "variables": {"term": term, "first": first}},
                ) as response:
                    if response.status in (429, 500, 502, 503, 504):
                        self.retries += 1
                        await asyncio.sleep(2.0 * (attempt + 1))
                        continue
                    if response.status in (401, 403):
                        raise RuntimeError(f"IMDb GraphQL rejected the search: HTTP {response.status}")
                    payload = await response.json(content_type=None)
                    entities = _search_entities(payload)
                    self.cache[key] = entities
                    return entities
            except (asyncio.TimeoutError, aiohttp.ClientError):
                self.retries += 1
                await asyncio.sleep(1.5 * (attempt + 1))
        self.failures += 1
        return []


async def load_targets(pool: asyncpg.Pool, mode: str, limit: int, min_year: int, ids: Optional[List[int]] = None) -> List[Dict[str, Any]]:
    if mode == "russia":
        sql = """
            SELECT id, media_type, title_ru, title_en, original_title, year, runtime, imdb_id
            FROM titles
            WHERE tmdb_status='done' AND imdb_id ~ '^tt[0-9]{5,12}$'
              AND year >= $1 AND countries_ru ILIKE '%Россия%'
        """
    elif mode == "all":
        sql = """
            SELECT id, media_type, title_ru, title_en, original_title, year, runtime, imdb_id
            FROM titles
            WHERE tmdb_status='done' AND imdb_id ~ '^tt[0-9]{5,12}$'
              AND year >= $1
        """
    else:
        return []
    params: List[Any] = [min_year]
    if ids:
        params.append(list(ids))
        sql += f" AND id = ANY(${len(params)}::bigint[])"
    if mode == "russia":
        sql += " ORDER BY updated_at DESC NULLS LAST, id"
    else:
        sql += " ORDER BY imdb_checked_at ASC NULLS FIRST, updated_at ASC NULLS LAST, id"
    if limit > 0:
        params.append(limit)
        sql += f" LIMIT ${len(params)}"
    rows = await pool.fetch(sql, *params)
    return [dict(row) for row in rows]


FILL_SEARCH_SQL = """
UPDATE titles
SET imdb_id=$1, rating_imdb=NULL, votes_imdb=NULL, omdb_ratings=NULL,
    imdb_status='done', imdb_checked_at=NULL,
    imdb_search_checked_at=NOW(), updated_at=NOW()
WHERE id=$2 AND media_type=$3 AND (imdb_id IS NULL OR imdb_id = '')
"""


async def load_search_targets(
    pool: asyncpg.Pool,
    limit: int,
    min_year: int,
    country: str,
    ids: Optional[List[int]] = None,
    recheck_days: int = SEARCH_RECHECK_DAYS,
    exclude_country: str = "",
    min_popularity: float = 0.0,
) -> List[Dict[str, Any]]:
    params: List[Any] = [
        min_year, country, max(0, recheck_days), exclude_country, max(0.0, min_popularity),
    ]
    conditions = [
        "tmdb_status='done'",
        "(imdb_id IS NULL OR imdb_id = '')",
        "year >= $1",
        "($2 = '' OR countries_ru ILIKE '%' || $2 || '%')",
        "($3::int = 0 OR imdb_search_checked_at IS NULL"
        " OR imdb_search_checked_at < NOW() - make_interval(days => $3::int))",
        "($4 = '' OR countries_ru NOT ILIKE '%' || $4 || '%')",
        "COALESCE(popularity, 0) >= $5",
    ]
    if ids:
        params.append(list(ids))
        conditions.append(f"id = ANY(${len(params)}::bigint[])")
    sql = f"""
        SELECT id, media_type, title_ru, title_en, original_title, year, runtime, imdb_id
        FROM titles
        WHERE {' AND '.join(conditions)}
        ORDER BY COALESCE(votes_tmdb, 0) DESC, COALESCE(popularity, 0) DESC NULLS LAST, id
    """
    if limit > 0:
        params.append(limit)
        sql += f" LIMIT ${len(params)}"
    return [dict(row) for row in await pool.fetch(sql, *params)]


async def mark_search_checked(pool: asyncpg.Pool, rows: List[Dict[str, Any]]) -> None:
    if not rows:
        return
    await pool.execute(
        """
        UPDATE titles AS i
        SET imdb_search_checked_at = NOW()
        FROM unnest($1::bigint[], $2::text[]) AS t(id, media_type)
        WHERE i.id = t.id AND i.media_type = t.media_type
          AND (i.imdb_id IS NULL OR i.imdb_id = '')
        """,
        [int(row["id"]) for row in rows],
        [str(row["media_type"]) for row in rows],
    )


async def apply_search_match(
    pool: asyncpg.Pool,
    row: Dict[str, Any],
    match: Dict[str, Any],
    dry_run: bool,
) -> str:
    """Write a unique search match, never overwriting an existing id."""
    candidate = match.get("closest") or {}
    imdb_id = _imdb(candidate.get("imdb_id"))
    if not imdb_id:
        return "invalid_candidate"
    owner = await pool.fetchval(
        "SELECT 1 FROM titles WHERE imdb_id=$1 LIMIT 1",
        imdb_id,
    )
    if owner:
        return "id_taken"
    if dry_run:
        return "would_fill"
    try:
        status = await pool.execute(
            FILL_SEARCH_SQL,
            imdb_id,
            row["id"],
            row["media_type"],
        )
    except asyncpg.UniqueViolationError:
        return "id_taken"
    return "filled" if status == "UPDATE 1" else "not_updated"


def _match_report(row: Dict[str, Any], match: Dict[str, Any], action: str, terms: List[str]) -> Dict[str, Any]:
    candidate = match.get("closest") or {}
    runner_up = match.get("runner_up") or {}
    candidate_id = candidate.get("imdb_id") or ""
    written = candidate_id if action in ("filled", "would_fill", "id_taken", "not_updated") else ""
    return {
        "id": row["id"],
        "media_type": row["media_type"],
        "title_ru": row.get("title_ru") or "",
        "title_en": row.get("title_en") or "",
        "year": row.get("year") or "",
        "action": action,
        "reason": match.get("reason") or "",
        "imdb_id": written,
        "candidate_id": candidate_id,
        "candidate_title": candidate.get("title") or "",
        "candidate_original_title": candidate.get("original_title") or "",
        "candidate_type": candidate.get("title_type") or "",
        "candidate_year": candidate.get("year") or "",
        "similarity": round(float(candidate.get("similarity") or 0.0), 3),
        "year_diff": candidate.get("year_diff") if candidate.get("year_diff") is not None else "",
        "runtime_diff": candidate.get("runtime_diff") if candidate.get("runtime_diff") is not None else "",
        "candidates": match.get("candidates") or 0,
        "runner_up_id": runner_up.get("imdb_id") or "",
        "runner_up_title": runner_up.get("title") or "",
        "terms": " | ".join(terms),
    }


async def search_missing(
    pool: asyncpg.Pool,
    client: GraphqlClient,
    limit: int,
    min_year: int,
    country: str,
    dry_run: bool,
    ids: Optional[List[int]] = None,
    recheck_days: int = SEARCH_RECHECK_DAYS,
    exclude_country: str = "",
    min_popularity: float = 0.0,
) -> Tuple[Dict[str, int], List[Dict[str, Any]]]:
    targets = await load_search_targets(
        pool, limit, min_year, country, ids, recheck_days,
        exclude_country, min_popularity,
    )
    counts = {
        "checked": 0, "filled": 0, "would_fill": 0, "ambiguous": 0,
        "no_match": 0, "id_taken": 0, "errors": 0, "not_updated": 0,
    }
    report: List[Dict[str, Any]] = []
    checked_for_marker: List[Dict[str, Any]] = []
    print(
        f"search targets: {len(targets)} (min_year={min_year}, country={country!r}, "
        f"exclude_country={exclude_country!r}, min_popularity={min_popularity})",
        flush=True,
    )
    for row in targets:
        counts["checked"] += 1
        candidates: List[Dict[str, Any]] = []
        terms: List[str] = []
        match: Dict[str, Any] = {"action": "no_match", "reason": "no_candidates"}
        try:
            for term in _search_terms(row):
                terms.append(term)
                entities = await client.search(term)
                if entities:
                    candidates.extend(entities)
                match = _search_match(row, candidates)
                if match["action"] in ("match", "ambiguous"):
                    break
            if match["action"] == "match":
                action = await apply_search_match(pool, row, match, dry_run)
                counts[action] = counts.get(action, 0) + 1
                report.append(_match_report(row, match, action, terms))
                if action == "filled":
                    continue
            elif match["action"] == "ambiguous":
                counts["ambiguous"] += 1
                report.append(_match_report(row, match, "ambiguous", terms))
            else:
                counts["no_match"] += 1
                report.append(_match_report(row, match, "no_match", terms))
            if not dry_run:
                checked_for_marker.append(row)
        except Exception as error:  # noqa: BLE001
            counts["errors"] += 1
            print(f"{row['id']}/{row['media_type']}: {error!r}", flush=True)
            report.append({
                **{key: row.get(key) or "" for key in ("id", "media_type", "title_ru", "title_en", "year")},
                "action": "error",
                "reason": repr(error),
                "terms": " | ".join(terms),
            })
        if counts["checked"] % 50 == 0:
            print("search progress:", counts, flush=True)
    if not dry_run:
        await mark_search_checked(pool, checked_for_marker)
        if counts["filled"]:
            deleted = await pool.execute("DELETE FROM api_response_cache")
            print(f"api_response_cache: {deleted}", flush=True)
    return counts, report


def write_search_report(path: str, rows: List[Dict[str, Any]]) -> None:
    if not path or not rows:
        return
    fields = [
        "id", "media_type", "title_ru", "title_en", "year", "action", "reason",
        "imdb_id", "candidate_id", "candidate_title", "candidate_original_title",
        "candidate_type", "candidate_year", "similarity", "year_diff",
        "runtime_diff", "candidates", "runner_up_id", "runner_up_title", "terms",
    ]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fields})
    print(f"search report: {path}", flush=True)


async def fetch_alias_rows(pool: asyncpg.Pool) -> List[Dict[str, Any]]:
    return [dict(row) for row in await pool.fetch(
        """
        SELECT a.old_id, a.new_id, a.source,
               i.id, i.media_type, i.title_ru, i.title_en, i.original_title,
               i.year, i.runtime, i.imdb_id
        FROM imdb_id_aliases a
        LEFT JOIN titles i ON i.imdb_id = a.new_id AND i.tmdb_status='done'
        ORDER BY a.old_id
        """
    )]


async def audit_aliases(pool: asyncpg.Pool, client: GraphqlClient, dry_run: bool) -> Dict[str, int]:
    counts = {"kept": 0, "deleted": 0, "row_reverted": 0, "old_row_cleared": 0, "missing": 0}
    for row in await fetch_alias_rows(pool):
        old_id, new_id = row["old_id"], row["new_id"]
        old_data = await client.title(old_id)
        if not old_data:
            counts["missing"] += 1
            continue
        if old_data.get("id") == new_id:
            # IMDb redirects old_id to new_id.  A row must not keep using the
            # redirected id: that creates an alias/current-id conflict and can
            # show the wrong title.  Clear the old row, keep the redirect.
            owners = await pool.fetch(
                "SELECT id, media_type FROM titles WHERE imdb_id=$1 AND tmdb_status='done'",
                old_id,
            )
            if owners:
                counts["old_row_cleared"] += len(owners)
                if not dry_run:
                    await pool.execute(
                        "UPDATE titles SET imdb_id=NULL, rating_imdb=NULL, votes_imdb=NULL, "
                        "omdb_ratings=NULL, imdb_checked_at=NULL, updated_at=NOW() WHERE imdb_id=$1",
                        old_id,
                    )
            counts["kept"] += 1
            continue
        # The old id is a different title, not an IMDb remap.  Do not keep a
        # redirect that would send users to an unrelated card.
        counts["deleted"] += 1
        if not dry_run:
            await pool.execute("DELETE FROM imdb_id_aliases WHERE old_id=$1 AND new_id=$2", old_id, new_id)
        target = {
            "id": row["id"], "media_type": row["media_type"],
            "title_ru": row["title_ru"], "title_en": row["title_en"],
            "original_title": row["original_title"], "year": row["year"],
            "runtime": row["runtime"], "imdb_id": new_id,
        }
        if target["id"] is None:
            continue
        new_data = await client.title(new_id)
        old_score = _score(target, old_data)
        new_score = _score(target, new_data) if new_data else 0.0
        if old_score > new_score + 20:
            counts["row_reverted"] += 1
            if not dry_run:
                await pool.execute(
                    "UPDATE titles SET imdb_id=$1, rating_imdb=NULL, votes_imdb=NULL, omdb_ratings=NULL, updated_at=NOW() "
                    "WHERE id=$2 AND media_type=$3 AND imdb_id=$4",
                    old_id, target["id"], target["media_type"], new_id,
                )
    return counts


async def mark_checked(pool: asyncpg.Pool, row: Dict[str, Any]) -> None:
    await pool.execute(
        "UPDATE titles SET imdb_checked_at=NOW() WHERE id=$1 AND media_type=$2",
        row["id"],
        row["media_type"],
    )


async def audit_rows(pool: asyncpg.Pool, client: GraphqlClient, mode: str, limit: int, min_year: int, dry_run: bool, clear_invalid: bool, ids: Optional[List[int]] = None) -> Dict[str, int]:
    counts = {"checked": 0, "canonicalized": 0, "valid": 0, "cleared": 0, "invalid": 0, "missing": 0, "alias_skipped": 0}
    report: List[Dict[str, Any]] = []
    for row in await load_targets(pool, mode, limit, min_year, ids):
        counts["checked"] += 1
        current = _imdb(row.get("imdb_id"))
        if not current:
            continue
        data = await client.title(current)
        if not data:
            counts["missing"] += 1
            if not dry_run:
                await mark_checked(pool, row)
            continue
        canonical = _imdb(data.get("id"))
        if canonical and canonical != current:
            counts["canonicalized"] += 1
            if not dry_run:
                await pool.execute(
                    "UPDATE titles SET imdb_id=$1, rating_imdb=NULL, votes_imdb=NULL, omdb_ratings=NULL, updated_at=NOW() "
                    "WHERE id=$2 AND media_type=$3 AND imdb_id=$4",
                    canonical, row["id"], row["media_type"], current,
                )
                await invalidate_title_caches(pool, row["media_type"], int(row["id"]), credits=True)
                # Only add the redirect when no other row owns the old id.
                owner = await pool.fetchval(
                    "SELECT 1 FROM titles WHERE imdb_id=$1 AND NOT (id=$2 AND media_type=$3) LIMIT 1",
                    current, row["id"], row["media_type"],
                )
                if owner:
                    counts["alias_skipped"] += 1
                else:
                    await pool.execute(
                        "INSERT INTO imdb_id_aliases(old_id,new_id,source) VALUES ($1,$2,'imdb_graphql_audit') ON CONFLICT DO NOTHING",
                        current, canonical,
                    )
                await mark_checked(pool, row)
            continue
        valid, similarity, year_diff, type_ok, title_type = _decision(row, data)
        if not valid:
            counts["invalid"] += 1
            report.append({
                "id": row["id"], "media_type": row["media_type"],
                "title": row.get("title_en") or row.get("title_ru"),
                "year": row.get("year"), "imdb_id": current, "action": "cleared" if clear_invalid else "would_clear",
                "similarity": round(similarity, 3), "year_diff": year_diff,
                "type_ok": int(type_ok), "imdb_type": title_type,
                "runtime_diff": (
                    abs(int(row.get("runtime") or 0) - _runtime_minutes(data))
                    if row.get("runtime") and _runtime_minutes(data) else ""
                ),
            })
            if clear_invalid and not dry_run:
                await pool.execute(
                    "UPDATE titles SET imdb_id=NULL, rating_imdb=NULL, votes_imdb=NULL, omdb_ratings=NULL, updated_at=NOW() "
                    "WHERE id=$1 AND media_type=$2 AND imdb_id=$3",
                    row["id"], row["media_type"], current,
                )
                await invalidate_title_caches(pool, row["media_type"], int(row["id"]), credits=True)
                counts["cleared"] += 1
            if not dry_run:
                await mark_checked(pool, row)
            continue
        counts["valid"] += 1
        if not dry_run:
            await mark_checked(pool, row)
        if counts["checked"] % 100 == 0:
            print("progress:", counts, flush=True)
    return counts, report


def write_report(path: str, rows: List[Dict[str, Any]]) -> None:
    if not path or not rows:
        return
    fields = ["id", "media_type", "title", "year", "imdb_id", "action", "similarity", "year_diff", "type_ok", "imdb_type", "runtime_diff"]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fields})
    print(f"report: {path}", flush=True)


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=3,
        server_settings={"application_name": "imdb-graphql-audit"},
    )
    try:
        async with GraphqlClient() as client:
            report: List[Dict[str, Any]] = []
            if args.mode in ("aliases", "both"):
                print("aliases:", await audit_aliases(pool, client, args.dry_run), flush=True)
            if args.mode in ("russia", "both"):
                counts, rows = await audit_rows(pool, client, "russia", args.limit, args.min_year, args.dry_run, args.clear_invalid, args.ids)
                print("russia rows:", counts, flush=True)
                report.extend(rows)
            if args.mode in ("all", "both"):
                counts, rows = await audit_rows(pool, client, "all", args.all_limit, args.min_year, args.dry_run, args.clear_invalid, args.ids)
                print("rotating rows:", counts, flush=True)
                report.extend(rows)
            if args.mode == "search":
                search_limit = args.limit if args.limit > 0 else SEARCH_LIMIT
                counts, rows = await search_missing(
                    pool, client, search_limit, args.search_min_year,
                    args.country, args.dry_run, args.ids, args.recheck_days,
                    args.exclude_country, args.min_popularity,
                )
                print("search rows:", counts, flush=True)
                write_search_report(args.report, rows)
            if args.mode != "search":
                write_report(args.report, report)
            print(
                "graphql stats:",
                {"requests": client.requests, "retries": client.retries, "failures": client.failures},
                flush=True,
            )
        return 0
    finally:
        await pool.close()


async def daemon() -> int:
    stop = install_stop_handlers()

    async def run_daily() -> None:
        try:
            await await_with_stop(run(argparse.Namespace(
                mode="all", limit=0, all_limit=DAILY_LIMIT,
                min_year=MIN_YEAR, dry_run=False, clear_invalid=True, ids=None,
                report=f"{AUDIT_REPORT_DIR}/imdb_graphql_audit_daily.csv",
            )), stop)
        finally:
            # The audit can take hours.  Fixed search clock times were
            # missed while this single daemon was busy; run the search
            # queues immediately afterwards instead.
            if not stop.is_set() and SEARCH_DAILY_LIMIT > 0:
                print("running daily Russian IMDb search", flush=True)
                await await_with_stop(run(argparse.Namespace(
                    mode="search", limit=SEARCH_DAILY_LIMIT, all_limit=0,
                    min_year=MIN_YEAR, dry_run=False, clear_invalid=False, ids=None,
                    report=f"{AUDIT_REPORT_DIR}/imdb_search_daily.csv",
                    search_min_year=SEARCH_MIN_YEAR, country=SEARCH_COUNTRY,
                    recheck_days=SEARCH_RECHECK_DAYS,
                    exclude_country="", min_popularity=0.0,
                )), stop)
            if not stop.is_set() and SEARCH_NONRU_LIMIT > 0:
                print("running daily non-Russian IMDb search", flush=True)
                await await_with_stop(run(argparse.Namespace(
                    mode="search", limit=SEARCH_NONRU_LIMIT, all_limit=0,
                    min_year=MIN_YEAR, dry_run=False, clear_invalid=False, ids=None,
                    report=f"{AUDIT_REPORT_DIR}/imdb_search_nonru_daily.csv",
                    search_min_year=SEARCH_NONRU_MIN_YEAR, country="",
                    exclude_country=SEARCH_NONRU_EXCLUDE_COUNTRY,
                    min_popularity=SEARCH_NONRU_MIN_POPULARITY,
                    recheck_days=SEARCH_RECHECK_DAYS,
                )), stop)

    async def run_weekly() -> None:
        await await_with_stop(run(argparse.Namespace(
            mode="both", limit=LIMIT, all_limit=ALL_LIMIT,
            min_year=MIN_YEAR, dry_run=False, clear_invalid=True, ids=None,
            report=f"{AUDIT_REPORT_DIR}/imdb_graphql_audit_weekly.csv",
        )), stop)

    now = datetime.now(timezone.utc)
    if DAILY_LIMIT > 0 and catch_up_due(now, DAILY_RUN_AT, TIMEZONE, None):
        print(f"IMDb GraphQL audit daily catch-up ({DAILY_RUN_AT} {TIMEZONE})", flush=True)
        try:
            await run_daily()
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
    elif catch_up_due(now, RUN_AT, TIMEZONE, None, weekday=WEEKDAY):
        print(f"IMDb GraphQL audit weekly catch-up ({RUN_AT} {TIMEZONE})", flush=True)
        try:
            await run_weekly()
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()

    while not stop.is_set():
        now = datetime.now(timezone.utc)
        events = [(next_weekday_run_at(now, RUN_AT, TIMEZONE, WEEKDAY), "weekly")]
        if DAILY_LIMIT > 0:
            events.append((next_run_at(now, DAILY_RUN_AT, TIMEZONE), "daily"))
        next_at, kind = min(events)
        print(f"next IMDb GraphQL audit: {next_at.isoformat()} ({kind}, {TIMEZONE})", flush=True)
        if await sleep_or_stop(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()), stop):
            break
        if stop.is_set():
            break
        try:
            if kind == "daily":
                await run_daily()
            else:
                await run_weekly()
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit IMDb ids through the internal IMDb GraphQL endpoint")
    parser.add_argument("--mode", choices=["aliases", "russia", "all", "both", "search"], default="both")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--all-limit", type=int, default=ALL_LIMIT)
    parser.add_argument("--min-year", type=int, default=MIN_YEAR)
    parser.add_argument("--search-min-year", type=int, default=SEARCH_MIN_YEAR)
    parser.add_argument("--country", default=SEARCH_COUNTRY)
    parser.add_argument("--exclude-country", default="")
    parser.add_argument("--min-popularity", type=float, default=0.0)
    parser.add_argument("--recheck-days", type=int, default=SEARCH_RECHECK_DAYS,
                        help="0 rechecks every missing row; default skips recently searched")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--clear-invalid", action="store_true")
    parser.add_argument("--report", default="/tmp/imdb_graphql_audit.csv")
    parser.add_argument("--ids", default="", help="Comma-separated TMDB ids for a targeted check")
    parser.add_argument("--daemon", action="store_true", help="Run weekly at IMDB_GRAPHQL_AUDIT_RUN_AT")
    args = parser.parse_args()
    args.ids = [int(value) for value in args.ids.split(",") if value.strip().isdigit()]
    if args.daemon:
        sys.exit(asyncio.run(daemon()))
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
