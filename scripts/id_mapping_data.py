"""Pure parsing/merging for external ID datasets (DINS + Wikidata).

The worker only needs these mappings to fill missing ``titles.tvdb_id`` and
``titles.tvmaze_id``.  Keeping the data rules dependency-free makes them easy
to unit-test and prevents a malformed upstream CSV from ever touching the
database before it has been validated.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

IMDB_RE = re.compile(r"^tt[0-9]{5,12}$")
MAX_BIGINT = 2 ** 63 - 1
ID_FIELDS: Tuple[str, ...] = ("imdb_id", "tmdb_id", "tvdb_id", "tvmaze_id")
MEDIA_FIELDS: Dict[str, Tuple[str, ...]] = {
    "movie": ("imdb_id", "tmdb_id", "tvdb_id"),
    "tv": ID_FIELDS,
}
FILLABLE_FIELDS: Dict[str, Tuple[str, ...]] = {
    "movie": (),
    "tv": ("tvdb_id", "tvmaze_id"),
}

HEADER_ALIASES: Dict[str, str] = {
    "imdb_id": "imdb_id",
    "imdbid": "imdb_id",
    "imdb": "imdb_id",
    "tmdb_id": "tmdb_id",
    "tmdbid": "tmdb_id",
    "tmdb": "tmdb_id",
    "tvdb_id": "tvdb_id",
    "tvdbid": "tvdb_id",
    "tvmaze_id": "tvmaze_id",
    "tvmazeid": "tvmaze_id",
    "tvmaze": "tvmaze_id",
}


@dataclass(frozen=True)
class MappingRecord:
    imdb_id: Optional[str] = None
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    tvmaze_id: Optional[int] = None


@dataclass
class ParsedMappings:
    rows: List[MappingRecord]
    invalid: int
    media_type: str


@dataclass
class MergeStats:
    primary_rows: int = 0
    backfilled_rows: int = 0
    total_rows: int = 0
    conflicts: int = 0
    filled_tvdb: int = 0
    filled_tvmaze: int = 0
    quarantined_tvdb: int = 0
    quarantined_tvmaze: int = 0

    def as_dict(self) -> Dict[str, int]:
        return {
            "primary_rows": self.primary_rows,
            "backfilled_rows": self.backfilled_rows,
            "total_rows": self.total_rows,
            "conflicts": self.conflicts,
            "filled_tvdb": self.filled_tvdb,
            "filled_tvmaze": self.filled_tvmaze,
            "quarantined_tvdb": self.quarantined_tvdb,
            "quarantined_tvmaze": self.quarantined_tvmaze,
        }


def parse_imdb_id(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text if IMDB_RE.fullmatch(text) else None


def parse_external_numeric(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]+", text):
        return None
    number = int(text)
    return number if 0 < number <= MAX_BIGINT else None


def _header_field(value: str) -> Optional[str]:
    key = re.sub(r"[^a-z0-9_]", "", value.strip().lower())
    return HEADER_ALIASES.get(key)


def parse_mapping_csv(text: str, media_type: str) -> ParsedMappings:
    """Parse and validate one mapping CSV.

    A row is accepted only when every populated ID column is valid and at
    least one ID is present.  Invalid rows are counted and skipped as a whole
    so partially parsed IDs never create a false mapping.
    """
    if media_type not in MEDIA_FIELDS:
        raise ValueError(f"unsupported media_type: {media_type}")
    allowed = set(MEDIA_FIELDS[media_type])
    source_text = text.lstrip("\ufeff")
    reader = csv.reader(io.StringIO(source_text))
    try:
        header = next(reader)
    except StopIteration:
        return ParsedMappings([], 0, media_type)
    columns: Dict[str, int] = {}
    for index, name in enumerate(header):
        field = _header_field(name)
        if field and field in allowed and field not in columns:
            columns[field] = index
    if not columns:
        raise ValueError("mapping CSV has no recognized ID columns")

    rows: List[MappingRecord] = []
    invalid = 0
    for values in reader:
        if not values or all(not value.strip() for value in values):
            continue
        if len(values) != len(header):
            invalid += 1
            continue
        parsed: Dict[str, Any] = {}
        valid = True
        has_id = False
        for field, index in columns.items():
            raw = values[index].strip()
            if not raw:
                continue
            if field == "imdb_id":
                value: Any = parse_imdb_id(raw)
            else:
                value = parse_external_numeric(raw)
            if value is None:
                valid = False
                break
            parsed[field] = value
            has_id = True
        if not valid or not has_id:
            invalid += 1
            continue
        rows.append(MappingRecord(
            imdb_id=parsed.get("imdb_id"),
            tmdb_id=parsed.get("tmdb_id"),
            tvdb_id=parsed.get("tvdb_id"),
            tvmaze_id=parsed.get("tvmaze_id") if media_type == "tv" else None,
        ))
    return ParsedMappings(rows, invalid, media_type)


def _value(row: MappingRecord, field: str) -> Any:
    return getattr(row, field, None)


def _has_any(row: Mapping[str, Any], fields: Sequence[str]) -> bool:
    return any(row.get(field) is not None for field in fields)


def merge_mappings(
    media_type: str,
    primary: Iterable[MappingRecord],
    backfill: Iterable[MappingRecord],
) -> Tuple[List[Dict[str, Any]], MergeStats]:
    """Merge dataset rows with conflict rejection and limited backfill.

    Mirrors the validated mapping practice: the primary dataset owns rows and
    all their IDs.  A backfill row may only fill explicitly allow-listed empty
    fields on a single unambiguous primary row; rows matching several owners
    or disagreeing with an existing ID are rejected and counted as conflicts.
    Never copying a conflicting ID is more valuable than maximum coverage.
    """
    if media_type not in MEDIA_FIELDS:
        raise ValueError(f"unsupported media_type: {media_type}")
    fields = MEDIA_FIELDS[media_type]
    fillable = FILLABLE_FIELDS[media_type]
    rows: List[Dict[str, Any]] = []
    blocked: List[set[str]] = []
    owners: Dict[str, Dict[Any, int]] = {field: {} for field in fields}
    stats = MergeStats()

    for record in primary:
        row: Dict[str, Any] = {}
        indexed = False
        for field in fields:
            value = _value(record, field)
            if value is None:
                continue
            if value not in owners[field]:
                row[field] = value
                owners[field][value] = len(rows)
                indexed = True
        if indexed:
            rows.append(row)
            blocked.append(set())
    stats.primary_rows = len(rows)

    # Wikidata is a series-only backfill.  Movie rows are owned by DINS and
    # never import or overwrite anything from the Wikidata file.
    if media_type != "tv":
        stats.total_rows = len(rows)
        return rows, stats

    for record in backfill:
        target: Optional[int] = None
        matches = 0
        for field in fields:
            value = _value(record, field)
            if value is None:
                continue
            owner = owners[field].get(value)
            if owner is None or owner == target:
                continue
            target = owner
            matches += 1
        if matches == 0:
            row = {}
            for field in fields:
                value = _value(record, field)
                if value is not None:
                    row[field] = value
                    owners[field][value] = len(rows)
            if row:
                rows.append(row)
                blocked.append(set())
            stats.backfilled_rows += 1
            continue
        if target is None:
            continue
        if matches > 1:
            stats.conflicts += 1
            continue
        current = rows[target]
        disagreements = [
            field for field in fields
            if _value(record, field) is not None
            and current.get(field) is not None
            and _value(record, field) != current.get(field)
        ]
        if disagreements:
            stats.conflicts += 1
            # Neither source is trusted for a disputed identifier: remove the
            # primary value as well and never fill it from a later backfill row.
            for field in disagreements:
                if field in fillable and current.get(field) is not None:
                    current.pop(field, None)
                    blocked[target].add(field)
                    if field == "tvdb_id":
                        stats.quarantined_tvdb += 1
                    elif field == "tvmaze_id":
                        stats.quarantined_tvmaze += 1
            continue
        for field in fillable:
            value = _value(record, field)
            if field in blocked[target]:
                continue
            if value is not None and current.get(field) is None:
                current[field] = value
                owners[field][value] = target
                if field == "tvdb_id":
                    stats.filled_tvdb += 1
                elif field == "tvmaze_id":
                    stats.filled_tvmaze += 1
    stats.total_rows = len(rows)
    return rows, stats


def stage_rows_for_db(rows: Iterable[Mapping[str, Any]], media_type: str) -> List[Tuple[str, Optional[str], Optional[int], Optional[int], Optional[int]]]:
    """Convert merged rows to tuples for the temporary staging table."""
    result = []
    for row in rows:
        result.append((
            media_type,
            row.get("imdb_id"),
            row.get("tmdb_id"),
            row.get("tvdb_id"),
            row.get("tvmaze_id"),
        ))
    return result
