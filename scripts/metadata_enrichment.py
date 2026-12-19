"""Pure mapping and validation for TMDB metadata enrichment.

The worker fetches one TMDB details response per title and this module turns it
into a safe, minimal set of database changes.  It is deliberately dependency
free so every rule can be tested without a database or network.

The central rule: a missing/zero/empty value never overwrites an existing one.
Fallbacks are used only where they are useful and are reported separately.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional

from image_validation import IMAGE_PLACEHOLDER_RE

TMDB_IMAGE_BASE = os.environ["TMDB_IMAGE_BASE"]
CAST_LIMIT_DEFAULT = 40

# Only actors and directors go into movie_cast.  Recommendation queries group
# by profession, so adding writers/producers here would change recommendations.
DIRECTOR_JOB = "Director"

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
IMDB_RE = re.compile(r"^tt\d{5,12}$")
YOUTUBE_RE = re.compile(r"^[A-Za-z0-9_-]{5,20}$")
CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")

TMDB_STATUSES = frozenset({
    "Released",
    "Returning Series",
    "In Production",
    "Post Production",
    "Planned",
    "Canceled",
    "Rumored",
    "Ended",
    "Pilot",
})

ONGOING_STATUSES = frozenset({
    "Returning Series",
    "In Production",
    "Post Production",
    "Ongoing",
})


@dataclass
class MetadataChanges:
    """Validated changes for one title."""

    changes: Dict[str, Any] = field(default_factory=dict)
    seasons: List[Dict[str, Any]] = field(default_factory=list)
    people: List[Dict[str, Any]] = field(default_factory=list)
    links: Dict[str, List[int]] = field(default_factory=dict)
    fallback: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.changes or self.seasons or self.people or self.links)


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _has_cyrillic(value: Optional[str]) -> bool:
    return bool(value and CYRILLIC_RE.search(value))


def _would_lose_cyrillic(current: Any, candidate: Any) -> bool:
    """True when an existing Russian value would be replaced by non-Cyrillic text."""
    current_text = _text(current)
    candidate_text = _text(candidate)
    return bool(
        current_text
        and candidate_text
        and _has_cyrillic(current_text)
        and not _has_cyrillic(candidate_text)
    )


def _json_value(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def _json_list(value: Any) -> List[str]:
    value = _json_value(value)
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if isinstance(item, str) and item.strip()]


def _valid_date(value: Any) -> Optional[str]:
    text = _text(value)
    if not text or not DATE_RE.match(text):
        return None
    try:
        date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _positive_int(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _positive_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _rating(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= 10 else None


def _votes(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _year(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    try:
        year = int(value[:4])
    except (TypeError, ValueError):
        return None
    return year if 1800 <= year <= datetime.now().year + 5 else None


def _changed(current: Any, new: Any) -> bool:
    if new is None:
        return False
    if isinstance(new, str):
        new = new.strip()
        if not new:
            return False
        if current is None:
            return True
        if isinstance(current, str):
            return current.strip() != new
        return True
    if isinstance(new, list):
        if not new:
            return False
        return _json_value(current) != new
    if isinstance(new, Mapping):
        if not new:
            return False
        return _json_value(current) != dict(new)
    if isinstance(new, float):
        try:
            return abs(float(current) - new) > 1e-6
        except (TypeError, ValueError):
            return True
    if isinstance(new, int):
        try:
            return int(current) != new
        except (TypeError, ValueError):
            return True
    return current != new


def _put(changes: Dict[str, Any], current: Mapping[str, Any], column: str, new: Any) -> None:
    if _changed(current.get(column), new):
        changes[column] = new


def _translation(payload: Mapping[str, Any], lang: str) -> Mapping[str, Any]:
    translations = (payload.get("translations") or {}).get("translations") or []
    if not isinstance(translations, list):
        return {}
    preferred_country = {"ru": "RU", "en": "US"}.get(lang)
    candidates = [
        item
        for item in translations
        if isinstance(item, dict)
        and item.get("iso_639_1") == lang
        and isinstance(item.get("data"), dict)
    ]
    for item in candidates:
        if item.get("iso_3166_1") == preferred_country:
            return item["data"]
    return candidates[0]["data"] if candidates else {}


def _title_from(data: Mapping[str, Any], media_type: str) -> Optional[str]:
    return _text(data.get("title" if media_type == "movie" else "name"))


def _release_date(payload: Mapping[str, Any], media_type: str) -> Optional[str]:
    key = "release_date" if media_type == "movie" else "first_air_date"
    return _valid_date(payload.get(key))


def _earlier(current: Optional[str], candidate: Optional[str]) -> Optional[str]:
    if not candidate:
        return current
    if not current or candidate < current:
        return candidate
    return current


def _tmdb_premieres(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Derive a compact TMDB release summary from ``release_dates``.

    TMDB has used both ``date`` and ``release_date`` for the nested value, so
    accept both.  Type 5 is a single physical release and is never split into
    DVD/Blu-ray; those keys stay Kinopoisk-only.  Kinopoisk values are merged
    with TMDB fallbacks by the API, never written into one another.
    """

    groups = (payload.get("release_dates") or {}).get("results") or []
    if not isinstance(groups, list):
        return {}
    summary: Dict[str, Optional[str]] = {
        "world": None,
        "theatrical": None,
        "russia": None,
        "digital": None,
        "physical": None,
        "tv": None,
        "digitalRu": None,
        "physicalRu": None,
    }
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        country = _text(group.get("iso_3166_1"))
        releases = group.get("release_dates")
        if not isinstance(releases, list):
            continue
        for item in releases:
            if not isinstance(item, Mapping):
                continue
            raw = _text(item.get("release_date")) or _text(item.get("date"))
            date_value = _valid_date(raw[:10]) if raw else None
            if not date_value:
                continue
            release_type = item.get("type")
            if release_type == 1:
                summary["world"] = _earlier(summary["world"], date_value)
            elif release_type in (2, 3):
                summary["theatrical"] = _earlier(summary["theatrical"], date_value)
            if country == "RU" and release_type in (1, 2, 3):
                summary["russia"] = _earlier(summary["russia"], date_value)
            elif release_type == 4:
                summary["digital"] = _earlier(summary["digital"], date_value)
                if country == "RU":
                    summary["digitalRu"] = _earlier(summary["digitalRu"], date_value)
            elif release_type == 5:
                summary["physical"] = _earlier(summary["physical"], date_value)
                if country == "RU":
                    summary["physicalRu"] = _earlier(summary["physicalRu"], date_value)
            elif release_type == 6:
                summary["tv"] = _earlier(summary["tv"], date_value)
    return {key: value for key, value in summary.items() if value}


def _join_names(items: Any) -> Optional[str]:
    if not isinstance(items, list):
        return None
    names = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"))
        if name and name not in names:
            names.append(name)
    return ", ".join(names) or None


def _country_codes(payload: Mapping[str, Any]) -> List[str]:
    codes: List[str] = []
    items = payload.get("production_countries")
    if not isinstance(items, list) or not items:
        items = [{"iso_3166_1": code} for code in (payload.get("origin_country") or [])]
    for item in items:
        if not isinstance(item, dict):
            continue
        code = _text(item.get("iso_3166_1"))
        if code and re.fullmatch(r"[A-Za-z]{2}", code):
            normalized = code.upper()
            if normalized not in codes:
                codes.append(normalized)
    return codes


def _image_url(path: Any) -> Optional[str]:
    text = _text(path)
    if not text or not text.startswith("/") or IMAGE_PLACEHOLDER_RE.search(text):
        return None
    return f"{TMDB_IMAGE_BASE}{text}"


def _image_list(items: Any, limit: int = 5) -> List[str]:
    if not isinstance(items, list):
        return []
    urls: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = _image_url(item.get("file_path"))
        if url and url not in urls:
            urls.append(url)
        if len(urls) >= limit:
            break
    return urls


def _artwork_language(item: Mapping[str, Any]) -> Optional[str]:
    raw = _text(item.get("iso_639_1"))
    if not raw:
        return None
    code = raw.lower()
    if code in {"xx", "und", "null"} or not re.fullmatch(r"[a-z]{2}", code):
        return None
    return code


def _artwork_list(
    items: Any,
    limit: int,
    preferred: Optional[Iterable[Optional[str]]] = None,
) -> List[Dict[str, Any]]:
    """Pick compact, vote-ranked TMDB artwork metadata for locale-aware output.

    Keep at most one best image per preferred language plus the highest-voted
    rest, capped tightly: storing every TMDB image on every title would add
    several gigabytes to the catalog for very little API value.
    """
    if not isinstance(items, list):
        return []
    by_url: Dict[str, Dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        url = _image_url(item.get("file_path"))
        if not url:
            continue
        entry: Dict[str, Any] = {"url": url, "language": _artwork_language(item)}
        votes = item.get("vote_average")
        if isinstance(votes, (int, float)) and not isinstance(votes, bool) and votes > 0:
            entry["votes"] = round(float(votes), 3)
        width = _positive_int(item.get("width"))
        height = _positive_int(item.get("height"))
        if width:
            entry["width"] = width
        if height:
            entry["height"] = height
        previous = by_url.get(url)
        if previous is None or float(entry.get("votes") or 0) > float(previous.get("votes") or 0):
            by_url[url] = entry

    candidates = sorted(
        by_url.values(),
        key=lambda entry: (
            -float(entry.get("votes") or 0),
            0 if entry.get("language") in {"ru", "en"} else 1,
            entry["url"],
        ),
    )
    if not preferred:
        return candidates[:limit]
    chosen: List[Dict[str, Any]] = []
    chosen_urls: set[str] = set()
    # One best item per important language first, keeping the response compact.
    for language in preferred:
        for entry in candidates:
            if entry.get("language") == language and entry["url"] not in chosen_urls:
                chosen.append(entry)
                chosen_urls.add(entry["url"])
                break
        if len(chosen) >= limit:
            break
    for entry in candidates:
        if len(chosen) >= limit:
            break
        if entry["url"] not in chosen_urls:
            chosen.append(entry)
            chosen_urls.add(entry["url"])
    chosen.sort(key=lambda entry: (-float(entry.get("votes") or 0), entry["url"]))
    return chosen


def _tmdb_artwork(payload: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    images = payload.get("images")
    if not isinstance(images, Mapping):
        return None
    original = (_text(payload.get("original_language")) or "").lower()
    preferred: List[Optional[str]] = ["ru", "en", None]
    if original and re.fullmatch(r"[a-z]{2}", original) and original not in preferred:
        preferred.insert(2, original)
    result: Dict[str, Any] = {}
    posters = _artwork_list(images.get("posters"), 6, preferred)
    if posters:
        result["posters"] = posters
    backdrops = _artwork_list(images.get("backdrops"), 4, preferred)
    if backdrops:
        result["backdrops"] = backdrops
    logos = _artwork_list(images.get("logos"), 4, preferred)
    if logos:
        result["logos"] = logos
    return result or None


def tmdb_external_tvdb_id(payload: Mapping[str, Any]) -> Optional[int]:
    """Extract a positive TheTVDB id from TMDB ``external_ids``."""
    external = payload.get("external_ids") if isinstance(payload.get("external_ids"), Mapping) else {}
    value = _positive_int(external.get("tvdb_id"))
    if value is not None and value > 2 ** 63 - 1:
        return None
    return value


def _trailer_key(videos: Any, lang: str) -> Optional[str]:
    if not isinstance(videos, Mapping):
        return None
    results = videos.get("results")
    if not isinstance(results, list):
        return None
    candidates = [
        video
        for video in results
        if isinstance(video, dict)
        and video.get("site") == "YouTube"
        and video.get("type") == "Trailer"
        and video.get("key")
        and YOUTUBE_RE.match(str(video["key"]))
    ]
    for official in (True, False):
        for video in candidates:
            if bool(video.get("official")) != official:
                continue
            if lang and video.get("iso_639_1") not in (lang, None):
                continue
            return str(video["key"])
    return None


def _age_rating(payload: Mapping[str, Any], media_type: str) -> Optional[str]:
    if media_type == "movie":
        groups = (payload.get("release_dates") or {}).get("results") or []
        for country in ("RU", "US"):
            for group in groups:
                if not isinstance(group, dict) or group.get("iso_3166_1") != country:
                    continue
                for item in group.get("release_dates") or []:
                    if not isinstance(item, dict):
                        continue
                    value = _text(item.get("certification"))
                    if value and len(value) <= 20:
                        return value
    else:
        ratings = (payload.get("content_ratings") or {}).get("results") or []
        for country in ("RU", "US"):
            for item in ratings:
                if not isinstance(item, dict) or item.get("iso_3166_1") != country:
                    continue
                value = _text(item.get("rating"))
                if value and len(value) <= 20:
                    return value
    return None


def _runtime(payload: Mapping[str, Any], media_type: str) -> Optional[int]:
    if media_type == "movie":
        return _positive_int(payload.get("runtime"))
    values = payload.get("episode_run_time")
    if isinstance(values, list):
        numbers = [
            int(value)
            for value in values
            if isinstance(value, (int, float)) and value > 0
        ]
        if numbers:
            return max(1, round(sum(numbers) / len(numbers)))
    return None


def _seasons(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for season in payload.get("seasons") or []:
        if not isinstance(season, dict):
            continue
        number = season.get("season_number")
        if not isinstance(number, int) or number <= 0:
            continue
        item = {
            "season_number": number,
            "name_ru": _text(season.get("name")),
            "overview_ru": _text(season.get("overview")),
            "episode_count": _positive_int(season.get("episode_count")),
            "air_date": _valid_date(season.get("air_date")),
            "poster_path": _image_url(season.get("poster_path")),
        }
        if any(value is not None for value in item.values()):
            result.append(item)
    return result


def _person_character(person: Mapping[str, Any]) -> Optional[str]:
    character = _text(person.get("character"))
    if character:
        return character
    roles = person.get("roles")
    if isinstance(roles, list):
        for role in roles:
            if isinstance(role, Mapping):
                character = _text(role.get("character"))
                if character:
                    return character
    return None


def _person_jobs(person: Mapping[str, Any]) -> List[str]:
    jobs = person.get("jobs")
    if isinstance(jobs, list):
        result = []
        for item in jobs:
            if isinstance(item, Mapping):
                job = _text(item.get("job"))
                if job and job not in result:
                    result.append(job)
        if result:
            return result
    job = _text(person.get("job"))
    return [job] if job else []


def _link_ids(payload: Mapping[str, Any], key: str, limit: int = 50) -> List[int]:
    block = payload.get(key)
    if not isinstance(block, Mapping):
        return []
    results = block.get("results")
    if not isinstance(results, list):
        return []
    ids: List[int] = []
    seen = set()
    for item in results:
        if not isinstance(item, Mapping):
            continue
        value = item.get("id")
        if not isinstance(value, int) or value <= 0 or value in seen:
            continue
        seen.add(value)
        ids.append(value)
        if len(ids) >= limit:
            break
    return ids


def _people(
    payload: Mapping[str, Any],
    media_type: str = "movie",
    cast_limit: int = CAST_LIMIT_DEFAULT,
) -> List[Dict[str, Any]]:
    # TV details expose only the latest season in ``credits``.  The aggregate
    # payload is the full series cast, so prefer it whenever TMDB returned it.
    credits = payload.get("credits")
    if media_type == "tv":
        aggregate = payload.get("aggregate_credits")
        if isinstance(aggregate, Mapping) and (
            aggregate.get("cast") or aggregate.get("crew")
        ):
            credits = aggregate
    if not isinstance(credits, Mapping):
        return []

    cast = credits.get("cast") if isinstance(credits.get("cast"), list) else []
    if cast_limit > 0:
        cast = cast[:cast_limit]
    crew = credits.get("crew") if isinstance(credits.get("crew"), list) else []

    selected: List[tuple[Mapping[str, Any], str, Optional[str], Optional[int]]] = []
    for person in cast:
        if isinstance(person, Mapping) and isinstance(person.get("id"), int) and person["id"] > 0:
            selected.append((person, "actor", _person_character(person), person.get("order")))
    for person in crew:
        if (
            isinstance(person, Mapping)
            and isinstance(person.get("id"), int)
            and person["id"] > 0
            and DIRECTOR_JOB in _person_jobs(person)
        ):
            selected.append((person, "director", None, None))

    result: Dict[tuple, Dict[str, Any]] = {}
    for person, profession, character, order in selected:
        person_id = person["id"]
        key = (person_id, profession)
        if key in result:
            continue
        name = _text(person.get("name"))
        original_name = _text(person.get("original_name")) or name
        if not name and not original_name:
            continue
        if _has_cyrillic(name):
            name_ru = name
            name_en = original_name if original_name and not _has_cyrillic(original_name) else None
        else:
            name_ru = None
            name_en = name or original_name
        character_ru = character if _has_cyrillic(character) else None
        character_en = character if character and not _has_cyrillic(character) else None
        order_index = order if isinstance(order, int) and order >= 0 else None
        result[key] = {
            "id": person_id,
            "name_ru": name_ru,
            "name_en": name_en,
            "profile_path": _image_url(person.get("profile_path")),
            "profession": profession,
            "character_ru": character_ru,
            "character_en": character_en,
            "order_index": order_index,
        }
    return list(result.values())


def translation_for(payload: Mapping[str, Any], lang: str) -> Mapping[str, Any]:
    """Public wrapper around the TMDB translation picker."""
    return _translation(payload, lang)


def tmdb_link_ids(payload: Mapping[str, Any], key: str, limit: int = 50) -> List[int]:
    """Public wrapper for TMDB similar/recommendations id extraction."""
    return _link_ids(payload, key, limit=limit)


def people_from_payload(
    payload: Mapping[str, Any],
    media_type: str = "movie",
    cast_limit: int = CAST_LIMIT_DEFAULT,
) -> List[Dict[str, Any]]:
    """Public wrapper shared by the metadata worker and the daily updater."""
    return _people(payload, media_type, cast_limit=cast_limit)


def tmdb_premieres(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Public wrapper for the compact TMDB release-date extraction."""
    return _tmdb_premieres(payload)


def _tmdb_collection(payload: Mapping[str, Any], media_type: str) -> Optional[Dict[str, Any]]:
    if media_type != "movie":
        return None
    block = payload.get("belongs_to_collection")
    if not isinstance(block, Mapping):
        return None
    collection_id = _positive_int(block.get("id"))
    name = _text(block.get("name"))
    if not collection_id or not name:
        return None
    poster = _image_url(block.get("poster_path"))
    backdrop = _image_url(block.get("backdrop_path"))
    result: Dict[str, Any] = {"id": collection_id, "name": name}
    if poster:
        result["poster"] = poster
    if backdrop:
        result["backdrop"] = backdrop
    return result


def _tmdb_companies_or_networks(items: Any, limit: int = 30) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen: set[int] = set()
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, Mapping):
            continue
        company_id = _positive_int(item.get("id"))
        name = _text(item.get("name"))
        if not company_id or not name or company_id in seen:
            continue
        seen.add(company_id)
        entry: Dict[str, Any] = {"id": company_id, "name": name}
        logo = _image_url(item.get("logo_path"))
        if logo:
            entry["logo"] = logo
        origin = _text(item.get("origin_country"))
        if origin:
            entry["originCountry"] = origin
        result.append(entry)
        if len(result) >= limit:
            break
    return result


def _tmdb_spoken_languages(items: Any) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen: set[str] = set()
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, Mapping):
            continue
        code = _text(item.get("iso_639_1"))
        if not code or len(code) != 2 or not code.isalpha():
            continue
        code = code.lower()
        if code in seen:
            continue
        seen.add(code)
        name = _text(item.get("name")) or _text(item.get("english_name")) or code
        entry: Dict[str, Any] = {"code": code, "name": name}
        english_name = _text(item.get("english_name"))
        if english_name and english_name != name:
            entry["englishName"] = english_name
        result.append(entry)
    return result


def _tmdb_keywords(payload: Mapping[str, Any], limit: int = 50) -> List[Dict[str, Any]]:
    block = payload.get("keywords")
    if isinstance(block, Mapping):
        items = block.get("keywords")
        if not isinstance(items, list):
            items = block.get("results")
    else:
        items = block
    result: List[Dict[str, Any]] = []
    seen: set[int] = set()
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, Mapping):
            continue
        keyword_id = _positive_int(item.get("id"))
        name = _text(item.get("name"))
        if not keyword_id or not name or keyword_id in seen:
            continue
        seen.add(keyword_id)
        result.append({"id": keyword_id, "name": name})
        if len(result) >= limit:
            break
    return result


def _tmdb_creators(items: Any, limit: int = 20) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen: set[int] = set()
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, Mapping):
            continue
        person_id = _positive_int(item.get("id"))
        name = _text(item.get("name"))
        if not person_id or not name or person_id in seen:
            continue
        seen.add(person_id)
        entry: Dict[str, Any] = {"id": person_id, "name": name}
        profile = _image_url(item.get("profile_path"))
        if profile:
            entry["profile"] = profile
        result.append(entry)
        if len(result) >= limit:
            break
    return result


def tmdb_extras_from_payload(
    payload: Mapping[str, Any],
    media_type: str,
) -> Dict[str, Any]:
    """Compact optional TMDB metadata blocks stored on ``titles``."""
    if not isinstance(payload, Mapping):
        return {}
    extras: Dict[str, Any] = {}
    collection = _tmdb_collection(payload, media_type)
    if collection:
        extras["tmdb_collection"] = collection
    companies = _tmdb_companies_or_networks(payload.get("production_companies"))
    if companies:
        extras["production_companies"] = companies
    networks = _tmdb_companies_or_networks(payload.get("networks"))
    if networks:
        extras["networks"] = networks
    languages = _tmdb_spoken_languages(payload.get("spoken_languages"))
    if languages:
        extras["spoken_languages"] = languages
    original_language = _text(payload.get("original_language"))
    if original_language and re.fullmatch(r"[A-Za-z]{2,3}", original_language):
        extras["original_language"] = original_language.lower()
    keywords = _tmdb_keywords(payload)
    if keywords:
        extras["keywords"] = keywords
    creators = _tmdb_creators(payload.get("created_by"))
    if creators:
        extras["creators"] = creators
    artwork = _tmdb_artwork(payload)
    if artwork:
        extras["tmdb_artwork"] = artwork
    return extras


def build_metadata_changes(
    current: Mapping[str, Any],
    payload: Mapping[str, Any],
    media_type: str,
    *,
    cast_limit: int = CAST_LIMIT_DEFAULT,
) -> MetadataChanges:
    """Return only valid, changed fields for one TMDB details payload."""

    result = MetadataChanges()
    if media_type not in ("movie", "tv"):
        result.notes.append(f"unsupported_media_type:{media_type}")
        return result
    if not isinstance(payload, Mapping):
        result.notes.append("invalid_payload")
        return result

    title_key = "title" if media_type == "movie" else "name"
    original_key = "original_title" if media_type == "movie" else "original_name"

    original_title = _text(payload.get(original_key))
    original_language = _text(payload.get("original_language")) or ""
    main_title = _text(payload.get(title_key))
    ru_data = _translation(payload, "ru")
    en_data = _translation(payload, "en")
    ru_title = _text(ru_data.get(title_key))
    en_title = _text(en_data.get(title_key))

    # Russian title: an explicit RU translation wins.  The TMDB RU response
    # falls back to the original title, so never replace an existing RU title
    # with that fallback.
    candidate_ru = ru_title
    if not candidate_ru and original_language == "ru":
        candidate_ru = main_title or original_title
    if (
        not candidate_ru
        and main_title
        and _has_cyrillic(main_title)
        and not _text(current.get("title_ru"))
    ):
        candidate_ru = main_title
    # Never put an English/original title into the Russian field.
    if candidate_ru and not _has_cyrillic(candidate_ru):
        candidate_ru = None
    if candidate_ru:
        is_original_fallback = bool(
            original_language != "ru"
            and original_title
            and candidate_ru.casefold() == original_title.casefold()
        )
        if is_original_fallback:
            if _text(current.get("title_ru")):
                candidate_ru = None
            else:
                result.fallback = True
        if candidate_ru:
            if _would_lose_cyrillic(current.get("title_ru"), candidate_ru):
                result.notes.append("title_ru_cyrillic_preserved")
            else:
                _put(result.changes, current, "title_ru", candidate_ru)

    # English title: explicit EN translation, then the original title when it
    # is English or at least ASCII.  Do not replace an existing English-looking
    # title with a transliterated original.
    candidate_en = en_title
    if not candidate_en and original_title:
        if original_language == "en":
            candidate_en = original_title
        elif original_title.isascii():
            current_en = _text(current.get("title_en"))
            current_ru = _text(current.get("title_ru"))
            if not current_en or (current_ru and current_en == current_ru):
                candidate_en = original_title
                result.fallback = True
    if candidate_en:
        _put(result.changes, current, "title_en", candidate_en)
    elif not en_title:
        result.notes.append("no_english_title")
        current_en = _text(current.get("title_en"))
        current_ru = _text(current.get("title_ru"))
        if not current_en or (current_ru and current_en == current_ru):
            result.fallback = True

    if original_title:
        _put(result.changes, current, "original_title", original_title)

    # Overviews and taglines are only written from an explicit translation (or
    # from the original language).  This keeps English fallbacks out of the
    # Russian fields and vice versa.
    ru_overview = _text(ru_data.get("overview"))
    if not ru_overview and original_language == "ru":
        ru_overview = _text(payload.get("overview"))
    if ru_overview and not _has_cyrillic(ru_overview):
        ru_overview = None
    if ru_overview:
        if _would_lose_cyrillic(current.get("overview_ru"), ru_overview):
            result.notes.append("overview_ru_cyrillic_preserved")
        else:
            _put(result.changes, current, "overview_ru", ru_overview)

    en_overview = _text(en_data.get("overview"))
    if not en_overview and original_language == "en" and not _text(ru_data.get("overview")):
        en_overview = _text(payload.get("overview"))
    if en_overview:
        _put(result.changes, current, "overview_en", en_overview)

    ru_tagline = _text(ru_data.get("tagline"))
    if not ru_tagline and original_language == "ru":
        ru_tagline = _text(payload.get("tagline"))
    if ru_tagline and not _has_cyrillic(ru_tagline):
        ru_tagline = None
    if ru_tagline:
        if _would_lose_cyrillic(current.get("tagline_ru"), ru_tagline):
            result.notes.append("tagline_ru_cyrillic_preserved")
        else:
            _put(result.changes, current, "tagline_ru", ru_tagline)

    en_tagline = _text(en_data.get("tagline"))
    if not en_tagline and original_language == "en" and not _text(ru_data.get("tagline")):
        en_tagline = _text(payload.get("tagline"))
    if en_tagline:
        _put(result.changes, current, "tagline_en", en_tagline)

    release_date = _release_date(payload, media_type)
    if release_date:
        _put(result.changes, current, "release_date", release_date)
        year = _year(release_date)
        if year:
            _put(result.changes, current, "year", year)

    runtime = _runtime(payload, media_type)
    if runtime:
        _put(result.changes, current, "runtime", runtime)

    genres = _join_names(payload.get("genres"))
    if genres and not (_has_cyrillic(_text(current.get("genres_ru"))) and not _has_cyrillic(genres)):
        _put(result.changes, current, "genres_ru", genres)

    countries = _join_names(payload.get("production_countries"))
    if countries and not (_has_cyrillic(_text(current.get("countries_ru"))) and not _has_cyrillic(countries)):
        _put(result.changes, current, "countries_ru", countries)

    country_codes = _country_codes(payload)
    if country_codes:
        _put(result.changes, current, "country_codes", country_codes)

    age_rating = _age_rating(payload, media_type)
    if age_rating:
        _put(result.changes, current, "age_rating", age_rating)

    rating = _rating(payload.get("vote_average"))
    if rating is not None:
        _put(result.changes, current, "rating_tmdb", rating)
    votes = _votes(payload.get("vote_count"))
    if votes is not None:
        _put(result.changes, current, "votes_tmdb", votes)
    popularity = _positive_float(payload.get("popularity"))
    if popularity is not None:
        _put(result.changes, current, "popularity", popularity)

    status = _text(payload.get("status"))
    if status and status in TMDB_STATUSES:
        _put(result.changes, current, "status", status)

    if media_type == "movie":
        budget = _positive_int(payload.get("budget"))
        if budget is not None:
            _put(result.changes, current, "budget", budget)
        revenue = _positive_int(payload.get("revenue"))
        if revenue is not None:
            _put(result.changes, current, "revenue", revenue)
        premieres = _tmdb_premieres(payload)
        if premieres:
            current_premieres = current.get("tmdb_release_dates")
            if not isinstance(current_premieres, Mapping):
                current_premieres = {}
            merged = {**current_premieres, **premieres}
            _put(result.changes, current, "tmdb_release_dates", merged)

    poster = _image_url(payload.get("poster_path"))
    if poster:
        _put(result.changes, current, "tmdb_poster_path", poster)
    backdrop = _image_url(payload.get("backdrop_path"))
    if backdrop:
        _put(result.changes, current, "tmdb_backdrop_path", backdrop)

    images = payload.get("images") if isinstance(payload.get("images"), Mapping) else {}
    posters = _image_list(images.get("posters"))
    if posters:
        _put(result.changes, current, "tmdb_posters", posters)
    backdrops = _image_list(images.get("backdrops"))
    if backdrops:
        _put(result.changes, current, "tmdb_backdrops", backdrops)

    videos = payload.get("videos") if isinstance(payload.get("videos"), Mapping) else {}
    key_ru = _trailer_key(videos, "ru")
    if key_ru:
        _put(result.changes, current, "trailer_key_ru", key_ru)
    key_en = _trailer_key(videos, "en")
    if key_en:
        _put(result.changes, current, "trailer_key_en", key_en)

    external = payload.get("external_ids") if isinstance(payload.get("external_ids"), Mapping) else {}
    imdb_id = _text(external.get("imdb_id")) or _text(payload.get("imdb_id"))
    if imdb_id and IMDB_RE.match(imdb_id):
        current_imdb = _text(current.get("imdb_id"))
        if not current_imdb:
            result.changes["imdb_id"] = imdb_id
        elif current_imdb.casefold() != imdb_id.casefold():
            result.notes.append(f"imdb_mismatch:{current_imdb}!={imdb_id}")

    tvdb_id = tmdb_external_tvdb_id(payload)
    if tvdb_id is not None:
        current_tvdb = _positive_int(current.get("tvdb_id"))
        if current_tvdb is None:
            result.changes["tvdb_id"] = tvdb_id
        elif current_tvdb != tvdb_id:
            result.notes.append(f"tvdb_mismatch:{current_tvdb}!={tvdb_id}")

    if media_type == "tv":
        result.seasons = _seasons(payload)

    for column, value in tmdb_extras_from_payload(payload, media_type).items():
        _put(result.changes, current, column, value)

    links = {
        "similar": _link_ids(payload, "similar"),
        "recommendations": _link_ids(payload, "recommendations"),
    }
    if "similar" in payload or "recommendations" in payload:
        result.links = links

    result.people = _people(
        payload,
        media_type,
        cast_limit=cast_limit,
    )
    return result
