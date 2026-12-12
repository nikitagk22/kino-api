"""Validation helpers for external title-ID mappings.

A secondary provider (Alloha/Apbugall) can return a Kinopoisk ID for
the wrong namespace (movie vs TV) or even for a different title.  A mapping
must therefore be confirmed by at least one independent anchor before it is
written to ``titles.kp_id``:

* IMDb matches and the KP content type matches ``media_type``; or
* year and title match and the KP content type matches ``media_type``.

The helpers are deliberately dependency-free so both standalone crawler
scripts can import them without pulling in aiohttp/asyncpg.
"""

from __future__ import annotations

import math
import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Optional

# Kinopoisk Unofficial API content types.
KP_MOVIE_TYPES = {"FILM", "VIDEO", "TV_MOVIE", "TV_SPECIAL"}
KP_TV_TYPES = {"TV_SERIES", "MINI_SERIES", "TV_SHOW"}


def normalize_title(value: Optional[str]) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def titles_match(left: Optional[str], right: Optional[str], threshold: float = 0.86) -> bool:
    first = normalize_title(left)
    second = normalize_title(right)
    if not first or not second:
        return False
    if first == second:
        return True
    return SequenceMatcher(None, first, second).ratio() >= threshold


def title_similarity(left: Optional[str], right: Optional[str]) -> float:
    first = normalize_title(left)
    second = normalize_title(right)
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    return SequenceMatcher(None, first, second).ratio()


# IMDb stores most Russian titles as a Latin transliteration while TMDB keeps
# the Cyrillic title.  A plain SequenceMatcher therefore scores a correct pair
# like "Про это самое" / "Pro eto samoe" close to zero.  The table is used only
# by the search fallback; the existing title_similarity contract is unchanged.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "і": "i", "ї": "yi", "є": "ye", "ґ": "g",
}


def transliterate_ru(value: Optional[str]) -> str:
    """Transliterate Cyrillic characters to the Latin form used by IMDb.

    Latin text is returned unchanged, so the helper is safe for mixed titles.
    """
    if not value:
        return ""
    result = []
    for char in str(value):
        replacement = _TRANSLIT.get(char.lower())
        if replacement is None:
            result.append(char)
        elif char.isupper() and replacement:
            result.append(replacement[0].upper() + replacement[1:])
        else:
            result.append(replacement)
    return "".join(result)


def title_similarity_translit(left: Optional[str], right: Optional[str]) -> float:
    """Title similarity that also compares Cyrillic against IMDb Latin titles."""
    direct = title_similarity(left, right)
    if direct >= 1.0:
        return direct
    return max(
        direct,
        title_similarity(transliterate_ru(left), transliterate_ru(right)),
        title_similarity(transliterate_ru(left), right),
        title_similarity(left, transliterate_ru(right)),
    )


def kp_type_matches(media_type: str, kp_type: Optional[str]) -> bool:
    if not kp_type:
        return True
    value = str(kp_type).upper()
    if media_type == "movie":
        return value in KP_MOVIE_TYPES
    if media_type == "tv":
        return value in KP_TV_TYPES
    return True


def _title_set(row: Any) -> set[str]:
    if not isinstance(row, dict):
        return set()
    values = {
        normalize_title(row.get(key))
        for key in ("title_ru", "title_en", "original_title")
    }
    return {value for value in values if value}


def kp_owner_action(
    row: Any,
    owner: Any,
    year_tolerance: int = 1,
) -> str:
    """Classify who already owns a candidate Kinopoisk id.

    Returns ``free`` when nobody owns it, ``duplicate_kp`` when the owner is
    an Apbugall technical row (negative id) for the same title, and
    ``id_taken`` for any other owner.  A duplicate can be merged safely; an
    arbitrary owner must never be overwritten.
    """
    if not isinstance(owner, dict) or not owner:
        return "free"
    if not isinstance(row, dict):
        return "id_taken"
    if (
        str(owner.get("id")) == str(row.get("id"))
        and str(owner.get("media_type")) == str(row.get("media_type"))
    ):
        return "free"
    try:
        owner_id = int(owner.get("id"))
    except (TypeError, ValueError):
        return "id_taken"
    if owner_id >= 0:
        return "id_taken"
    if str(owner.get("media_type")) != str(row.get("media_type")):
        return "id_taken"

    try:
        row_year = int(row.get("year")) if row.get("year") is not None else None
        owner_year = int(owner.get("year")) if owner.get("year") is not None else None
    except (TypeError, ValueError):
        row_year = owner_year = None
    if row_year is not None and owner_year is not None:
        if abs(row_year - owner_year) > year_tolerance:
            return "id_taken"

    if not (_title_set(row) & _title_set(owner)):
        return "id_taken"
    return "duplicate_kp"


def _runtime_minutes(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 1000 else None


def kp_candidate_confidence(row: Any, details: Any) -> str:
    """Return the strongest independent anchor for a KP candidate.

    ``low_confidence`` means the card has no year, no ratings/votes and no
    matching IMDb id, so an exact title alone is not enough to overwrite an
    ignored mapping.  The backfill reports such rows instead of writing them.
    """
    if not isinstance(details, dict):
        return "missing"
    row_imdb = str((row or {}).get("imdb_id") or "").strip().casefold() if isinstance(row, dict) else ""
    kp_imdb = str(details.get("imdbId") or "").strip().casefold()
    if row_imdb and kp_imdb:
        return "imdb" if row_imdb == kp_imdb else "imdb_mismatch"
    if details.get("year") is not None:
        return "year"
    # Votes/rating without a year are not an anchor: an old film with the same
    # title can have votes while the DB row is a new remake.
    return "low_confidence"


def validate_kp_details(
    details: Any,
    media_type: str,
    imdb_id: Optional[str] = None,
    year: Optional[int] = None,
    title_ru: Optional[str] = None,
    original_title: Optional[str] = None,
    year_tolerance: int = 1,
    require_title_year: bool = False,
    runtime: Optional[int] = None,
) -> tuple[bool, Optional[str]]:
    """Validate a ``/api/v2.2/films/{kp_id}`` payload against the DB row.

    Returns ``(True, None)`` when the mapping is safe to expose, otherwise
    ``(False, reason)``.

    ``require_title_year`` is used for candidates discovered by IMDb id.  A
    matching IMDb id alone is not enough there: the stored id may be stale or
    wrong, so the title and/or year must still agree.  Two premiere years of
    difference are allowed when the title matches (Kinopoisk often uses the
    pilot year for a series).
    """

    if not isinstance(details, dict):
        return False, "kp_details_missing"

    kp_type = details.get("type")
    if not kp_type_matches(media_type, kp_type):
        return False, f"kp_type_mismatch:{kp_type}"

    kp_imdb = details.get("imdbId")
    kp_year = details.get("year")
    year_checked = year is not None and kp_year is not None
    year_ok = False
    if year_checked:
        try:
            year_ok = abs(int(kp_year) - int(year)) <= year_tolerance
        except (TypeError, ValueError):
            year_ok = False

    kp_titles = (details.get("nameRu"), details.get("nameOriginal"), details.get("nameEn"))
    db_titles = (title_ru, original_title)
    title_checked = any(kp_titles) and any(db_titles)
    title_ok = (
        titles_match(title_ru, details.get("nameRu"))
        or titles_match(original_title, details.get("nameOriginal"))
        or titles_match(original_title, details.get("nameEn"))
    )

    imdb_anchored = bool(imdb_id and kp_imdb)
    imdb_clean = str(imdb_id or "").strip().casefold()
    kp_imdb_clean = str(kp_imdb or "").strip().casefold()
    if imdb_anchored and imdb_clean != kp_imdb_clean:
        # Kinopoisk sometimes points imdbId at a short or another edition while
        # the title/year/runtime still describe the same feature.  Accept that
        # only when the runtime independently confirms the match; the caller
        # must keep the canonical IMDb id instead of the Kinopoisk one.
        kp_runtime = _runtime_minutes(details.get("filmLength"))
        row_runtime = _runtime_minutes(runtime)
        runtime_ok = (
            row_runtime is not None
            and kp_runtime is not None
            and abs(row_runtime - kp_runtime) <= 5
        )
        if title_ok and runtime_ok and (not year_checked or year_ok):
            return True, f"imdb_mismatch_runtime_match:{imdb_id}!={kp_imdb}"
        return False, f"imdb_mismatch:{imdb_id}!={kp_imdb}"

    if imdb_anchored:
        if require_title_year:
            if title_checked and not title_ok:
                return False, "title_mismatch"
            if year_checked and not year_ok:
                try:
                    year_diff = abs(int(kp_year) - int(year))
                except (TypeError, ValueError):
                    year_diff = 99
                # Kinopoisk may use the pilot year (2017) while TMDB uses the
                # release year (2019).  A title match keeps this window open;
                # without a title we cannot verify anything.
                if not title_ok or year_diff > 2:
                    return False, f"year_mismatch:{year}!={kp_year}"
            if not title_checked and not year_checked:
                return False, "title_year_unverified"
        # An exact IMDb id is stronger than the premiere year: Kinopoisk may
        # use the pilot year (2017) while TMDB uses the release year (2019).
        return True, None

    # No usable IMDb anchor: require year and title.
    if year_checked and not year_ok:
        return False, f"year_mismatch:{year}!={kp_year}"
    if title_checked and not title_ok:
        return False, "title_mismatch"

    return True, None


def score_kp_details(
    details: Any,
    media_type: str,
    imdb_id: Optional[str] = None,
    year: Optional[int] = None,
    title_ru: Optional[str] = None,
    original_title: Optional[str] = None,
    runtime: Optional[int] = None,
) -> float:
    """Return a ranking score for a KP candidate.

    Exact IMDb wins.  Without it, year, title similarity and vote count pick
    the most plausible card.  Candidates with a conflicting IMDb are rejected
    with ``-inf``.
    """
    if not isinstance(details, dict):
        return -math.inf
    if not kp_type_matches(media_type, details.get("type")):
        return -math.inf

    kp_imdb = details.get("imdbId")
    kp_year = details.get("year")
    year_diff = None
    if year is not None and kp_year is not None:
        try:
            year_diff = abs(int(kp_year) - int(year))
        except (TypeError, ValueError):
            year_diff = 99
    title_score = max(
        title_similarity(title_ru, details.get("nameRu")),
        title_similarity(original_title, details.get("nameOriginal")),
        title_similarity(original_title, details.get("nameEn")),
    )
    score = 0.0
    if imdb_id and kp_imdb:
        if str(imdb_id).strip().casefold() != str(kp_imdb).strip().casefold():
            kp_runtime = _runtime_minutes(details.get("filmLength"))
            row_runtime = _runtime_minutes(runtime)
            runtime_ok = (
                row_runtime is not None
                and kp_runtime is not None
                and abs(row_runtime - kp_runtime) <= 5
            )
            year_ok = year_diff is None or year_diff <= 1
            if not (runtime_ok and year_ok and title_score >= 0.6):
                return -math.inf
            score -= 200.0
        else:
            score += 1000.0

    if year_diff is not None:
        score += {0: 100.0, 1: 60.0, 2: 20.0}.get(year_diff, -50.0)

    score += 50.0 * title_score

    try:
        votes = int(details.get("ratingKinopoiskVoteCount") or 0)
    except (TypeError, ValueError):
        votes = 0
    if votes > 0:
        score += min(50.0, math.log10(votes + 1) * 8.0)
    if details.get("ratingKinopoisk") is not None:
        score += 5.0
    return score
