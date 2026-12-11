#!/usr/bin/env python3
"""Audit and repair Shikimori / MyAnimeList ids for anime titles.

Stored anime ids were originally found by a title search and never revalidated.
This worker treats Kodik and Fribb/AniBridge as candidate sources only: every
candidate is checked against Shikimori (title, year, kind and myanimelist_id)
before it is written.  A candidate from Kodik is never trusted on its own.

The default mode is a dry run.  Pass ``--apply`` to write corrections.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import difflib
import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_weekday_run_at  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
SHIKIMORI_API_BASE = os.environ["SHIKIMORI_API_BASE"].rstrip("/")
MAL_API_BASE = os.environ["MAL_API_BASE"].rstrip("/")
MAL_CLIENT_ID = (os.environ["MAL_CLIENT_ID"] or "").strip()
DEFAULT_LIMIT = max(1, int(os.environ["ANIME_ID_AUDIT_LIMIT"]))
RECHECK_DAYS = max(1, int(os.environ["ANIME_ID_AUDIT_RECHECK_DAYS"]))
RUN_AT = os.environ["ANIME_ID_AUDIT_RUN_AT"]
TIMEZONE = os.environ["ANIME_ID_AUDIT_TIMEZONE"]
WEEKDAY = int(os.environ["ANIME_ID_AUDIT_WEEKDAY"])  # Sunday
REQUEST_DELAY = max(0.0, float(os.environ["ANIME_ID_AUDIT_REQUEST_DELAY"]))
REPORT_PATH = os.environ["ANIME_ID_AUDIT_REPORT"]
KODIK_JSON = os.environ["ANIME_ID_AUDIT_KODIK_JSON"]

TARGETS_SQL = """
SELECT i.id, i.media_type, i.kp_id, i.imdb_id, i.shikimori_id, i.myanimelist_id,
       i.title_ru, i.title_en, i.original_title, i.year, i.popularity,
       i.rating_shikimori, i.rating_mal, i.anime_genres_ru, i.anime_studios,
       i.shikimori_status, i.myanimelist_status, i.anime_id_checked_at,
       array_agg(DISTINCT m.mal_id) FILTER (WHERE m.mal_id IS NOT NULL) AS mapped_mal_ids
FROM titles i
LEFT JOIN anime_mappings m ON m.tmdb_id=i.id AND m.media_type=i.media_type
WHERE (
        i.shikimori_id IS NOT NULL
        OR i.myanimelist_id IS NOT NULL
        OR (
            'JP' = ANY(i.country_codes)
            AND (i.genres_ru ILIKE '%аниме%' OR i.genres_ru ILIKE '%мульт%')
        )
      )
  AND (
        $4::boolean
        OR i.anime_id_checked_at IS NULL
        OR i.anime_id_checked_at < NOW() - make_interval(days => $1::int)
      )
  AND ($3::int[] IS NULL OR i.id = ANY($3::int[]))
GROUP BY i.id, i.media_type, i.kp_id, i.imdb_id, i.shikimori_id, i.myanimelist_id,
         i.title_ru, i.title_en, i.original_title, i.year, i.popularity,
         i.rating_shikimori, i.rating_mal, i.anime_genres_ru, i.anime_studios,
         i.shikimori_status, i.myanimelist_status, i.anime_id_checked_at
ORDER BY i.anime_id_checked_at ASC NULLS FIRST, i.popularity DESC NULLS LAST, i.id
LIMIT $2
"""

UPDATE_SQL = """
UPDATE titles SET
    shikimori_id=$2,
    myanimelist_id=COALESCE($3, myanimelist_id),
    rating_shikimori=COALESCE($4, rating_shikimori),
    rating_mal=COALESCE($5, rating_mal),
    anime_genres_ru=CASE WHEN NULLIF($6, '') IS NULL THEN anime_genres_ru ELSE $6 END,
    anime_studios=CASE WHEN NULLIF($7, '') IS NULL THEN anime_studios ELSE $7 END,
    shikimori_status='done',
    myanimelist_status=CASE
        WHEN $3 IS NOT NULL OR myanimelist_id IS NOT NULL THEN 'done'
        ELSE myanimelist_status
    END,
    anime_rating_checked_at=CASE
        WHEN $4 IS NOT NULL OR $5 IS NOT NULL THEN NOW()
        ELSE anime_rating_checked_at
    END,
    anime_id_checked_at=NOW()
WHERE id=$1 AND media_type=$8
"""

CLEAR_SQL = """
UPDATE titles SET
    shikimori_id=NULL,
    shikimori_status='failed',
    anime_id_checked_at=NOW()
WHERE id=$1 AND media_type=$2 AND shikimori_id=$3
"""

MARK_CHECKED_SQL = """
UPDATE titles SET anime_id_checked_at=NOW()
WHERE id=$1 AND media_type=$2
"""

KEEP_SQL = """
UPDATE titles SET
    myanimelist_id=COALESCE($2, myanimelist_id),
    anime_id_checked_at=NOW(),
    shikimori_status=CASE
        WHEN shikimori_id IS NOT NULL THEN 'done'
        ELSE shikimori_status
    END,
    myanimelist_status=CASE
        WHEN COALESCE($2, myanimelist_id) IS NOT NULL THEN 'done'
        ELSE myanimelist_status
    END
WHERE id=$1 AND media_type=$3
"""

CACHE_SQL = "DELETE FROM api_response_cache WHERE cache_key LIKE $1"


def normalize_title(value: Optional[str]) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value).lower().replace("ё", "е")
    text = re.sub(r"[^0-9a-zа-я\u3040-\u30ff\u3400-\u9fff]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def title_similarity(left: Optional[str], right: Optional[str]) -> float:
    a, b = normalize_title(left), normalize_title(right)
    if not a or not b:
        return 0.0
    score = difflib.SequenceMatcher(None, a, b).ratio()
    if len(a) >= 5 and len(b) >= 5 and (a in b or b in a):
        score = max(score, 0.92)
    return score


def local_titles(row: Dict[str, Any]) -> List[str]:
    values: List[str] = []
    for key in ("title_ru", "title_en", "original_title"):
        value = row.get(key)
        if not value:
            continue
        values.append(value)
        for separator in (":", " - ", " — "):
            if separator in value:
                values.append(value.split(separator, 1)[0])
    return list(dict.fromkeys(values))


def details_titles(details: Dict[str, Any]) -> List[str]:
    values: List[str] = []
    for key in ("name", "russian"):
        value = details.get(key)
        if value:
            values.append(value)
    for key in ("english", "japanese", "synonyms"):
        value = details.get(key)
        if isinstance(value, list):
            values.extend(item for item in value if item)
    return list(dict.fromkeys(values))


def best_title_score(row: Dict[str, Any], details: Dict[str, Any]) -> float:
    titles = local_titles(row)
    candidates = details_titles(details)
    return max(
        (title_similarity(left, right) for left in titles for right in candidates),
        default=0.0,
    )


def year_from_date(value: Optional[str]) -> Optional[int]:
    if not value or len(value) < 4:
        return None
    try:
        return int(value[:4])
    except (TypeError, ValueError):
        return None


def year_diff(row: Dict[str, Any], details: Dict[str, Any]) -> Optional[int]:
    local_year = row.get("year")
    candidate_year = year_from_date(details.get("aired_on"))
    if not local_year or not candidate_year:
        return None
    try:
        return abs(int(local_year) - int(candidate_year))
    except (TypeError, ValueError):
        return None


def kind_rank(media_type: str, kind: Optional[str]) -> int:
    """Return 2 for an exact kind, 1 for an acceptable variant, 0 otherwise.

    TMDB stores many OVAs/ONAs as ``tv`` and many TV specials as ``movie``.
    A different but compatible kind is therefore allowed, but it never beats
    an exact match with the same title.
    """
    if not kind:
        return 1
    if media_type == "tv":
        if kind == "tv":
            return 2
        return 1 if kind in ("tv_special", "ova", "ona", "special") else 0
    if kind == "movie":
        return 2
    return 1 if kind in ("ova", "ona", "special", "tv_special") else 0


def kind_matches(media_type: str, kind: Optional[str]) -> bool:
    return kind_rank(media_type, kind) > 0


SPINOFF_MARKERS = ("mini anime", "mini", "specials", "special", "recap")


def spinoff_mismatch(row: Dict[str, Any], details: Dict[str, Any]) -> bool:
    """Reject a special/mini entry when the local title is the main series."""
    local = " ".join(
        value.lower()
        for value in (row.get("title_ru"), row.get("title_en"), row.get("original_title"))
        if value
    )
    candidate = " ".join(value.lower() for value in details_titles(details))
    local_marked = any(marker in local for marker in SPINOFF_MARKERS)
    candidate_marked = any(marker in candidate for marker in SPINOFF_MARKERS)
    return candidate_marked and not local_marked


def part_conflict(row: Dict[str, Any], details: Dict[str, Any]) -> bool:
    pattern = re.compile(r"(?:part|часть|chapter|глава)\s*(\d+)", re.IGNORECASE)

    def numbers(*values: Optional[str]) -> set[int]:
        found: set[int] = set()
        for value in values:
            if value:
                found.update(int(match) for match in pattern.findall(value))
        return found

    local = numbers(row.get("title_ru"), row.get("title_en"), row.get("original_title"))
    candidate = numbers(
        details.get("name"),
        details.get("russian"),
        *[item for item in details.get("english") or [] if item],
        *[item for item in details.get("synonyms") or [] if item],
    )
    return bool(local and candidate and local.isdisjoint(candidate))


@dataclass
class Candidate:
    id: int
    source: str
    details: Dict[str, Any]
    title_score: float
    year_diff: Optional[int]
    kind_ok: bool
    kind_rank: int
    part_ok: bool
    spinoff_ok: bool
    anchor: bool
    mal_match: bool

    @property
    def valid(self) -> bool:
        return (
            self.kind_ok
            and self.part_ok
            and self.spinoff_ok
            and (self.year_diff is None or self.year_diff <= 1)
        )

    @property
    def confidence(self) -> str:
        if not self.valid:
            return "low"
        if self.title_score >= 0.8:
            return "high"
        if self.anchor and self.title_score >= 0.5:
            return "high"
        if self.title_score >= 0.6:
            return "medium"
        if self.anchor:
            return "medium"
        return "low"


SOURCE_PRIORITY = {"current": 0, "search": 1, "mapping": 2, "kodik": 3, "mal": 3}
CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def rank(candidate: Candidate) -> Tuple[int, float, int, int]:
    return (
        CONFIDENCE_RANK[candidate.confidence],
        candidate.title_score,
        1 if candidate.mal_match else 0,
        SOURCE_PRIORITY.get(candidate.source, 0),
    )


def choose_candidate(
    candidates: Sequence[Candidate],
) -> Tuple[Optional[Candidate], str]:
    """Return the chosen candidate and an action label.

    The current id is sticky: it is replaced only by a clearly better,
    validated candidate.  Kodik is one candidate source among several.
    """
    current = next((item for item in candidates if item.source == "current"), None)
    alternatives = [item for item in candidates if item.source != "current"]
    alternatives.sort(key=rank, reverse=True)
    best = alternatives[0] if alternatives else None

    # Search hits are the weakest source.  Require an exact year, a strong
    # title and an exact kind before applying one.
    if best and best.source == "search":
        if best.year_diff != 0 or best.title_score < 0.95 or best.kind_rank < 2:
            return current, "review"

    if current and current.confidence in ("high", "medium"):
        if best and best.confidence == "high" and best.id != current.id:
            exact_better = (
                best.title_score >= 0.98
                and current.title_score < 0.98
                and best.year_diff in (0, 1)
            )
            kind_better = (
                best.kind_rank > current.kind_rank
                and best.title_score >= current.title_score - 0.05
                and best.year_diff in (0, 1)
            )
            title_better = best.title_score >= current.title_score + 0.15
            if exact_better or kind_better or title_better:
                return best, "replace"
        return current, "keep"

    if best and best.confidence in ("high", "medium"):
        if best.id == (current.id if current else None):
            return best, "keep"
        # A medium candidate is only accepted with a real title match.  An
        # external-id anchor alone is not enough: Kodik ids can be stale too.
        if best.confidence == "medium" and best.title_score < 0.5:
            return current, "review"
        if best.confidence == "medium" and not best.anchor and best.title_score < 0.75:
            return current, "review"
        # Two equally good candidates are ambiguous.
        if len(alternatives) > 1:
            second = alternatives[1]
            if (
                second.confidence == best.confidence
                and abs(second.title_score - best.title_score) < 0.05
                and second.year_diff == best.year_diff
                and second.mal_match == best.mal_match
                and second.anchor == best.anchor
            ):
                return current, "review"
        return best, "fill" if current is None else "replace"

    if current and current.confidence == "low":
        return current, "review"
    return None, "none"


class ShikimoriClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.cache: Dict[int, Optional[Dict[str, Any]]] = {}
        self.search_cache: Dict[str, List[Dict[str, Any]]] = {}
        self.missing: set[int] = set()
        self.failed: set[int] = set()
        self._last_request = 0.0

    async def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < REQUEST_DELAY:
            await asyncio.sleep(REQUEST_DELAY - elapsed)
        self._last_request = time.monotonic()

    async def get(self, anime_id: int) -> Optional[Dict[str, Any]]:
        if anime_id in self.cache:
            return self.cache[anime_id]
        for attempt in range(3):
            await self._throttle()
            try:
                async with self.session.get(
                    f"{SHIKIMORI_API_BASE}/api/animes/{anime_id}",
                    headers={"User-Agent": "MovieDBAnimeIdAudit/1.0"},
                    timeout=25,
                ) as response:
                    if response.status == 404:
                        self.missing.add(anime_id)
                        self.cache[anime_id] = None
                        return None
                    if response.status == 429:
                        await asyncio.sleep(5 * (attempt + 1))
                        continue
                    if response.status != 200:
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    data = await response.json(content_type=None)
                    result = data if isinstance(data, dict) else None
                    if result:
                        self.cache[anime_id] = result
                        return result
                    break
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(2 * (attempt + 1))
        # Do not cache a transient failure as a missing id.
        self.failed.add(anime_id)
        return None

    async def search(self, query: str) -> List[Dict[str, Any]]:
        key = query.strip().lower()
        if not key:
            return []
        if key in self.search_cache:
            return self.search_cache[key]
        await self._throttle()
        try:
            async with self.session.get(
                f"{SHIKIMORI_API_BASE}/api/animes",
                params={"search": query, "limit": 10},
                headers={"User-Agent": "MovieDBAnimeIdAudit/1.0"},
                timeout=25,
            ) as response:
                if response.status != 200:
                    self.search_cache[key] = []
                    return []
                data = await response.json(content_type=None)
                result = data if isinstance(data, list) else []
        except (aiohttp.ClientError, asyncio.TimeoutError):
            result = []
        self.search_cache[key] = result
        return result


class MalClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.cache: Dict[int, Optional[Dict[str, Any]]] = {}
        self._last_request = 0.0

    async def get(self, anime_id: int) -> Optional[Dict[str, Any]]:
        if not MAL_CLIENT_ID:
            return None
        if anime_id in self.cache:
            return self.cache[anime_id]
        for attempt in range(3):
            await self._throttle()
            try:
                async with self.session.get(
                    f"{MAL_API_BASE}/v2/anime/{anime_id}",
                    params={
                        "fields": "id,title,alternative_titles,start_date,media_type,mean,genres,studios"
                    },
                    headers={
                        "User-Agent": "MovieDBAnimeIdAudit/1.0",
                        "X-MAL-CLIENT-ID": MAL_CLIENT_ID,
                    },
                    timeout=25,
                ) as response:
                    if response.status == 404:
                        self.cache[anime_id] = None
                        return None
                    if response.status == 429:
                        await asyncio.sleep(5 * (attempt + 1))
                        continue
                    if response.status != 200:
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    data = await response.json(content_type=None)
                    result = data if isinstance(data, dict) else None
                    self.cache[anime_id] = result
                    return result
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(2 * (attempt + 1))
        return None

    async def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < 0.5:
            await asyncio.sleep(0.5 - elapsed)
        self._last_request = time.monotonic()


def load_kodik(path: str) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, List[Dict[str, Any]]]]:
    if not path or not os.path.exists(path):
        return {}, {}
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    records = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(records, list):
        return {}, {}
    by_kp: Dict[str, List[Dict[str, Any]]] = {}
    by_imdb: Dict[str, List[Dict[str, Any]]] = {}
    for item in records:
        if not isinstance(item, dict) or not item.get("shiki"):
            continue
        kp = str(item.get("kp") or "").strip()
        imdb = str(item.get("imdb") or "").strip().lower()
        if kp:
            by_kp.setdefault(kp, []).append(item)
        if imdb:
            by_imdb.setdefault(imdb, []).append(item)
    return by_kp, by_imdb


def prefilter_kodik(
    row: Dict[str, Any],
    by_kp: Dict[str, List[Dict[str, Any]]],
    by_imdb: Dict[str, List[Dict[str, Any]]],
    limit: int = 6,
) -> List[Dict[str, Any]]:
    records: Dict[str, Dict[str, Any]] = {}
    for key, index in (
        (str(row.get("kp_id") or ""), by_kp),
        (str(row.get("imdb_id") or "").lower(), by_imdb),
    ):
        if not key:
            continue
        for item in index.get(key, []):
            records.setdefault(str(item["shiki"]), item)

    def score(item: Dict[str, Any]) -> Tuple[float, int]:
        left_titles = local_titles(row)
        right_titles = [value for value in (item.get("title"), item.get("title_orig")) if value]
        title = max(
            (title_similarity(left, right) for left in left_titles for right in right_titles),
            default=0.0,
        )
        years = []
        for value in (row.get("year"), item.get("year"), item.get("material_year")):
            try:
                years.append(int(value))
            except (TypeError, ValueError):
                pass
        spread = (max(years) - min(years)) if len(years) >= 2 else 99
        return title, -spread

    return sorted(records.values(), key=score, reverse=True)[:limit]


def candidate_sources(
    row: Dict[str, Any],
    kodik_by_kp: Dict[str, List[Dict[str, Any]]],
    kodik_by_imdb: Dict[str, List[Dict[str, Any]]],
    *,
    official_only: bool = False,
) -> Dict[int, set[str]]:
    sources: Dict[int, set[str]] = {}
    if row.get("shikimori_id"):
        sources.setdefault(int(row["shikimori_id"]), set()).add("current")
    if row.get("myanimelist_id"):
        sources.setdefault(int(row["myanimelist_id"]), set()).add("mal")
    if official_only:
        return sources
    for value in row.get("mapped_mal_ids") or []:
        try:
            sources.setdefault(int(value), set()).add("mapping")
        except (TypeError, ValueError):
            continue
    for item in prefilter_kodik(row, kodik_by_kp, kodik_by_imdb):
        try:
            sources.setdefault(int(item["shiki"]), set()).add("kodik")
        except (TypeError, ValueError):
            continue
    return sources


async def evaluate_candidates(
    row: Dict[str, Any],
    sources: Dict[int, set[str]],
    shikimori: ShikimoriClient,
    *,
    thorough: bool,
) -> List[Candidate]:
    candidates: List[Candidate] = []
    current = next(
        (anime_id for anime_id, labels in sources.items() if "current" in labels),
        None,
    )
    for anime_id, labels in sources.items():
        details = await shikimori.get(anime_id)
        if not details:
            continue
        source = "current" if "current" in labels else sorted(labels)[0]
        anchor = bool(
            (row.get("myanimelist_id") and details.get("myanimelist_id") == int(row["myanimelist_id"]))
            or "kodik" in labels
        )
        media_type = str(row.get("media_type") or "")
        mal_match = bool(
            row.get("myanimelist_id")
            and details.get("myanimelist_id") == int(row["myanimelist_id"])
        )
        candidates.append(
            Candidate(
                id=anime_id,
                source=source,
                details=details,
                title_score=best_title_score(row, details),
                year_diff=year_diff(row, details),
                kind_ok=kind_matches(media_type, details.get("kind")),
                kind_rank=kind_rank(media_type, details.get("kind")),
                part_ok=not part_conflict(row, details),
                spinoff_ok=not spinoff_mismatch(row, details),
                anchor=anchor,
                mal_match=mal_match,
            )
        )
        if source == "current" and not thorough:
            current_candidate = candidates[-1]
            if current_candidate.confidence == "high" and current_candidate.title_score >= 0.85:
                return candidates
    return candidates


async def search_candidates(
    row: Dict[str, Any],
    shikimori: ShikimoriClient,
    existing: Dict[int, set[str]],
) -> Dict[int, set[str]]:
    queries = [
        value
        for value in (
            row.get("title_ru"),
            row.get("title_en"),
            row.get("original_title"),
        )
        if value and len(value.strip()) >= 2
    ]
    for query in list(dict.fromkeys(queries))[:3]:
        results = await shikimori.search(query)
        for item in results[:6]:
            try:
                anime_id = int(item["id"])
            except (KeyError, TypeError, ValueError):
                continue
            existing.setdefault(anime_id, set()).add("search")
    return existing


def numeric_rating(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= 10 else None


def details_genres(details: Dict[str, Any]) -> str:
    return ", ".join(
        genre.get("russian") or genre.get("name") or ""
        for genre in details.get("genres") or []
        if genre.get("russian") or genre.get("name")
    )


def details_studios(details: Dict[str, Any]) -> str:
    return ", ".join(
        studio.get("name") or ""
        for studio in details.get("studios") or []
        if studio.get("name")
    )


def report_row(
    row: Dict[str, Any],
    chosen: Optional[Candidate],
    action: str,
    old_shikimori: Optional[int],
    old_mal: Optional[int],
) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "media_type": row["media_type"],
        "title_ru": row.get("title_ru") or "",
        "title_en": row.get("title_en") or "",
        "year": row.get("year") or "",
        "old_shikimori": old_shikimori or "",
        "new_shikimori": chosen.id if chosen else "",
        "old_mal": old_mal or "",
        "new_mal": (chosen.details.get("myanimelist_id") if chosen else "") or "",
        "source": chosen.source if chosen else "",
        "title_score": round(chosen.title_score, 3) if chosen else "",
        "year_diff": chosen.year_diff if chosen else "",
        "confidence": chosen.confidence if chosen else "",
        "action": action,
    }


def write_report(path: str, rows: Iterable[Dict[str, Any]]) -> None:
    fields = [
        "id", "media_type", "title_ru", "title_en", "year",
        "old_shikimori", "new_shikimori", "old_mal", "new_mal",
        "source", "title_score", "year_diff", "confidence", "action",
    ]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


async def run(args: argparse.Namespace) -> int:
    if args.official_only:
        kodik_by_kp, kodik_by_imdb = {}, {}
    else:
        kodik_by_kp, kodik_by_imdb = load_kodik(args.kodik_json or KODIK_JSON)
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "anime-id-audit"},
    )
    report: List[Dict[str, Any]] = []
    stats = {
        "rows": 0, "keep": 0, "replace": 0, "fill": 0,
        "review": 0, "none": 0, "clear": 0, "errors": 0, "applied": 0, "cleared": 0,
    }
    try:
        ids = [int(value) for value in args.ids.split(",") if value.strip()] if args.ids else None
        rows = [dict(row) for row in await pool.fetch(
            TARGETS_SQL, RECHECK_DAYS, args.limit, ids, bool(args.force),
        )]
        stats["rows"] = len(rows)
        print(f"targets: {len(rows)}", flush=True)
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            shikimori = ShikimoriClient(session)
            mal = MalClient(session)
            for position, row in enumerate(rows, 1):
                old_shikimori = int(row["shikimori_id"]) if row.get("shikimori_id") else None
                old_mal = int(row["myanimelist_id"]) if row.get("myanimelist_id") else None
                sources = candidate_sources(
                    row, kodik_by_kp, kodik_by_imdb, official_only=args.official_only,
                )
                candidates = await evaluate_candidates(
                    row, sources, shikimori, thorough=args.thorough,
                )
                if old_shikimori and old_shikimori in shikimori.failed:
                    stats["errors"] += 1
                    report.append(report_row(row, None, "error", old_shikimori, old_mal))
                    if position % 100 == 0:
                        print(f"progress {position}/{len(rows)}: {stats}", flush=True)
                    continue
                chosen, action = choose_candidate(candidates)

                has_external_match = any(
                    item.confidence in ("high", "medium") and item.source != "current"
                    for item in candidates
                )
                if action in ("none", "review") and not has_external_match:
                    sources = await search_candidates(row, shikimori, sources)
                    candidates = await evaluate_candidates(
                        row, sources, shikimori, thorough=True,
                    )
                    chosen, action = choose_candidate(candidates)
                if (
                    old_shikimori
                    and old_shikimori in shikimori.missing
                    and (chosen is None or chosen.id != old_shikimori)
                ):
                    if chosen is None:
                        action = "clear"

                if action == "keep" and chosen and chosen.id == old_shikimori:
                    stats["keep"] += 1
                elif action == "replace":
                    stats["replace"] += 1
                elif action == "fill":
                    stats["fill"] += 1
                elif action == "review":
                    stats["review"] += 1
                elif action == "clear":
                    stats["clear"] += 1
                else:
                    stats["none"] += 1

                report.append(report_row(row, chosen, action, old_shikimori, old_mal))

                if not args.apply:
                    if position % 100 == 0:
                        print(f"progress {position}/{len(rows)}: {stats}", flush=True)
                    continue

                if action in ("replace", "fill") and chosen:
                    mal_details = None
                    mal_id = chosen.details.get("myanimelist_id")
                    if mal_id and (mal_id != old_mal or chosen.id != old_shikimori):
                        mal_details = await mal.get(int(mal_id))
                    await pool.execute(
                        UPDATE_SQL,
                        row["id"],
                        chosen.id,
                        int(mal_id) if mal_id else None,
                        numeric_rating(chosen.details.get("score")),
                        numeric_rating(mal_details.get("mean")) if mal_details else None,
                        details_genres(chosen.details),
                        details_studios(chosen.details),
                        row["media_type"],
                    )
                    await pool.execute(
                        CACHE_SQL,
                        f"title:{row['media_type']}:{row['id']}:%",
                    )
                    stats["applied"] += 1
                elif action == "clear" and old_shikimori:
                    await pool.execute(
                        CLEAR_SQL, row["id"], row["media_type"], old_shikimori,
                    )
                    await pool.execute(
                        CACHE_SQL,
                        f"title:{row['media_type']}:{row['id']}:%",
                    )
                    stats["cleared"] += 1
                elif action == "keep":
                    chosen_mal = None
                    if chosen and chosen.details.get("myanimelist_id"):
                        try:
                            chosen_mal = int(chosen.details["myanimelist_id"])
                        except (TypeError, ValueError):
                            chosen_mal = None
                    await pool.execute(
                        KEEP_SQL, row["id"], chosen_mal, row["media_type"],
                    )
                elif action in ("review", "none"):
                    await pool.execute(MARK_CHECKED_SQL, row["id"], row["media_type"])

                if position % 100 == 0:
                    print(f"progress {position}/{len(rows)}: {stats}", flush=True)

        if args.report:
            write_report(args.report, report)
            print(f"report: {args.report}", flush=True)
        print("result: " + json.dumps(stats, ensure_ascii=False), flush=True)
        return 0
    finally:
        await pool.close()


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_weekday_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE, WEEKDAY)
        print(
            f"next anime id audit: {next_at.isoformat()} "
            f"({RUN_AT} {TIMEZONE}, weekday={WEEKDAY})",
            flush=True,
        )
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"Anime id audit failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--ids", default="", help="comma-separated TMDB ids for a manual audit")
    parser.add_argument("--force", action="store_true", help="ignore anime_id_checked_at for manual audits")
    parser.add_argument("--official-only", action="store_true", help="do not use Kodik or anime_mappings as candidate sources")
    parser.add_argument("--apply", action="store_true", help="write corrections")
    parser.add_argument("--thorough", action="store_true", help="check alternatives even for strong current ids")
    parser.add_argument("--kodik-json", default="", help="optional compact Kodik anime mapping")
    parser.add_argument("--report", default=REPORT_PATH)
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
