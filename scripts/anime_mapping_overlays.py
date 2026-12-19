"""Pure parsing and conflict-checked overlay rules for anime mappings.

Sources:
* nattadasu/animeApi TSV (cross-database anime IDs; MIT)
* TheBeastLT/stremio-kitsu-anime imdb_mapping.json (Kitsu -> IMDb; Apache-2.0)
* rensetsu/db.trakt.extended-anitrakt movies_ex.json (MAL + TMDB/IMDb movies)

All sources are treated as candidates only.  Existing non-null anime_mappings
fields are never overwritten; conflicting rows are counted and skipped.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

IMDB_RE = re.compile(r"^tt[0-9]{5,12}$")
NUMERIC_RE = re.compile(r"^[0-9]+$")
MAX_ID = 2 ** 63 - 1


@dataclass(frozen=True)
class AnimeApiEntry:
    mal_id: Optional[int] = None
    anidb_id: Optional[int] = None
    anilist_id: Optional[int] = None
    kitsu_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    tmdb_id: Optional[int] = None
    tmdb_type: Optional[str] = None
    imdb_id: Optional[str] = None
    simkl_id: Optional[int] = None


@dataclass(frozen=True)
class KitsuImdbEntry:
    kitsu_id: int
    imdb_id: str


@dataclass(frozen=True)
class TraktAnimeMovie:
    mal_id: Optional[int]
    tmdb_id: Optional[int]
    imdb_id: Optional[str]
    title: Optional[str] = None


@dataclass
class OverlayStats:
    api_rows: int = 0
    api_invalid: int = 0
    kitsu_rows: int = 0
    kitsu_invalid: int = 0
    trakt_rows: int = 0
    trakt_invalid: int = 0
    checked: int = 0
    updated_rows: int = 0
    conflicts: int = 0
    trakt_conflicts: int = 0
    kitsu_ambiguous: int = 0
    filled: Dict[str, int] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.filled is None:
            self.filled = {"anidb_id": 0, "anilist_id": 0, "kitsu_id": 0, "tvdb_id": 0}

    def as_dict(self) -> Dict[str, Any]:
        return {
            "api_rows": self.api_rows,
            "api_invalid": self.api_invalid,
            "kitsu_rows": self.kitsu_rows,
            "kitsu_invalid": self.kitsu_invalid,
            "trakt_rows": self.trakt_rows,
            "trakt_invalid": self.trakt_invalid,
            "checked": self.checked,
            "updated_rows": self.updated_rows,
            "conflicts": self.conflicts,
            "trakt_conflicts": self.trakt_conflicts,
            "kitsu_ambiguous": self.kitsu_ambiguous,
            "filled": dict(self.filled or {}),
        }


def parse_positive_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not NUMERIC_RE.fullmatch(text):
        return None
    number = int(text)
    return number if 0 < number <= MAX_ID else None


def parse_imdb(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text if IMDB_RE.fullmatch(text) else None


def normalize_tmdb_type(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if text in {"tv", "series", "shows", "show"}:
        return "tv"
    if text in {"movie", "movies", "film"}:
        return "movie"
    return None


def parse_animeapi_tsv(text: str) -> Tuple[List[AnimeApiEntry], int]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter="\t")
    if not reader.fieldnames:
        raise ValueError("animeApi TSV has no header")
    required = {"anidb", "anilist", "kitsu", "myanimelist", "themoviedb", "thetvdb", "imdb"}
    if not required.intersection(reader.fieldnames):
        raise ValueError("animeApi TSV has no recognized columns")
    rows: List[AnimeApiEntry] = []
    invalid = 0
    for raw in reader:
        if not raw:
            continue
        mal_id = parse_positive_int(raw.get("myanimelist"))
        anidb_id = parse_positive_int(raw.get("anidb"))
        anilist_id = parse_positive_int(raw.get("anilist"))
        kitsu_id = parse_positive_int(raw.get("kitsu"))
        tvdb_id = parse_positive_int(raw.get("thetvdb"))
        tmdb_id = parse_positive_int(raw.get("themoviedb"))
        tmdb_type = normalize_tmdb_type(raw.get("themoviedb_type") or raw.get("trakt_type"))
        imdb_id = parse_imdb(raw.get("imdb"))
        simkl_id = parse_positive_int(raw.get("simkl"))
        if mal_id is None and anidb_id is None and anilist_id is None and kitsu_id is None and tvdb_id is None and tmdb_id is None and imdb_id is None:
            invalid += 1
            continue
        rows.append(AnimeApiEntry(
            mal_id=mal_id,
            anidb_id=anidb_id,
            anilist_id=anilist_id,
            kitsu_id=kitsu_id,
            tvdb_id=tvdb_id,
            tmdb_id=tmdb_id,
            tmdb_type=tmdb_type,
            imdb_id=imdb_id,
            simkl_id=simkl_id,
        ))
    return rows, invalid


def parse_kitsu_imdb_json(text: str) -> Tuple[List[KitsuImdbEntry], int]:
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("Kitsu IMDb mapping must be a JSON array")
    rows: List[KitsuImdbEntry] = []
    invalid = 0
    for item in data:
        if not isinstance(item, Mapping):
            invalid += 1
            continue
        kitsu_id = parse_positive_int(item.get("kitsu_id"))
        imdb_id = parse_imdb(item.get("imdb_id"))
        if kitsu_id is None or imdb_id is None:
            invalid += 1
            continue
        rows.append(KitsuImdbEntry(kitsu_id=kitsu_id, imdb_id=imdb_id))
    return rows, invalid


def parse_trakt_anime_movies(text: str) -> Tuple[List[TraktAnimeMovie], int]:
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("Trakt anime movies mapping must be a JSON array")
    rows: List[TraktAnimeMovie] = []
    invalid = 0
    for item in data:
        if not isinstance(item, Mapping):
            invalid += 1
            continue
        mal = item.get("myanimelist")
        externals = item.get("externals")
        if not isinstance(mal, Mapping) or not isinstance(externals, Mapping):
            invalid += 1
            continue
        mal_id = parse_positive_int(mal.get("id"))
        tmdb_id = parse_positive_int(externals.get("tmdb"))
        imdb_id = parse_imdb(externals.get("imdb"))
        title = str(mal.get("title") or "").strip() or None
        if mal_id is None and tmdb_id is None and imdb_id is None:
            invalid += 1
            continue
        rows.append(TraktAnimeMovie(mal_id=mal_id, tmdb_id=tmdb_id, imdb_id=imdb_id, title=title))
    return rows, invalid


class AnimeApiIndex:
    """Multi-key index with conflict detection across animeApi rows."""

    def __init__(self, rows: Sequence[AnimeApiEntry]) -> None:
        self.rows = list(rows)
        self.by_field: Dict[str, Dict[Any, List[int]]] = {
            "anidb_id": {}, "mal_id": {}, "anilist_id": {}, "kitsu_id": {},
            "tvdb_id": {}, "tmdb": {},
        }
        for index, row in enumerate(self.rows):
            for field, value in (
                ("anidb_id", row.anidb_id), ("mal_id", row.mal_id),
                ("anilist_id", row.anilist_id), ("kitsu_id", row.kitsu_id),
                ("tvdb_id", row.tvdb_id),
            ):
                if value is not None:
                    self.by_field[field].setdefault(value, []).append(index)
            if row.tmdb_id is not None and row.tmdb_type:
                self.by_field["tmdb"].setdefault((row.tmdb_type, row.tmdb_id), []).append(index)

    def match(self, row: Mapping[str, Any]) -> Tuple[Optional[int], int]:
        """Return (candidate index, ambiguous match count).

        Keys are checked in deterministic priority order like the source
        aggregator: the first key present on the row selects its bucket.
        Multiple rows in that bucket (for example several seasons sharing one
        TMDB id) are filtered by other shared existing ids; ambiguity is only
        reported when more than one candidate still fits.
        """
        order: List[Tuple[str, Any]] = [
            ("anidb_id", row.get("anidb_id")),
            ("mal_id", row.get("mal_id")),
            ("anilist_id", row.get("anilist_id")),
            ("kitsu_id", row.get("kitsu_id")),
            ("tvdb_id", row.get("tvdb_id")),
        ]
        if row.get("tmdb_id") is not None and row.get("media_type") in {"movie", "tv"}:
            order.append(("tmdb", (row["media_type"], row["tmdb_id"])))
        for field, value in order:
            if value is None:
                continue
            indexes = sorted(set(self.by_field[field].get(value, [])))
            if not indexes:
                continue
            if len(indexes) == 1:
                return indexes[0], 1
            narrowed = []
            for index in indexes:
                candidate = self.rows[index]
                agrees = True
                for existing_field, candidate_value in (
                    ("mal_id", candidate.mal_id),
                    ("anidb_id", candidate.anidb_id),
                    ("anilist_id", candidate.anilist_id),
                    ("kitsu_id", candidate.kitsu_id),
                    ("tvdb_id", candidate.tvdb_id),
                ):
                    current = row.get(existing_field)
                    if current is not None and candidate_value is not None and int(current) != candidate_value:
                        agrees = False
                        break
                if candidate.tmdb_id is not None and row.get("tmdb_id") is not None:
                    if candidate.tmdb_id != int(row["tmdb_id"]):
                        agrees = False
                if candidate.tmdb_type and row.get("media_type") and candidate.tmdb_type != row["media_type"]:
                    agrees = False
                if agrees:
                    narrowed.append(index)
            if narrowed:
                return narrowed[0], len(narrowed)
            return None, len(indexes)
        return None, 0


def _conflicts_with(existing: Mapping[str, Any], candidate: AnimeApiEntry) -> bool:
    pairs = (
        ("mal_id", candidate.mal_id),
        ("anidb_id", candidate.anidb_id),
        ("anilist_id", candidate.anilist_id),
        ("kitsu_id", candidate.kitsu_id),
        ("tvdb_id", candidate.tvdb_id),
    )
    for field, value in pairs:
        current = existing.get(field)
        if current is not None and value is not None and int(current) != value:
            return True
    if candidate.tmdb_id is not None:
        current_tmdb = existing.get("tmdb_id")
        if current_tmdb is not None and int(current_tmdb) != candidate.tmdb_id:
            return True
        if candidate.tmdb_type:
            current_type = existing.get("media_type")
            if current_type is not None and str(current_type) != candidate.tmdb_type:
                return True
    return False


def apply_anime_overlays(
    db_rows: Iterable[Mapping[str, Any]],
    api_rows: Sequence[AnimeApiEntry],
    kitsu_rows: Sequence[KitsuImdbEntry],
    trakt_rows: Sequence[TraktAnimeMovie] = (),
) -> Tuple[List[Dict[str, Any]], OverlayStats]:
    """Return safe field updates for existing anime_mappings rows.

    ``db_rows`` need: id, tmdb_id, media_type, mal_id, anidb_id, anilist_id,
    kitsu_id, tvdb_id, and optionally title_imdb_id (joined from titles).
    Only empty fillable fields are returned in updates.  A row matched by
    multiple animeApi entries or contradicting any shared identifier is
    quarantined (skipped) and counted as a conflict.
    """
    stats = OverlayStats()
    index = AnimeApiIndex(api_rows)
    kitsu_by_imdb: Dict[str, set[int]] = {}
    kitsu_by_id: Dict[int, str] = {}
    for item in kitsu_rows:
        kitsu_by_imdb.setdefault(item.imdb_id, set()).add(item.kitsu_id)
        kitsu_by_id.setdefault(item.kitsu_id, item.imdb_id)
    trakt_by_mal: Dict[int, List[TraktAnimeMovie]] = {}
    trakt_by_tmdb: Dict[int, List[TraktAnimeMovie]] = {}
    for item in trakt_rows:
        if item.mal_id is not None:
            trakt_by_mal.setdefault(item.mal_id, []).append(item)
        if item.tmdb_id is not None:
            trakt_by_tmdb.setdefault(item.tmdb_id, []).append(item)

    updates: List[Dict[str, Any]] = []
    for row in db_rows:
        stats.checked += 1
        existing = dict(row)
        candidate_index, matches = index.match(existing)
        chosen: Optional[AnimeApiEntry] = None
        if matches > 1:
            stats.conflicts += 1
            continue
        if candidate_index is not None:
            candidate = api_rows[candidate_index]
            if _conflicts_with(existing, candidate):
                stats.conflicts += 1
                continue
            chosen = candidate

        changes: Dict[str, int] = {}
        if chosen is not None:
            for field, value in (
                ("anidb_id", chosen.anidb_id),
                ("anilist_id", chosen.anilist_id),
                ("kitsu_id", chosen.kitsu_id),
                ("tvdb_id", chosen.tvdb_id),
            ):
                if value is not None and existing.get(field) is None:
                    changes[field] = value

        if existing.get("kitsu_id") is None and existing.get("title_imdb_id"):
            imdb = parse_imdb(existing.get("title_imdb_id"))
            if imdb:
                kitsu_ids = kitsu_by_imdb.get(imdb, set())
                if len(kitsu_ids) == 1:
                    changes.setdefault("kitsu_id", next(iter(kitsu_ids)))
                elif len(kitsu_ids) > 1:
                    stats.kitsu_ambiguous += 1
        if existing.get("kitsu_id") is not None:
            imdb = parse_imdb(existing.get("title_imdb_id"))
            mapped = kitsu_by_id.get(int(existing["kitsu_id"]))
            if imdb and mapped and mapped != imdb:
                # Existing kitsu belongs to another IMDb title; do not build
                # more fields on top of a suspicious row.
                stats.conflicts += 1
                continue

        # Trakt movie data is a second validation layer for movie mappings:
        # count any mismatch between TMDB/MAL and Trakt and never write onto
        # a row whose movie identity contradicts it.
        if existing.get("media_type") == "movie" and existing.get("mal_id") is not None and existing.get("tmdb_id") is not None:
            mal = int(existing["mal_id"])
            tmdb = int(existing["tmdb_id"])
            trakt_conflict = any(
                t.tmdb_id is not None and t.tmdb_id != tmdb
                for t in trakt_by_mal.get(mal, [])
            ) or any(
                t.mal_id is not None and t.mal_id != mal
                for t in trakt_by_tmdb.get(tmdb, [])
            )
            if trakt_conflict:
                stats.trakt_conflicts += 1
                continue

        if changes:
            for field in changes:
                stats.filled[field] = int(stats.filled.get(field, 0)) + 1
            stats.updated_rows += 1
            updates.append({"id": int(existing["id"]), **changes})

    return updates, stats
