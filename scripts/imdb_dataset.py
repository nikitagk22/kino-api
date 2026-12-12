"""Parsing and validation helpers for the official IMDb datasets.

Source: https://datasets.imdbws.com/ (IMDb non-commercial datasets).

The worker only needs three files:

* ``title.ratings.tsv.gz``  -> ``tconst``, average rating, vote count;
* ``title.episode.tsv.gz``  -> episode tconst, parent series, season/episode;
* ``title.akas.tsv.gz``     -> alternative titles.

Everything in this module is dependency-free so the validation rules can be
unit-tested without asyncpg or a live database.  Parsers return ``None`` for
rows that must not reach the database, which makes "never write a zero, an
empty string or a malformed identifier" a property of the data path itself.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AbstractSet, Iterable, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

NULL_TOKEN = r"\N"
MAX_ALIAS_LENGTH = 400

IMDB_ID_RE = re.compile(r"^tt[0-9]{5,12}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")

RATINGS_COLUMNS = ("tconst", "averageRating", "numVotes")
EPISODE_COLUMNS = ("tconst", "parentTconst", "seasonNumber", "episodeNumber")
AKAS_COLUMNS = (
    "titleId",
    "ordering",
    "title",
    "region",
    "language",
    "types",
    "attributes",
    "isOriginalTitle",
)

# Aliases in these languages/regions are the ones a provider such as OMDb is
# likely to return.  ``isOriginalTitle`` is always kept, so the original title
# never depends on the region/language heuristics.
AKA_LANGUAGES = frozenset({"en", "ru"})
AKA_REGIONS = frozenset({"US", "GB", "RU"})

MAX_SEASON_NUMBER = 10_000
MAX_EPISODE_NUMBER = 100_000


def episode_number_mask(numbers: Iterable[int]) -> int:
    """Build a bitmask of episode numbers (0 and out-of-range values ignored)."""
    mask = 0
    for value in numbers:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if 0 < number <= MAX_EPISODE_NUMBER:
            mask |= 1 << number
    return mask


def season_is_covered(tmdb_mask: int, imdb_mask: int) -> bool:
    """True when every TMDB episode number exists in the IMDb season.

    Extra IMDb episodes are allowed: they simply have no TMDB counterpart and
    are not mapped.  A missing TMDB episode number rejects the whole season so
    a shifted or incomplete season cannot receive wrong ratings.
    """
    return bool(tmdb_mask) and bool(imdb_mask) and (tmdb_mask & ~imdb_mask) == 0


def is_imdb_id(value: object) -> bool:
    """Return True for a plausible IMDb ``tt`` identifier."""
    return bool(value and IMDB_ID_RE.fullmatch(str(value).strip()))


def parse_imdb_id(value: object) -> Optional[str]:
    text = str(value or "").strip()
    return text if IMDB_ID_RE.fullmatch(text) else None


def split_header(line: str) -> Tuple[str, ...]:
    return tuple(str(line).rstrip("\r\n").split("\t"))


def validate_header(actual: Sequence[str], expected: Sequence[str], name: str) -> None:
    """Fail loudly when IMDb changes a dataset schema."""
    actual_tuple = tuple(actual)
    if actual_tuple[: len(expected)] != tuple(expected):
        raise ValueError(
            f"{name}: unexpected header {actual_tuple!r}; expected at least {tuple(expected)!r}"
        )


def _positive_rating(value: object) -> Optional[float]:
    try:
        rating = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    # NaN and infinity fail these comparisons as well.
    return rating if 0 < rating <= 10 else None


def _non_negative_int(value: object) -> Optional[int]:
    try:
        number = int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _positive_int(value: object, maximum: int) -> Optional[int]:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= maximum else None


def parse_rating_row(line: str) -> Optional[Tuple[str, float, int]]:
    """Parse one ``title.ratings`` row, rejecting missing/zero ratings."""
    parts = str(line).rstrip("\r\n").split("\t")
    if len(parts) < 3:
        return None
    tconst = parse_imdb_id(parts[0])
    if tconst is None:
        return None
    rating = _positive_rating(parts[1])
    votes = _non_negative_int(parts[2])
    if rating is None or votes is None:
        return None
    return tconst, rating, votes


def parse_episode_row(
    line: str,
    allowed_parents: Optional[AbstractSet[str]] = None,
) -> Optional[Tuple[str, str, int, int]]:
    """Parse one ``title.episode`` row.

    ``allowed_parents`` is an optional pre-filter: parents outside the set are
    rejected before any further work.  Season 0 (specials) and episode 0
    (unaired pilots) are never imported.
    """
    parts = str(line).rstrip("\r\n").split("\t")
    if len(parts) < 4:
        return None
    tconst = parse_imdb_id(parts[0])
    parent = parse_imdb_id(parts[1])
    if tconst is None or parent is None:
        return None
    if allowed_parents is not None and parent not in allowed_parents:
        return None
    season = _positive_int(parts[2], MAX_SEASON_NUMBER)
    episode = _positive_int(parts[3], MAX_EPISODE_NUMBER)
    if season is None or episode is None:
        return None
    return tconst, parent, season, episode


def _optional_text(value: object, maximum: int = 64) -> Optional[str]:
    text = str(value or "").strip()
    if not text or text == NULL_TOKEN or len(text) > maximum:
        return None
    return text


def sanitize_alias(value: object) -> Optional[str]:
    """Return a safe alias, or ``None`` when it must not be stored.

    Empty values, the IMDb NULL marker, control characters and oversized
    strings are rejected.  Inner whitespace is collapsed so aliases compare
    cleanly with provider titles.
    """
    if value is None:
        return None
    text = str(value).replace("\u00a0", " ").strip()
    if not text or text == NULL_TOKEN or text.casefold() == "n/a":
        return None
    if _CONTROL_RE.search(text) or "\ufffd" in text:
        return None
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if not text or len(text) > MAX_ALIAS_LENGTH:
        return None
    return text


def parse_akas_row(
    line: str,
    allowed_ids: Optional[AbstractSet[str]] = None,
) -> Optional[Tuple[str, str, Optional[str], Optional[str]]]:
    """Parse one ``title.akas`` row that is useful for provider matching."""
    parts = str(line).rstrip("\r\n").split("\t")
    if len(parts) < len(AKAS_COLUMNS):
        return None
    tconst = parse_imdb_id(parts[0])
    if tconst is None:
        return None
    if allowed_ids is not None and tconst not in allowed_ids:
        return None

    alias = sanitize_alias(parts[2])
    if alias is None:
        return None

    region = _optional_text(parts[3])
    language = _optional_text(parts[4])
    is_original = str(parts[7]).strip() == "1"

    if not (
        is_original
        or (language is not None and language.casefold() in AKA_LANGUAGES)
        or (region is not None and region.upper() in AKA_REGIONS)
    ):
        return None

    if language is not None:
        language = language.casefold()
    if region is not None:
        region = region.upper()
    return tconst, alias, region, language


def iter_dataset_rows(handle: Iterable[str], parser, *args):
    """Yield parsed rows from a text handle, skipping the header lazily.

    The caller validates the header first; keeping iteration here makes the
    batching loops in the worker small and consistent.
    """
    for line in handle:
        parsed = parser(line, *args)
        if parsed is not None:
            yield parsed


def parse_run_time(value: str) -> Tuple[int, int]:
    """Parse a ``HH:MM`` schedule value."""
    try:
        hour_text, minute_text = str(value).strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid run time {value!r}; expected HH:MM") from error
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid run time {value!r}; expected HH:MM")
    return hour, minute


def next_run_at(now: datetime, run_at: str, timezone_name: str) -> datetime:
    """Return the next UTC datetime for a local ``HH:MM`` schedule."""
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"unknown timezone {timezone_name!r}") from error
    hour, minute = parse_run_time(run_at)
    local_now = now.astimezone(zone)
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def next_weekday_run_at(
    now: datetime,
    run_at: str,
    timezone_name: str,
    weekday: int,
) -> datetime:
    """Return the next UTC datetime for a weekly local HH:MM schedule.

    ``weekday`` uses Python's convention: Monday=0 ... Sunday=6.
    """
    if not 0 <= weekday <= 6:
        raise ValueError(f"weekday must be between 0 and 6, got {weekday}")
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"unknown timezone {timezone_name!r}") from error
    hour, minute = parse_run_time(run_at)
    local_now = now.astimezone(zone)
    days_ahead = (weekday - local_now.weekday()) % 7
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days_ahead)
    if candidate <= local_now:
        candidate += timedelta(days=7)
    return candidate.astimezone(timezone.utc)


def catch_up_due(
    now: datetime,
    run_at: str,
    timezone_name: str,
    window_minutes: int,
) -> bool:
    """True when today's scheduled time has passed recently.

    The worker uses this on startup so a container restart shortly after the
    schedule does not silently skip a whole day.
    """
    if window_minutes <= 0:
        return False
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"unknown timezone {timezone_name!r}") from error
    hour, minute = parse_run_time(run_at)
    local_now = now.astimezone(zone)
    scheduled = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return scheduled <= local_now <= scheduled + timedelta(minutes=window_minutes)


def interval_due(
    last_run: Optional[datetime],
    now: datetime,
    interval_days: int,
) -> bool:
    """True when a periodic import is due (zero or negative always runs)."""
    if interval_days <= 0 or last_run is None:
        return True
    return last_run <= now - timedelta(days=interval_days)


def dataset_is_fresh(
    path: Path,
    min_bytes: int,
    max_age_hours: float,
    now: Optional[float] = None,
) -> bool:
    """A cached IMDb dataset is reusable only if it is complete and young.

    Both the resolver and the dataset worker share ``title.akas.tsv.gz`` in
    production.  Keeping the freshness check here avoids two slightly
    different rules for the same file.
    """
    try:
        stat = path.stat()
    except OSError:
        return False
    if stat.st_size < min_bytes:
        return False
    age_hours = ((time.time() if now is None else now) - stat.st_mtime) / 3600.0
    return age_hours < max_age_hours
