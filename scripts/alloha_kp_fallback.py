#!/usr/bin/env python3
"""Fill base card fields from Alloha for Kinopoisk ids >= 15,000,000.

The unofficial Kinopoisk API rejects this range with a hard 400
(``kinopoisk id should be less than 15000000``), while Alloha/Apbugall returns
valid base metadata for the same id.  This worker only fills the fields that
Alloha actually has: title, original title, description, poster, genres,
countries, ratings, age/MPAA, runtime, taglines and premieres.  KP-specific
facts/awards/relations/videos stay unavailable for this id range.

The compact payload is stored in ``titles.alloha_details`` without
iframe URLs, tokens or translations.  Recheck is every 7 days by default.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cache_invalidation import invalidate_title_caches  # noqa: E402
from imdb_dataset import next_run_at  # noqa: E402
from text_validation import clean_text, has_cyrillic, russian_text  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

DETAILS_URL = os.environ["APBUGALL_DETAILS_URL"].rstrip("/")
TOKEN = (os.environ["APBUGALL_TOKEN"] or "").strip()
DEFAULT_LIMIT = max(1, int(os.environ["ALLOHA_FALLBACK_LIMIT"]))
RECHECK_DAYS = max(1, int(os.environ["ALLOHA_FALLBACK_RECHECK_DAYS"]))
RPS = max(0.5, float(os.environ["ALLOHA_FALLBACK_RPS"]))
RUN_AT = os.environ["ALLOHA_FALLBACK_RUN_AT"]
TIMEZONE = os.environ["ALLOHA_FALLBACK_TIMEZONE"]
KP_ID_FLOOR = 15_000_000
LATIN_RE = re.compile(r"[A-Za-z]")

AGE_RATINGS = {"age18": "18+", "age16": "16+", "age12": "12+", "age6": "6+", "age0": "0+"}
MPAA_RATINGS = {
    "g": "G",
    "pg": "PG",
    "pg13": "PG-13",
    "pg-13": "PG-13",
    "r": "R",
    "nc17": "NC-17",
    "nc-17": "NC-17",
    "x": "X",
    "nr": "NR",
}

TARGETS_SQL = """
SELECT id, media_type, kp_id, title_ru, original_title, year, popularity
FROM titles
WHERE kp_id >= 15000000
  AND tmdb_status IN ('done', 'ignored')
  AND (
    $4::boolean
    OR alloha_checked_at IS NULL
    OR alloha_checked_at < NOW() - make_interval(days => $2::int)
  )
  AND (cardinality($1::bigint[]) = 0 OR id = ANY($1::bigint[]))
ORDER BY popularity DESC NULLS LAST, id
LIMIT $3
"""

UPDATE_SQL = """
UPDATE titles SET
  title_ru = CASE
    WHEN title_ru IS NULL OR btrim(title_ru) = '' OR title_ru !~ '[А-Яа-яЁё]'
      THEN COALESCE($3::text, title_ru)
    ELSE title_ru
  END,
  original_title = COALESCE(NULLIF(original_title, ''), $4::text),
  title_en = COALESCE(NULLIF(title_en, ''), $5::text),
  overview_ru = CASE
    WHEN overview_ru IS NULL OR btrim(overview_ru) = '' OR overview_ru !~ '[А-Яа-яЁё]'
      THEN COALESCE($6::text, overview_ru)
    ELSE overview_ru
  END,
  tagline_ru = CASE
    WHEN tagline_ru IS NULL OR btrim(tagline_ru) = '' OR tagline_ru !~ '[А-Яа-яЁё]'
      THEN COALESCE($7::text, tagline_ru)
    ELSE tagline_ru
  END,
  year = COALESCE(year, $8::integer),
  kp_year = COALESCE(kp_year, $8::integer),
  runtime = CASE
    WHEN runtime IS NULL OR runtime <= 0 THEN COALESCE($9::integer, runtime)
    ELSE runtime
  END,
  genres_ru = CASE
    WHEN genres_ru IS NULL OR btrim(genres_ru) = '' OR genres_ru !~ '[А-Яа-яЁё]'
      THEN COALESCE($10::text, genres_ru)
    ELSE genres_ru
  END,
  countries_ru = CASE
    WHEN countries_ru IS NULL OR btrim(countries_ru) = '' OR countries_ru !~ '[А-Яа-яЁё]'
      THEN COALESCE($11::text, countries_ru)
    ELSE countries_ru
  END,
  age_rating = CASE
    WHEN age_rating IS NULL OR btrim(age_rating) = '' OR age_rating = 'NR'
      OR age_rating ~ '^(G|PG|PG-13|R|NC-17|TV-[A-Z0-9-]+)$'
      THEN $12::text
    ELSE age_rating
  END,
  rating_mpaa = COALESCE($13::text, rating_mpaa),
  rating_kp = COALESCE($14::real, rating_kp),
  rating_imdb = COALESCE($15::real, rating_imdb),
  apbugall_poster_path = COALESCE(NULLIF(apbugall_poster_path, ''), $16::text),
  kp_premiere_world = COALESCE($17::date, kp_premiere_world),
  kp_premiere_ru = COALESCE($18::date, kp_premiere_ru),
  alloha_details = $19::jsonb,
  voiceovers = $20::jsonb,
  alloha_voiceovers_checked_at = NOW(),
  alloha_checked_at = NOW(),
  updated_at = NOW()
WHERE id = $1 AND media_type = $2
"""


class RateLimiter:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(0.1, float(rps))
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay > 0:
            await asyncio.sleep(delay)


def optional_int(value: Any, minimum: int = 0, maximum: Optional[int] = None) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def optional_float(value: Any, minimum: float = 0.0, maximum: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def parse_runtime(value: Any) -> Optional[int]:
    """Alloha returns HH:MM for movies and null/other values for series."""
    if isinstance(value, (int, float)):
        return optional_int(value, 1, 1000)
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if match:
        hours, minutes = int(match.group(1)), int(match.group(2))
        total = hours * 60 + minutes
        return total if 1 <= total <= 1000 else None
    return optional_int(text, 1, 1000)


def parse_age_rating(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        number = optional_int(value, 0, 21)
        return f"{number}+" if number is not None else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.lower() in AGE_RATINGS:
        return AGE_RATINGS[text.lower()]
    if re.fullmatch(r"\d{1,2}\+", text):
        return text
    number = optional_int(text, 0, 21)
    return f"{number}+" if number is not None else None


def normalize_mpaa(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    return MPAA_RATINGS.get(value.strip().lower())


def parse_date(value: Any) -> Optional[date]:
    if not isinstance(value, str):
        return None
    raw = value.strip()[:10]
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def valid_url(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return text


def english_text(value: Any) -> Optional[str]:
    text = clean_text(value)
    if not text or has_cyrillic(text) or not LATIN_RE.search(text):
        return None
    return text


def compact_details(data: Dict[str, Any]) -> Dict[str, Any]:
    """Keep catalog metadata only; never store iframe/translations/token."""
    return {
        "name": clean_text(data.get("name")),
        "original_name": clean_text(data.get("original_name")),
        "alternative_name": clean_text(data.get("alternative_name")),
        "year": optional_int(data.get("year"), 1800, 2200),
        "ids": data.get("ids") if isinstance(data.get("ids"), dict) else {},
        "category": data.get("category") if isinstance(data.get("category"), dict) else None,
        "country": clean_text(data.get("country")),
        "genre": clean_text(data.get("genre")),
        "description": clean_text(data.get("description")),
        "poster": valid_url(data.get("poster")),
        "rating": data.get("rating") if isinstance(data.get("rating"), dict) else {},
        "runtime": clean_text(data.get("runtime")),
        "tagline": clean_text(data.get("tagline")),
        "premiere": data.get("premiere") if isinstance(data.get("premiere"), dict) else {},
        "credits": data.get("credits") if isinstance(data.get("credits"), dict) else {},
        "seasons_count": optional_int(data.get("seasons_count"), 0),
    }


def parse_payload(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    rating = data.get("rating") if isinstance(data.get("rating"), dict) else {}
    premiere = data.get("premiere") if isinstance(data.get("premiere"), dict) else {}
    voiceovers = []
    seen_voiceovers = set()
    for translation in data.get("translations") or []:
        if not isinstance(translation, dict):
            continue
        name = clean_text(translation.get("name"))
        if not name or name in seen_voiceovers:
            continue
        seen_voiceovers.add(name)
        voiceovers.append(name)
    return {
        "title_ru": russian_text(data.get("name")),
        "original_title": clean_text(data.get("original_name")) or clean_text(data.get("name")),
        "title_en": english_text(data.get("original_name")),
        "overview_ru": russian_text(data.get("description")),
        "tagline_ru": russian_text(data.get("tagline")),
        "year": optional_int(data.get("year"), 1800, 2200),
        "runtime": parse_runtime(data.get("runtime")),
        "genres_ru": russian_text(data.get("genre")),
        "countries_ru": russian_text(data.get("country")),
        "age_rating": parse_age_rating(rating.get("age")),
        "rating_mpaa": normalize_mpaa(rating.get("mpaa")),
        "rating_kp": optional_float(rating.get("kp"), 0, 10),
        "rating_imdb": optional_float(rating.get("imdb"), 0, 10),
        "poster_url": valid_url(data.get("poster")),
        "premiere_world": parse_date(premiere.get("world")),
        "premiere_ru": parse_date(premiere.get("ru")),
        "voiceovers": voiceovers,
        "details": compact_details(data),
    }


async def fetch_one(
    session: aiohttp.ClientSession,
    kp_id: int,
) -> Tuple[int, Optional[Dict[str, Any]]]:
    try:
        async with session.get(
            f"{DETAILS_URL}/kp/{int(kp_id)}",
            headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=25),
        ) as response:
            if response.status == 200:
                payload = await response.json(content_type=None)
                data = payload.get("data") if isinstance(payload, dict) else None
                return 200, data if isinstance(data, dict) else None
            return response.status, None
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return 0, None


async def run(args: argparse.Namespace, pool: asyncpg.Pool, session: aiohttp.ClientSession) -> Dict[str, int]:
    rows = await pool.fetch(TARGETS_SQL, list(args.ids), int(args.recheck_days), int(args.limit), bool(args.force))
    print(f"rows: {len(rows)} (limit={args.limit}, dry_run={args.dry_run})", flush=True)
    counts: Dict[str, int] = {
        "checked": 0, "updated": 0, "with_data": 0, "empty": 0,
        "http_404": 0, "http_401": 0, "http_429": 0, "http_error": 0,
        "id_mismatch": 0, "errors": 0,
    }
    limiter = RateLimiter(args.rps)
    for row in rows:
        await limiter.wait()
        status, data = await fetch_one(session, int(row["kp_id"]))
        counts["checked"] += 1
        if status == 401:
            counts["http_401"] += 1
            print("Alloha token rejected; stopping", flush=True)
            break
        if status == 404:
            counts["http_404"] += 1
            data = {}
        elif status == 429:
            counts["http_429"] += 1
            print("Alloha rate limited; stopping", flush=True)
            break
        elif status != 200 and status != 404:
            counts["http_error"] += 1
            print(f"{row['id']}/{row['media_type']} kp={row['kp_id']} http={status}", flush=True)
            continue
        if status == 200 and data is None:
            counts["errors"] += 1
            continue
        if data:
            ids = data.get("ids") if isinstance(data.get("ids"), dict) else {}
            if ids.get("kp") is not None and int(ids["kp"]) != int(row["kp_id"]):
                counts["id_mismatch"] += 1
                print(f"{row['id']}/{row['media_type']} kp={row['kp_id']} id_mismatch={ids.get('kp')}", flush=True)
                continue
            counts["with_data"] += 1
        else:
            counts["empty"] += 1
        parsed = parse_payload(data or {})
        if args.dry_run:
            print(f"would_update {row['id']}/{row['media_type']} kp={row['kp_id']} {parsed.get('title_ru')!r}", flush=True)
            continue
        try:
            await pool.execute(
                UPDATE_SQL,
                row["id"], row["media_type"],
                parsed.get("title_ru"), parsed.get("original_title"), parsed.get("title_en"),
                parsed.get("overview_ru"), parsed.get("tagline_ru"), parsed.get("year"),
                parsed.get("runtime"), parsed.get("genres_ru"), parsed.get("countries_ru"),
                parsed.get("age_rating"), parsed.get("rating_mpaa"),
                parsed.get("rating_kp"), parsed.get("rating_imdb"), parsed.get("poster_url"),
                parsed.get("premiere_world"), parsed.get("premiere_ru"),
                json.dumps(parsed.get("details") or {}, ensure_ascii=False),
                json.dumps(parsed.get("voiceovers") or [], ensure_ascii=False),
            )
            await invalidate_title_caches(pool, row["media_type"], int(row["id"]))
            counts["updated"] += 1
            print(f"updated {row['id']}/{row['media_type']} kp={row['kp_id']} {parsed.get('title_ru')!r}", flush=True)
        except Exception as error:  # noqa: BLE001
            counts["errors"] += 1
            print(f"{row['id']}/{row['media_type']}: {error!r}", flush=True)
    print("result: " + " ".join(f"{key}={value}" for key, value in counts.items()), flush=True)
    return counts


async def run_cycle(args: argparse.Namespace) -> int:
    if not TOKEN:
        print("APBUGALL_TOKEN is required", file=sys.stderr, flush=True)
        return 1
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "alloha-kp-fallback"},
    )
    try:
        async with aiohttp.ClientSession() as session:
            await run(args, pool, session)
    finally:
        await pool.close()
    return 0


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next Alloha KP fallback: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run_cycle(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"Alloha KP fallback failed: {error!r}", flush=True)


def parse_ids(value: str) -> List[int]:
    result = []
    for part in value.replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.append(int(part))
        except ValueError as error:
            raise ValueError(f"invalid id: {part!r}") from error
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Alloha fallback for KP ids >= 15M")
    parser.add_argument("--ids", default="", help="comma-separated TMDB ids")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--rps", type=float, default=RPS)
    parser.add_argument("--recheck-days", type=int, default=RECHECK_DAYS)
    parser.add_argument("--force", action="store_true", help="ignore alloha_checked_at")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--daemon", action="store_true", help="Run daily at ALLOHA_FALLBACK_RUN_AT")
    args = parser.parse_args()
    try:
        args.ids = parse_ids(args.ids)
    except ValueError as error:
        parser.error(str(error))
    args.limit = max(1, int(args.limit))
    args.rps = max(0.1, float(args.rps))
    if args.daemon:
        return asyncio.run(daemon(args))
    return asyncio.run(run_cycle(args))


if __name__ == "__main__":
    sys.exit(main())
