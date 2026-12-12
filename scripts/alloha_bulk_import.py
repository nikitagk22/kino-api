#!/usr/bin/env python3
"""Import the complete Alloha/Apbugall ``/v2/movies`` catalog.

The catalog is the provider's full movie/serial table, including records that
have no TMDB id.  The importer is deliberately conservative:

* it only fills ``kp_id`` when the existing row has none;
* it never rewrites an existing external id;
* it rejects a candidate whose IMDb/TMDB id or title/year/type disagrees with
  the row it matched;
* it never writes Kinopoisk/IMDb ratings: the catalog has no vote counts and
  the database trigger clears ratings without votes anyway.

Rows without a TMDB id are inserted under ``-kp_id`` (the same technical-key
scheme as the daily updater).  When a TMDB id exists and that row is absent, the
TMDB id is used as the primary key.  A dry run performs the lookups and writes
the report but never touches ``titles``.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import html
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from image_validation import valid_image_url  # noqa: E402
from imdb_dataset import next_weekday_run_at  # noqa: E402
from mapping_validation import normalize_title, title_similarity  # noqa: E402

CATALOG_URL = os.environ["APBUGALL_CATALOG_URL"].rstrip("/")
APBUGALL_TOKEN = os.environ["APBUGALL_TOKEN"].strip()
DEFAULT_RPS = 2.0
RUN_AT = os.environ["ALLOHA_RUN_AT"]
TIMEZONE = os.environ["ALLOHA_TIMEZONE"]
WEEKDAY = max(0, min(6, int(os.environ["ALLOHA_WEEKDAY"])))

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

TITLE_SIMILARITY_THRESHOLD = 0.86
YEAR_TOLERANCE = 1
IMDB_RE = re.compile(r"^tt\d{5,12}$")
CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
LATIN_RE = re.compile(r"[A-Za-z]")

CATEGORY_MEDIA_TYPES = {
    "movie": "movie",
    "anime": "movie",
    "documentary": "movie",
    "serial": "tv",
    "anime-serial": "tv",
    "tv-show": "tv",
}

# Report action names.  ``would_*`` is used by --dry-run.
FILLED_KP = "filled_kp"
INSERTED_KP_ONLY = "inserted_kp_only"
IMDB_MISMATCH = "imdb_mismatch"
TMDB_MISMATCH = "tmdb_mismatch"
DUPLICATE_KP = "duplicate_kp"
SKIPPED = "skipped"
INVALID_POSTER = "invalid_poster"
WOULD_FILL_KP = "would_fill_kp"
WOULD_INSERT_KP_ONLY = "would_insert_kp_only"

REPORT_FIELDS = [
    "page",
    "name",
    "original_name",
    "year",
    "media_type",
    "tmdb_id",
    "kp_id",
    "imdb_id",
    "db_id",
    "db_media_type",
    "action",
    "reason",
    "poster_status",
    "poster_action",
]

LOOKUP_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year,
       kp_id, imdb_id, kp_status, mapping_status
FROM titles
WHERE (id = $1 AND media_type = $2)
   OR (kp_id = $3)
   OR (imdb_id = $4)
"""

FILL_KP_SQL = """
UPDATE titles AS target
SET kp_id = $1,
    kp_status = 'done',
    mapping_status = 'verified',
    mapping_conflict = NULL,
    mapping_checked_at = NOW(),
    kp_year = $2::smallint,
    kp_images = CASE
        WHEN $3::jsonb <> '{}'::jsonb
            THEN COALESCE(target.kp_images, '{}'::jsonb) || $3::jsonb
        ELSE target.kp_images
    END,
    voiceovers = $6::jsonb,
    alloha_voiceovers_checked_at = NOW(),
    updated_at = NOW()
WHERE target.id = $4
  AND target.media_type = $5
  AND target.kp_id IS NULL
  AND NOT EXISTS (
      SELECT 1
      FROM titles AS owner
      WHERE owner.kp_id = $1
        AND (owner.id, owner.media_type) IS DISTINCT FROM
            (target.id, target.media_type)
  )
"""

INSERT_KP_ONLY_SQL = """
INSERT INTO titles (
    id, media_type, title_ru, title_en, original_title, year,
    genres_ru, countries_ru, kp_id, imdb_id, kp_year, kp_images,
    apbugall_poster_path, voiceovers, tmdb_status, apbugall_status, kp_status,
    mapping_status, mapping_conflict, mapping_checked_at, updated_at,
    alloha_voiceovers_checked_at
) VALUES (
    $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $13::smallint, $11::jsonb,
    $12, $14::jsonb, 'done', 'done', 'done', 'verified', NULL, NOW(), NOW(), NOW()
)
RETURNING kp_id, imdb_id
"""

# The BEFORE INSERT trigger clears a duplicate kp_id silently instead of
# raising.  If that happens, remove the just-created conflict row.
CLEANUP_CONFLICT_SQL = """
DELETE FROM titles AS target
WHERE target.id = $1
  AND target.media_type = $2
  AND target.kp_id IS NULL
  AND target.mapping_conflict = 'duplicate_kp'
"""


class RateLimiter:
    """Simple monotonic clock limiter shared by all page requests."""

    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        if self.interval <= 0:
            return
        async with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay:
            await asyncio.sleep(delay)


# ---------------------------------------------------------------------------
# Pure parsing / validation helpers
# ---------------------------------------------------------------------------


def _text(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = html.unescape(value).strip()
    return text or None


def _join_text(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, list):
        parts: List[str] = []
        for entry in value:
            if isinstance(entry, str):
                part = _text(entry)
            elif isinstance(entry, dict):
                part = _text(entry.get("name") or entry.get("title"))
            else:
                part = None
            if part:
                parts.append(part)
        return ", ".join(parts) or None
    return None


def _positive_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _year_value(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 1800 <= number <= 2200 else None


def _imdb_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text if IMDB_RE.match(text) else None


def has_cyrillic(value: Optional[str]) -> bool:
    return bool(value and CYRILLIC_RE.search(value))


def is_latin(value: Optional[str]) -> bool:
    if not value or has_cyrillic(value):
        return False
    return bool(LATIN_RE.search(value))


def category_media_type(slug: Any) -> Optional[str]:
    if not isinstance(slug, str):
        return None
    return CATEGORY_MEDIA_TYPES.get(slug.strip().lower())


def voiceover_names(raw_translations: Any) -> List[str]:
    """Unique dubbing names from one Alloha card, preserving provider order."""
    if not isinstance(raw_translations, list):
        return []
    names: List[str] = []
    seen: set[str] = set()
    for translation in raw_translations:
        if not isinstance(translation, dict):
            continue
        name = _text(translation.get("name"))
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def parse_item(raw: Any) -> Optional[Dict[str, Any]]:
    """Normalize one catalog record, or return ``None`` when unusable."""
    if not isinstance(raw, dict):
        return None

    category = raw.get("category") if isinstance(raw.get("category"), dict) else {}
    media_type = category_media_type(category.get("slug"))
    if not media_type:
        return None

    name = _text(raw.get("name"))
    original_name = _text(raw.get("original_name"))
    alternative_name = _text(raw.get("alternative_name"))
    if not any((name, original_name, alternative_name)):
        return None

    ids = raw.get("ids") if isinstance(raw.get("ids"), dict) else {}
    kp_id = _positive_int(ids.get("kp"))
    tmdb_id = _positive_int(ids.get("tmdb"))
    imdb_id = _imdb_value(ids.get("imdb"))

    titles = [value for value in (name, original_name, alternative_name) if value]
    title_ru = next((value for value in titles if has_cyrillic(value)), None)
    title_en = next((value for value in titles if is_latin(value)), None)
    original_title = original_name or alternative_name or name

    raw_poster = _text(raw.get("poster"))
    poster = valid_image_url(raw_poster)
    if poster:
        poster_status = "ok"
    elif raw_poster:
        poster_status = "invalid"
    else:
        poster_status = "missing"

    return {
        "name": name,
        "original_name": original_name,
        "alternative_name": alternative_name,
        "title_ru": title_ru,
        "title_en": title_en,
        "original_title": original_title,
        "year": _year_value(raw.get("year")),
        "media_type": media_type,
        "category_slug": str(category.get("slug") or "").strip().lower(),
        "kp_id": kp_id,
        "tmdb_id": tmdb_id,
        "imdb_id": imdb_id,
        "genre": _join_text(raw.get("genre")),
        "country": _join_text(raw.get("country")),
        "poster": poster,
        "poster_status": poster_status,
        "poster_invalid": poster_status == "invalid",
        "voiceovers": voiceover_names(raw.get("translations")),
    }


def insert_id(item: Dict[str, Any]) -> Optional[int]:
    """Return the primary key for a new card, or ``None`` without a KP id."""
    if item.get("tmdb_id"):
        return int(item["tmdb_id"])
    if item.get("kp_id"):
        return -int(item["kp_id"])
    return None


def _kp_images_payload(item: Dict[str, Any]) -> str:
    poster = valid_image_url(item.get("poster"))
    values = {"poster": poster} if poster else {}
    return json.dumps(values, ensure_ascii=False)


def build_fill_params(
    item: Dict[str, Any], row: Optional[Dict[str, Any]] = None
) -> Tuple[Any, ...]:
    """Parameters for ``FILL_KP_SQL``.

    The update must target the row that was actually matched.  A negative
    technical-key row can be found by IMDb while the incoming item also has a
    TMDB id; using the incoming TMDB id there would update zero rows.
    """
    if row is not None and row.get("id") is not None:
        target_id: Optional[int] = _row_int(row.get("id"))
        target_type = str(row.get("media_type") or item["media_type"])
    else:
        target_id = int(item["tmdb_id"]) if item.get("tmdb_id") else None
        target_type = str(item["media_type"])
    return (
        int(item["kp_id"]),
        item.get("year"),
        _kp_images_payload(item),
        target_id,
        target_type,
        json.dumps(item.get("voiceovers") or [], ensure_ascii=False),
    )


def build_insert_params(item: Dict[str, Any]) -> Tuple[Any, ...]:
    """Parameters for ``INSERT_KP_ONLY_SQL``."""
    target_id = insert_id(item)
    if target_id is None:
        raise ValueError("an insert requires a KP id or a TMDB id")
    return (
        target_id,
        str(item["media_type"]),
        item.get("title_ru"),
        item.get("title_en"),
        item.get("original_title"),
        item.get("year"),
        item.get("genre"),
        item.get("country"),
        int(item["kp_id"]),
        item.get("imdb_id"),
        _kp_images_payload(item),
        valid_image_url(item.get("poster")),
        item.get("year"),
        json.dumps(item.get("voiceovers") or [], ensure_ascii=False),
    )


def page_has_more(payload: Any) -> bool:
    """Honor ``meta.has_more`` first and fall back to ``links.next``."""
    if not isinstance(payload, dict):
        return False
    meta = payload.get("meta")
    if isinstance(meta, dict) and meta.get("has_more") is not None:
        return bool(meta.get("has_more"))
    links = payload.get("links")
    if isinstance(links, dict):
        return bool(links.get("next"))
    return False


def _titles(values: List[Optional[str]]) -> List[str]:
    result: List[str] = []
    for value in values:
        normalized = normalize_title(value)
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def best_title_similarity(row: Dict[str, Any], item: Dict[str, Any]) -> float:
    row_titles = _titles([
        row.get("title_ru"), row.get("title_en"), row.get("original_title"),
    ])
    incoming_titles = _titles([
        item.get("name"), item.get("original_name"), item.get("alternative_name"),
    ])
    best = 0.0
    for left in row_titles:
        for right in incoming_titles:
            if left == right:
                return 1.0
            best = max(best, title_similarity(left, right))
    return best


def validate_title_year(
    row: Dict[str, Any],
    item: Dict[str, Any],
    *,
    title_threshold: float = TITLE_SIMILARITY_THRESHOLD,
    year_tolerance: int = YEAR_TOLERANCE,
) -> Tuple[bool, str]:
    """Check type, year and normalized title of a matched row."""
    row_type = str(row.get("media_type") or "")
    item_type = str(item.get("media_type") or "")
    if row_type != item_type:
        return False, f"type_mismatch:{row_type}!={item_type}"

    row_year = _year_value(row.get("year"))
    item_year = _year_value(item.get("year"))
    if row_year is not None and item_year is not None:
        if abs(row_year - item_year) > year_tolerance:
            return False, f"year_mismatch:{row_year}!={item_year}"

    row_has_title = any(
        row.get(key) for key in ("title_ru", "title_en", "original_title")
    )
    item_has_title = any(
        item.get(key) for key in ("name", "original_name", "alternative_name")
    )
    if row_has_title and item_has_title:
        similarity = best_title_similarity(row, item)
        if similarity < title_threshold:
            return False, f"title_mismatch:{similarity:.2f}"

    return True, ""


# ---------------------------------------------------------------------------
# HTTP pagination
# ---------------------------------------------------------------------------


async def fetch_page(
    session: Any,
    page: int,
    *,
    url: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    limiter: Optional[RateLimiter] = None,
    timeout: int = 30,
    attempts: int = 3,
) -> Optional[Dict[str, Any]]:
    target = url or CATALOG_URL
    for attempt in range(max(1, attempts)):
        if limiter is not None:
            await limiter.wait()
        try:
            async with session.get(
                target,
                params={"page": page},
                headers=headers,
                timeout=timeout,
            ) as response:
                status = int(getattr(response, "status", 0))
                if status == 200:
                    payload = await response.json(content_type=None)
                    return payload if isinstance(payload, dict) else None
                if status in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                return None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - network errors are reported as a stop
            if attempt + 1 >= attempts:
                return None
            await asyncio.sleep(1.0 * (attempt + 1))
    return None


async def iter_pages(
    fetch_page_fn: Callable[[int], Awaitable[Optional[Dict[str, Any]]]],
    *,
    start_page: int = 1,
    max_pages: int = 0,
):
    """Yield ``(page_number, payload)`` until has_more/links.next says stop."""
    page = max(1, int(start_page))
    pages_read = 0
    while max_pages <= 0 or pages_read < max_pages:
        payload = await fetch_page_fn(page)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return
        yield page, payload
        pages_read += 1
        if not page_has_more(payload):
            return
        page += 1


# ---------------------------------------------------------------------------
# Database logic
# ---------------------------------------------------------------------------


async def find_rows(pool: Any, item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Find every row that owns one of the incoming external ids."""
    records = await pool.fetch(
        LOOKUP_SQL,
        item.get("tmdb_id"),
        item["media_type"],
        item.get("kp_id"),
        item.get("imdb_id"),
    )
    rows: List[Dict[str, Any]] = []
    seen = set()
    for record in records:
        row = dict(record)
        key = (str(row.get("id")), str(row.get("media_type")))
        if key not in seen:
            seen.add(key)
            rows.append(row)
    return rows


def _row_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def classify_existing(
    row: Dict[str, Any], item: Dict[str, Any]
) -> Tuple[str, str]:
    """Return the action for an existing row before any write.

    The order matters: a conflicting external id is reported as such even when
    the row also happens to be missing a KP id.
    """
    row_imdb = _imdb_value(row.get("imdb_id"))
    item_imdb = _imdb_value(item.get("imdb_id"))
    if row_imdb and item_imdb and row_imdb != item_imdb:
        return IMDB_MISMATCH, f"imdb:{row_imdb}!={item_imdb}"

    row_id = _row_int(row.get("id"))
    item_tmdb = item.get("tmdb_id")
    if row_id is not None and row_id > 0 and item_tmdb and row_id != int(item_tmdb):
        return TMDB_MISMATCH, f"tmdb:{row_id}!={item_tmdb}"

    valid, reason = validate_title_year(row, item)
    if not valid:
        return SKIPPED, reason

    row_kp = _row_int(row.get("kp_id"))
    item_kp = _row_int(item.get("kp_id"))
    if row_kp is not None:
        if item_kp is not None and row_kp != item_kp:
            return DUPLICATE_KP, f"kp_taken:{row_kp}!={item_kp}"
        return SKIPPED, "already_mapped"
    if not item_kp:
        return SKIPPED, "no_kp"

    return FILLED_KP, "row_missing_kp"


def _record_get(record: Any, key: str) -> Any:
    try:
        return record[key]
    except (KeyError, IndexError, TypeError):
        return getattr(record, key, None)


def _is_unique_violation(error: BaseException) -> bool:
    error_class = getattr(asyncpg, "UniqueViolationError", None)
    if isinstance(error_class, type) and isinstance(error, error_class):
        return True
    return type(error).__name__ == "UniqueViolationError"


def _conflict_action(error: BaseException) -> Tuple[str, str]:
    if _is_unique_violation(error):
        if "imdb" in str(error).lower():
            return SKIPPED, "duplicate_imdb"
        return DUPLICATE_KP, "duplicate_kp"
    return SKIPPED, f"db_error:{type(error).__name__}"


UPDATE_VOICEOVERS_SQL = """
UPDATE titles
SET voiceovers = $3::jsonb,
    alloha_voiceovers_checked_at = NOW(),
    updated_at = CASE
      WHEN voiceovers IS DISTINCT FROM $3::jsonb THEN NOW()
      ELSE updated_at
    END
WHERE id = $1 AND media_type = $2
"""


async def update_voiceovers(
    pool: Any, item: Dict[str, Any], row: Dict[str, Any], dry_run: bool = False
) -> None:
    if dry_run:
        return
    await pool.execute(
        UPDATE_VOICEOVERS_SQL,
        row.get("id"),
        row.get("media_type"),
        json.dumps(item.get("voiceovers") or [], ensure_ascii=False),
    )


async def fill_existing_kp(
    pool: Any,
    item: Dict[str, Any],
    dry_run: bool,
    row: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    if dry_run:
        return WOULD_FILL_KP, "row_missing_kp"
    try:
        status = await pool.execute(FILL_KP_SQL, *build_fill_params(item, row))
    except Exception as error:  # noqa: BLE001 - report and continue with the page
        return _conflict_action(error)
    if str(status) == "UPDATE 1":
        return FILLED_KP, "row_missing_kp"
    return SKIPPED, "not_updated"


async def insert_kp_only(
    pool: Any, item: Dict[str, Any], dry_run: bool
) -> Tuple[str, str]:
    if dry_run:
        return WOULD_INSERT_KP_ONLY, "no_existing_row"
    try:
        record = await pool.fetchrow(INSERT_KP_ONLY_SQL, *build_insert_params(item))
    except Exception as error:  # noqa: BLE001 - unique/trigger errors are reported
        return _conflict_action(error)

    if record is None:
        return DUPLICATE_KP, "insert_conflict"
    if _record_get(record, "kp_id") is None:
        # The duplicate-id trigger cleared the KP id.  Remove the newly created
        # row instead of leaving a title-only conflict card behind.
        try:
            await pool.execute(
                CLEANUP_CONFLICT_SQL,
                build_insert_params(item)[0],
                item["media_type"],
            )
        except Exception:  # noqa: BLE001 - the insert result is already reported
            pass
        return DUPLICATE_KP, "duplicate_kp_trigger"

    reason = ""
    if item.get("imdb_id") and _record_get(record, "imdb_id") is None:
        reason = "duplicate_imdb_cleared"
    return INSERTED_KP_ONLY, reason


def _report_base(item: Dict[str, Any], page: int) -> Dict[str, Any]:
    return {
        "page": page,
        "name": item.get("name") or "",
        "original_name": item.get("original_name") or "",
        "year": item.get("year") or "",
        "media_type": item.get("media_type") or "",
        "tmdb_id": item.get("tmdb_id") or "",
        "kp_id": item.get("kp_id") or "",
        "imdb_id": item.get("imdb_id") or "",
        "db_id": "",
        "db_media_type": "",
        "action": "",
        "reason": "",
        "poster_status": item.get("poster_status") or "",
        "poster_action": INVALID_POSTER if item.get("poster_invalid") else "",
    }


async def process_item(
    pool: Any,
    item: Dict[str, Any],
    *,
    dry_run: bool = False,
    only_missing_kp: bool = False,
    page: int = 0,
) -> Dict[str, Any]:
    report = _report_base(item, page)
    rows = await find_rows(pool, item)

    if len(rows) > 1:
        report["db_id"] = ",".join(str(row.get("id")) for row in rows)
        report["db_media_type"] = ",".join(
            str(row.get("media_type")) for row in rows
        )
        report["action"] = DUPLICATE_KP
        report["reason"] = "multiple_owner_rows"
        return report

    if rows:
        row = rows[0]
        report["db_id"] = row.get("id", "")
        report["db_media_type"] = row.get("media_type", "")
        action, reason = classify_existing(row, item)
        if action == FILLED_KP:
            action, reason = await fill_existing_kp(pool, item, dry_run, row)
        elif action == SKIPPED and reason == "already_mapped":
            await update_voiceovers(pool, item, row, dry_run)
        report["action"] = action
        report["reason"] = reason
        return report

    if only_missing_kp:
        report["action"] = SKIPPED
        report["reason"] = "no_existing_row"
        return report
    if not item.get("kp_id"):
        report["action"] = SKIPPED
        report["reason"] = "no_kp"
        return report

    action, reason = await insert_kp_only(pool, item, dry_run)
    report["action"] = action
    report["reason"] = reason
    return report


def _raw_report(raw: Any, page: int, reason: str) -> Dict[str, Any]:
    if isinstance(raw, dict):
        category = raw.get("category") if isinstance(raw.get("category"), dict) else {}
        ids = raw.get("ids") if isinstance(raw.get("ids"), dict) else {}
        return {
            "page": page,
            "name": _text(raw.get("name")) or "",
            "original_name": _text(raw.get("original_name")) or "",
            "year": raw.get("year") or "",
            "media_type": category_media_type(category.get("slug")) or "",
            "tmdb_id": ids.get("tmdb") or "",
            "kp_id": ids.get("kp") or "",
            "imdb_id": ids.get("imdb") or "",
            "db_id": "",
            "db_media_type": "",
            "action": SKIPPED,
            "reason": reason,
            "poster_status": "",
            "poster_action": "",
        }
    return {
        "page": page, "name": "", "original_name": "", "year": "",
        "media_type": "", "tmdb_id": "", "kp_id": "", "imdb_id": "",
        "db_id": "", "db_media_type": "", "action": SKIPPED,
        "reason": reason, "poster_status": "", "poster_action": "",
    }


# ---------------------------------------------------------------------------
# CLI runner
# ---------------------------------------------------------------------------


async def run(
    args: argparse.Namespace,
    *,
    pool: Any = None,
    session: Any = None,
    fetch_page_fn: Optional[Callable[[int], Awaitable[Optional[Dict[str, Any]]]]] = None,
) -> int:
    token = (getattr(args, "token", None) or APBUGALL_TOKEN).strip()
    if fetch_page_fn is None and not token:
        print("APBUGALL_TOKEN is not set", file=sys.stderr, flush=True)
        return 2

    rps = float(getattr(args, "rps", DEFAULT_RPS) or 0)
    limiter = RateLimiter(rps)
    base_url = (getattr(args, "base_url", None) or CATALOG_URL).rstrip("/")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    start_page = max(1, int(getattr(args, "start_page", 1)))
    max_pages = max(0, int(getattr(args, "pages", 0)))
    limit = max(0, int(getattr(args, "limit", 0)))
    only_missing_kp = bool(getattr(args, "only_missing_kp", False))
    dry_run = bool(getattr(args, "dry_run", False))
    report_path = getattr(args, "report", "") or ""

    own_pool = pool is None
    own_session = session is None and fetch_page_fn is None
    report_handle = None
    counts: Counter[str] = Counter()
    processed = 0
    pages_read = 0

    if own_pool:
        pool = await asyncpg.create_pool(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
            min_size=1,
            max_size=2,
            server_settings={"application_name": "alloha-bulk-import"},
        )
    if own_session:
        session = aiohttp.ClientSession()

    if fetch_page_fn is not None:
        fetch = fetch_page_fn
    else:
        async def fetch(page: int) -> Optional[Dict[str, Any]]:
            return await fetch_page(
                session,
                page,
                url=base_url,
                headers=headers,
                limiter=limiter,
            )

    def emit(report: Dict[str, Any]) -> None:
        if report_handle is not None:
            writer.writerow({key: report.get(key, "") for key in REPORT_FIELDS})
            report_handle.flush()

    try:
        if report_path:
            report_handle = open(report_path, "w", newline="", encoding="utf-8")
        writer = csv.DictWriter(report_handle, fieldnames=REPORT_FIELDS) if report_handle else None
        if writer is not None:
            writer.writeheader()
            report_handle.flush()

        async for page_number, payload in iter_pages(
            fetch, start_page=start_page, max_pages=max_pages
        ):
            pages_read += 1
            for raw in payload.get("data") or []:
                if limit and processed >= limit:
                    break
                processed += 1
                item = parse_item(raw)
                if item is None:
                    counts[SKIPPED] += 1
                    emit(_raw_report(raw, page_number, "invalid_item"))
                    continue

                try:
                    report = await process_item(
                        pool,
                        item,
                        dry_run=dry_run,
                        only_missing_kp=only_missing_kp,
                        page=page_number,
                    )
                except Exception as error:  # noqa: BLE001 - keep the full scan alive
                    counts["errors"] += 1
                    report = _report_base(item, page_number)
                    report["action"] = SKIPPED
                    report["reason"] = f"db_error:{type(error).__name__}"
                counts[report["action"]] += 1
                if item.get("poster_invalid"):
                    counts[INVALID_POSTER] += 1
                emit(report)
                print(
                    f"[{report['action']}] {item['media_type']} "
                    f"tmdb={item.get('tmdb_id') or '-'} kp={item.get('kp_id') or '-'} "
                    f"{item.get('name') or item.get('original_name') or ''}"
                    + (f" ({report['reason']})" if report.get("reason") else ""),
                    flush=True,
                )
            if limit and processed >= limit:
                break
    except Exception as error:  # noqa: BLE001 - a failed page must not lose the report
        counts["errors"] += 1
        print(f"catalog import stopped: {error!r}", file=sys.stderr, flush=True)
    finally:
        if report_handle is not None:
            report_handle.close()
        if own_session and session is not None:
            await session.close()
        if own_pool and pool is not None:
            await pool.close()

    print(
        "result: "
        f"filled_kp={counts[FILLED_KP]} "
        f"inserted_kp_only={counts[INSERTED_KP_ONLY]} "
        f"imdb_mismatch={counts[IMDB_MISMATCH]} "
        f"tmdb_mismatch={counts[TMDB_MISMATCH]} "
        f"duplicate_kp={counts[DUPLICATE_KP]} "
        f"skipped={counts[SKIPPED]} "
        f"invalid_poster={counts[INVALID_POSTER]} "
        f"would_fill_kp={counts[WOULD_FILL_KP]} "
        f"would_insert_kp_only={counts[WOULD_INSERT_KP_ONLY]} "
        f"errors={counts['errors']} "
        f"pages={pages_read} items={processed}"
        + (" (dry run)" if dry_run else ""),
        flush=True,
    )
    if report_path:
        print(f"report: {report_path}", flush=True)
    return 0


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_weekday_run_at(
            datetime.now(timezone.utc), RUN_AT, TIMEZONE, WEEKDAY
        )
        print(f"next Alloha catalog: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"Alloha catalog failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import the full Alloha/Apbugall /v2/movies catalog"
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="maximum catalog items to process (0 = no limit)",
    )
    parser.add_argument(
        "--pages", type=int, default=0,
        help="maximum pages to read (0 = follow has_more/links.next)",
    )
    parser.add_argument("--start-page", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", default="", help="CSV report path")
    parser.add_argument(
        "--rps", type=float, default=DEFAULT_RPS,
        help="catalog requests per second (default 2)",
    )
    parser.add_argument(
        "--only-missing-kp", action="store_true",
        help="only fill kp_id on existing rows; never insert new cards",
    )
    parser.add_argument(
        "--base-url", default=CATALOG_URL,
        help="catalog endpoint (default APBUGALL_CATALOG_URL)",
    )
    parser.add_argument("--daemon", action="store_true", help="Run weekly")
    args = parser.parse_args()
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
