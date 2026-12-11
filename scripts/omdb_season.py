"""Dependency-free parsing for OMDb season responses.

The daily updater asks OMDb for a whole season at once
(``?i=tt...&Season=N``).  OMDb returns every episode of that season with an
``imdbRating`` but without vote counts.  Keeping the payload parsing here makes
the validation rules testable without asyncpg or a live database.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence

from mapping_validation import titles_match

TITLE_MATCH_THRESHOLD = 0.90


def _positive_rating(value: Any) -> Optional[float]:
    try:
        rating = float(value)
    except (TypeError, ValueError):
        return None
    return rating if 0 < rating <= 10 else None


def _season_number(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _title_matches(title_candidates: Sequence[Optional[str]], title: Any) -> bool:
    candidate = str(title or "").strip()
    if not candidate:
        return False
    return any(
        titles_match(value, candidate, TITLE_MATCH_THRESHOLD)
        for value in title_candidates
        if value
    )


def parse_omdb_season(
    payload: Any,
    *,
    season_number: int,
    title_candidates: Sequence[Optional[str]],
) -> tuple[str, Dict[int, float], Optional[str]]:
    """Return ``(status, ratings, reason)`` for an OMDb season payload.

    ``status`` is one of:

    * ``ok``         — the season matches and at least one rating was parsed;
    * ``not_found``  — OMDb returned no usable ratings for a valid season;
    * ``rejected``   — season or series title does not match the DB row.

    ``reason`` is a short machine-readable diagnostic (for example
    ``title_mismatch`` or ``season_mismatch``) and is ``None`` for ``ok``.
    Ratings are keyed by OMDb episode number.  Only positive values are
    returned, so callers can never clear an existing rating with this payload.
    """

    if not isinstance(payload, dict):
        return "rejected", {}, "invalid_payload"
    if str(payload.get("Response", "")).lower() == "false":
        return "not_found", {}, "response_false"

    response_season = _season_number(payload.get("Season"))
    if response_season is None:
        return "rejected", {}, "missing_season"
    if response_season != int(season_number):
        return "rejected", {}, "season_mismatch"
    if not _title_matches(title_candidates, payload.get("Title")):
        return "rejected", {}, "title_mismatch"

    ratings: Dict[int, float] = {}
    episodes = payload.get("Episodes")
    if not isinstance(episodes, list):
        return "not_found", {}, "missing_episodes"
    for episode in episodes:
        if not isinstance(episode, dict):
            continue
        episode_number = _season_number(episode.get("Episode"))
        if episode_number is None:
            continue
        rating = _positive_rating(episode.get("imdbRating"))
        if rating is not None:
            ratings[episode_number] = rating

    if not ratings:
        return "not_found", {}, "no_ratings"
    return "ok", ratings, None
