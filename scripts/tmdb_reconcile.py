"""Type-aware TMDB investigation for suspicious catalog ids.

TMDB movie and tv are separate namespaces.  Every title lookup in this module
therefore uses an explicit ``/{media_type}/{tmdb_id}`` path.  External-id find
and title search are only discovery steps; a result is accepted only after a
typed detail request and a strong title/year/IMDb match.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

import aiohttp

from mapping_validation import titles_match
from provider_budget import reserve as reserve_budget

MEDIA_TYPES = ("movie", "tv")
APPEND = "external_ids,alternative_titles,images,videos,credits,release_dates,content_ratings"


class BudgetExhausted(RuntimeError):
    pass


def other_type(media_type: str) -> str:
    if media_type not in MEDIA_TYPES:
        raise ValueError(f"invalid media_type: {media_type!r}")
    return "tv" if media_type == "movie" else "movie"


def title_url(base: str, media_type: str, tmdb_id: int) -> str:
    if media_type not in MEDIA_TYPES:
        raise ValueError(f"invalid media_type: {media_type!r}")
    if int(tmdb_id) <= 0:
        raise ValueError("tmdb_id must be positive")
    return f"{base.rstrip('/')}/{media_type}/{int(tmdb_id)}"


def find_url(base: str, imdb_id: str) -> str:
    value = str(imdb_id or "").strip()
    if not value:
        raise ValueError("imdb_id is required")
    return f"{base.rstrip('/')}/find/{quote(value)}?external_source=imdb_id"


def search_url(base: str, media_type: str, query: str) -> str:
    if media_type not in MEDIA_TYPES:
        raise ValueError(f"invalid media_type: {media_type!r}")
    text = str(query or "").strip()
    if not text:
        raise ValueError("query is required")
    return f"{base.rstrip('/')}/search/{media_type}?query={quote(text)}"


def _year(data: Dict[str, Any], media_type: str) -> Optional[int]:
    key = "release_date" if media_type == "movie" else "first_air_date"
    value = data.get(key)
    if not isinstance(value, str) or len(value) < 4 or not value[:4].isdigit():
        return None
    return int(value[:4])


def _titles(data: Dict[str, Any], media_type: str) -> List[str]:
    key = "title" if media_type == "movie" else "name"
    original = "original_title" if media_type == "movie" else "original_name"
    return [
        str(value) for value in (data.get(key), data.get(original)) if value
    ]


def record_matches(row: Dict[str, Any], data: Optional[Dict[str, Any]], media_type: str) -> bool:
    """Strong evidence that TMDB data belongs to this DB row."""
    if not data:
        return False
    old_imdb = str(row.get("imdb_id") or "").strip().casefold()
    tmdb_imdb = str(
        (data.get("external_ids") or {}).get("imdb_id")
        or data.get("imdb_id")
        or ""
    ).strip().casefold()
    if old_imdb and tmdb_imdb and old_imdb == tmdb_imdb:
        return True

    old_titles = [
        str(value) for value in (
            row.get("title_ru"), row.get("title_en"), row.get("original_title")
        ) if value
    ]
    new_titles = _titles(data, media_type)
    if not any(
        titles_match(old, new)
        for old in old_titles
        for new in new_titles
    ):
        return False

    old_year = row.get("year")
    new_year = _year(data, media_type)
    if old_year and new_year and abs(int(old_year) - new_year) > 1:
        return False
    return True


@dataclass
class Candidate:
    media_type: str
    tmdb_id: int
    data: Dict[str, Any]


@dataclass
class Decision:
    action: str
    reason: str
    target_media_type: str = ""
    target_id: int = 0
    evidence: Dict[str, Any] = field(default_factory=dict)


def _dedupe(candidates: Sequence[Candidate]) -> List[Candidate]:
    seen = set()
    result = []
    for candidate in candidates:
        key = (candidate.media_type, candidate.tmdb_id)
        if key not in seen:
            seen.add(key)
            result.append(candidate)
    return result


def decide(
    row: Dict[str, Any],
    current: Optional[Dict[str, Any]],
    other: Optional[Dict[str, Any]],
    find_candidates: Sequence[Candidate],
    search_candidates: Sequence[Candidate],
) -> Decision:
    """Choose an action after all investigation evidence is collected.

    No action deletes a row.  ``correct_id`` is a report-only result because a
    primary-key change can break children and external links.
    """
    media_type = str(row["media_type"])
    if record_matches(row, current, media_type):
        return Decision(
            "keep", "current_matches", media_type, int(row["id"]),
            {"current": True},
        )

    if record_matches(row, other, other_type(media_type)):
        return Decision(
            "move_type", "other_type_matches", other_type(media_type),
            int(row["id"]), {"other": True},
        )

    matched = []
    for candidate in _dedupe([*find_candidates, *search_candidates]):
        if record_matches(row, candidate.data, candidate.media_type):
            matched.append(candidate)
    matched = _dedupe(matched)
    if len(matched) == 1:
        candidate = matched[0]
        if candidate.media_type == media_type and candidate.tmdb_id == int(row["id"]):
            return Decision("keep", "discovered_same_id", media_type, candidate.tmdb_id)
        return Decision(
            "correct_id", "unique_discovered_id",
            candidate.media_type, candidate.tmdb_id,
            {"matched": len(matched)},
        )
    if len(matched) > 1:
        return Decision(
            "ambiguous", "multiple_candidates", "", 0,
            {"matched": len(matched)},
        )
    if other is not None:
        return Decision("namespace_conflict", "other_type_differs", "", 0)
    return Decision("unresolved", "no_evidence", "", 0)


class TmdbClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        base: str,
        budget_pool,
        provider: str = "tmdb_reconcile",
        budget_limit: int = 1000,
        proxy: Optional[str] = None,
    ) -> None:
        self.session = session
        self.api_key = api_key
        self.base = base.rstrip("/")
        self.budget_pool = budget_pool
        self.provider = provider
        self.budget_limit = budget_limit
        self.proxy = proxy
        self.requests = 0
        self.update_requests = 0
        self.investigation_requests = 0

    async def _reserve(self, phase: str) -> None:
        reservation = await reserve_budget(
            self.budget_pool, self.provider, phase, self.budget_limit
        )
        if not reservation.allowed:
            raise BudgetExhausted(
                f"{self.provider}: budget exhausted ({reservation.used}/{reservation.total})"
            )
        self.requests += 1
        if phase == "investigation":
            self.investigation_requests += 1
        else:
            self.update_requests += 1

    async def _get(self, url: str, phase: str, params: Optional[Dict[str, Any]] = None) -> Optional[dict]:
        await self._reserve(phase)
        merged = {"api_key": self.api_key, **(params or {})}
        async with self.session.get(
            url, params=merged, proxy=self.proxy, timeout=20
        ) as response:
            if response.status == 404:
                return None
            if response.status in (401, 403):
                raise RuntimeError(f"TMDB rejected the request: HTTP {response.status}")
            if response.status != 200:
                raise RuntimeError(f"TMDB HTTP {response.status}")
            data = await response.json(content_type=None)
            return data if isinstance(data, dict) else None

    async def title(
        self, media_type: str, tmdb_id: int, language: str = "ru-RU",
        phase: str = "update",
    ) -> Optional[dict]:
        return await self._get(
            title_url(self.base, media_type, tmdb_id),
            phase,
            {"language": language, "append_to_response": APPEND},
        )

    async def find_imdb(self, imdb_id: str) -> Optional[dict]:
        return await self._get(find_url(self.base, imdb_id), "investigation")

    async def search(self, media_type: str, query: str, year: Optional[int] = None) -> List[dict]:
        params = {"language": "ru-RU"}
        if year:
            params["year"] = int(year)
        data = await self._get(
            search_url(self.base, media_type, query), "investigation", params
        )
        results = (data or {}).get("results")
        return [item for item in results or [] if isinstance(item, dict)]

    async def discover_by_imdb(self, imdb_id: str) -> List[Candidate]:
        data = await self.find_imdb(imdb_id)
        if not data:
            return []
        candidates: List[Candidate] = []
        for media_type in MEDIA_TYPES:
            for item in data.get(f"{media_type}_results") or []:
                tmdb_id = item.get("id")
                if not isinstance(tmdb_id, int) or tmdb_id <= 0:
                    continue
                details = await self.title(media_type, tmdb_id, phase="investigation")
                if details:
                    candidates.append(Candidate(media_type, tmdb_id, details))
        return candidates

    async def search_titles(self, row: Dict[str, Any], media_type: str) -> List[Candidate]:
        candidates: List[Candidate] = []
        for query in (
            row.get("original_title"), row.get("title_ru"), row.get("title_en"),
        ):
            text = str(query or "").strip()
            if len(text) < 2:
                continue
            for item in await self.search(media_type, text, row.get("year")):
                tmdb_id = item.get("id")
                if not isinstance(tmdb_id, int) or tmdb_id <= 0:
                    continue
                details = await self.title(media_type, tmdb_id, phase="investigation")
                if details:
                    candidates.append(Candidate(media_type, tmdb_id, details))
            if candidates:
                break
        return candidates
