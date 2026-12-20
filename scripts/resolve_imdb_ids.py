#!/usr/bin/env python3
"""Resolve missing or stale IMDb ids from the official IMDb datasets.

The existing ``imdb_dataset_worker`` only keeps ``title.akas`` rows for titles
that already have an IMDb id, so it cannot discover a new id.  This resolver
uses the same public datasets differently:

1. select recent Russian titles (or another target set) from the database;
2. stream ``title.akas`` and collect candidate tconsts for their titles;
3. stream ``title.basics`` and keep type/year/title metadata for candidates;
4. replace a missing/stale id only when one candidate wins unambiguously.

No paid API is used.  Ambiguous matches are reported and left untouched.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import gzip
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, DefaultDict, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cache_invalidation import invalidate_title_caches  # noqa: E402
from mapping_validation import normalize_title, title_similarity  # noqa: E402
from imdb_dataset import dataset_is_fresh, next_run_at, next_weekday_run_at  # noqa: E402
from worker_runtime import await_with_stop, catch_up_due, install_stop_handlers, sleep_or_stop  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

DATASET_BASE_URL = os.environ["IMDB_DATASET_BASE_URL"].rstrip("/")
DATASET_DIR = Path(os.environ["IMDB_DATASET_RESOLVER_DIR"])
IMDB_ID_RE = re.compile(r"^tt\d{5,12}$")
YEAR_RE = re.compile(r"^\d{4}$")

MOVIE_TYPES = {"movie", "tvMovie", "video", "tvSpecial", "tvMiniSeries"}
TV_TYPES = {"tvSeries", "tvMiniSeries", "tvMovie", "tvSpecial", "tvShort"}
TYPE_RANK = {
    "movie": {"movie": 0, "tvMovie": 1, "video": 2, "tvSpecial": 3, "tvMiniSeries": 4, "short": 5, "tvShort": 6},
    "tv": {"tvSeries": 0, "tvMiniSeries": 1, "tvMovie": 2, "tvSpecial": 3, "tvShort": 4},
}

BASICS_URL = f"{DATASET_BASE_URL}/title.basics.tsv.gz"
AKAS_URL = f"{DATASET_BASE_URL}/title.akas.tsv.gz"
BASICS_MIN_BYTES = 100_000_000
AKAS_MIN_BYTES = 100_000_000
RUN_AT = os.environ["IMDB_DATASET_RESOLVER_RUN_AT"]
TIMEZONE = os.environ["IMDB_DATASET_RESOLVER_TIMEZONE"]
WEEKDAY = max(0, min(6, int(os.environ["IMDB_DATASET_RESOLVER_WEEKDAY"])))
MIN_YEAR = int(os.environ["IMDB_DATASET_RESOLVER_MIN_YEAR"])
COUNTRY = os.environ["IMDB_DATASET_RESOLVER_COUNTRY"]
POPULAR_LIMIT = max(0, int(os.environ["IMDB_DATASET_RESOLVER_POPULAR_LIMIT"]))
DAILY_RUN_AT = os.environ["IMDB_DATASET_RESOLVER_DAILY_RUN_AT"]
DAILY_LIMIT = max(0, int(os.environ["IMDB_DATASET_RESOLVER_DAILY_LIMIT"]))
DAILY_MIN_YEAR = max(0, int(os.environ["IMDB_DATASET_RESOLVER_DAILY_MIN_YEAR"]))
RECHECK_DAYS = max(1, int(os.environ["IMDB_DATASET_RESOLVER_RECHECK_DAYS"]))
DATASET_MAX_AGE_HOURS = max(1.0, float(os.environ["IMDB_DATASET_RESOLVER_MAX_AGE_HOURS"]))
KEEP_AKAS = os.environ["IMDB_DATASET_RESOLVER_KEEP_AKAS"].strip().lower() in (
    "1", "true", "yes", "on",
)


def _text(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text or None


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _imdb(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if IMDB_ID_RE.match(text) else None


def _year(value: Any) -> Optional[int]:
    text = str(value or "").strip()
    return int(text) if YEAR_RE.match(text) else None


def _type_matches(media_type: str, title_type: Optional[str], runtime: Optional[int] = None) -> bool:
    if not title_type:
        return False
    if media_type == "movie":
        if title_type in MOVIE_TYPES:
            return True
        if title_type in ("short", "tvShort"):
            # A TMDB runtime of 0 means unknown; keep the candidate and let
            # title/year/uniqueness decide.
            return runtime is None or runtime <= 40
        return False
    if media_type == "tv":
        return title_type in TV_TYPES
    return False


def _type_rank(media_type: str, title_type: Optional[str]) -> int:
    return TYPE_RANK.get(media_type, {}).get(title_type or "", 99)


async def download(
    session: aiohttp.ClientSession,
    url: str,
    dest: Path,
    min_bytes: int,
    force: bool = False,
    max_age_hours: float = 12.0,
) -> None:
    if not force and dataset_is_fresh(dest, min_bytes, max_age_hours):
        age_hours = (time.time() - dest.stat().st_mtime) / 3600.0
        print(f"reuse {dest} ({dest.stat().st_size} bytes, {age_hours:.1f}h old)", flush=True)
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    started = time.monotonic()
    async with session.get(url, headers={"User-Agent": "kino-api-imdb-resolver/1.0", "Accept-Encoding": "identity"}) as response:
        response.raise_for_status()
        written = 0
        with part.open("wb") as handle:
            async for chunk in response.content.iter_chunked(1 << 20):
                if chunk:
                    handle.write(chunk)
                    written += len(chunk)
    if written < min_bytes:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{url}: downloaded {written} bytes, expected at least {min_bytes}")
    part.replace(dest)
    print(f"downloaded {dest} ({written} bytes) in {time.monotonic() - started:.1f}s", flush=True)


def iter_tsv(path: Path, expected: Sequence[str]) -> Iterable[List[str]]:
    with gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="") as handle:
        header = handle.readline().rstrip("\r\n").split("\t")
        if tuple(header[: len(expected)]) != tuple(expected):
            raise RuntimeError(f"{path}: unexpected header {header!r}")
        for line in handle:
            yield line.rstrip("\r\n").split("\t")


async def load_targets(
    pool: asyncpg.Pool,
    min_year: int,
    country: str,
    limit: int = 0,
    missing_only: bool = False,
    exclude_country: str = "",
    queue: bool = False,
    recheck_days: int = 0,
    ids: Optional[Sequence[int]] = None,
) -> List[Dict[str, Any]]:
    params: List[Any] = [min_year]
    conditions = ["tmdb_status='done'", "year >= $1"]
    if country:
        params.append(country)
        conditions.append(f"countries_ru ILIKE '%' || ${len(params)} || '%'")
    if exclude_country:
        params.append(exclude_country)
        conditions.append(f"countries_ru NOT ILIKE '%' || ${len(params)} || '%'")
    if missing_only:
        conditions.append("(imdb_id IS NULL OR imdb_id = '')")
    if queue:
        if recheck_days > 0:
            params.append(int(recheck_days))
            conditions.append(
                f"(imdb_search_checked_at IS NULL OR imdb_search_checked_at < "
                f"NOW() - (${len(params)}::int * INTERVAL '1 day'))"
            )
        else:
            conditions.append("imdb_search_checked_at IS NULL")
    else:
        conditions.append("(imdb_id IS NULL OR imdb_id = '' OR imdb_id ~ '^tt[0-9]{5,12}$')")
    if ids:
        params.append(list(ids))
        conditions.append(f"id = ANY(${len(params)}::bigint[])")
    sql = f"""
        SELECT id, media_type, title_ru, title_en, original_title, year, runtime, imdb_id
        FROM titles
        WHERE {' AND '.join(conditions)}
        ORDER BY COALESCE(votes_tmdb, 0) DESC, COALESCE(popularity, 0) DESC NULLS LAST, id
    """
    if limit > 0:
        params.append(limit)
        sql += f" LIMIT ${len(params)}"
    rows = await pool.fetch(sql, *params)
    return [dict(row) for row in rows]


def target_titles(row: Dict[str, Any]) -> Set[str]:
    values = set()
    for key in ("title_ru", "title_en", "original_title"):
        value = normalize_title(row.get(key))
        if value:
            values.add(value)
    return values


def basics_type_matches(media_type: str, title_type: Optional[str], runtime: Optional[int]) -> bool:
    return _type_matches(media_type, title_type, runtime)


def current_alias_matches(row: Dict[str, Any], current: str, alias_candidates: Dict[str, Set[str]]) -> bool:
    for title in target_titles(row):
        if current in alias_candidates.get(title, set()):
            return True
    return False


def current_title_matches(row: Dict[str, Any], meta: Dict[str, Any]) -> bool:
    latin_titles = [
        value for value in (row.get("title_en"), row.get("original_title"))
        if value and re.search(r"[A-Za-z]", str(value))
    ]
    if not latin_titles:
        return True
    return max(
        title_similarity(latin_titles[0], meta.get("primary")),
        title_similarity(latin_titles[0], meta.get("original")),
        title_similarity(latin_titles[-1], meta.get("primary")),
        title_similarity(latin_titles[-1], meta.get("original")),
    ) >= 0.35


async def mark_search_checked(pool: asyncpg.Pool, targets: List[Dict[str, Any]]) -> None:
    """Move attempted rows to the back of the missing-id search queue."""
    if not targets:
        return
    await pool.execute(
        """
        UPDATE titles AS i
        SET imdb_search_checked_at = NOW()
        FROM unnest($1::bigint[], $2::text[]) AS t(id, media_type)
        WHERE i.id = t.id AND i.media_type = t.media_type
        """,
        [int(row["id"]) for row in targets],
        [str(row["media_type"]) for row in targets],
    )


async def resolve(
    pool: asyncpg.Pool,
    targets: List[Dict[str, Any]],
    basics_path: Path,
    akas_path: Path,
    dry_run: bool,
    clear_invalid: bool,
) -> Tuple[int, int, int, int, int, int, int, List[Dict[str, Any]]]:
    title_to_rows: DefaultDict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in targets:
        for title in target_titles(row):
            title_to_rows[title].append(row)
    target_titles_set = set(title_to_rows)
    target_imdb_ids = {row["imdb_id"] for row in targets if _imdb(row.get("imdb_id"))}

    alias_candidates: DefaultDict[str, Set[str]] = defaultdict(set)
    direct_candidates: DefaultDict[str, Set[str]] = defaultdict(set)
    basics: Dict[str, Dict[str, Any]] = {}

    # Pass 1: aliases that exactly match a target title.
    rows = 0
    for parts in iter_tsv(akas_path, ("titleId", "ordering", "title", "region", "language")):
        rows += 1
        if len(parts) < 5:
            continue
        tconst = _imdb(parts[0])
        if not tconst:
            continue
        title = _text(parts[2])
        if not title:
            continue
        normalized = normalize_title(title)
        if normalized and normalized in target_titles_set:
            alias_candidates[normalized].add(tconst)
        if rows % 5_000_000 == 0:
            print(f"akas rows {rows:,}", flush=True)

    candidate_tconsts = {tconst for values in alias_candidates.values() for tconst in values}

    # Pass 2: current metadata for known ids and candidates.
    row_count = 0
    for parts in iter_tsv(
        basics_path,
        ("tconst", "titleType", "primaryTitle", "originalTitle", "isAdult", "startYear", "endYear", "runtimeMinutes", "genres"),
    ):
        row_count += 1
        if len(parts) < 9:
            continue
        tconst = _imdb(parts[0])
        if not tconst:
            continue
        title_type = _text(parts[1])
        primary = normalize_title(parts[2])
        original = normalize_title(parts[3])
        start_year = _year(parts[5])
        relevant = bool(
            tconst in target_imdb_ids
            or tconst in candidate_tconsts
            or (primary and primary in target_titles_set)
            or (original and original in target_titles_set)
        )
        if not relevant:
            continue
        basics[tconst] = {
            "type": title_type,
            "primary": primary,
            "original": original,
            "startYear": start_year,
            "endYear": _year(parts[6]),
            "runtime": _int(parts[7]),
            "adult": parts[4] == "1",
        }
        if primary in target_titles_set:
            direct_candidates[primary].add(tconst)
        if original and original in target_titles_set:
            direct_candidates[original].add(tconst)
        if row_count % 2_000_000 == 0:
            print(f"basics rows {row_count:,}", flush=True)

    def describe(candidate: str) -> Dict[str, Any]:
        meta = basics.get(candidate) or {}
        return {
            "candidate_title": meta.get("primary") or meta.get("original") or "",
            "candidate_type": meta.get("type") or "",
            "candidate_year": meta.get("startYear") or "",
        }

    filled = replaced = valid = invalid = ambiguous = cleared = owned = 0
    report_rows = []
    for row in targets:
        current = _imdb(row.get("imdb_id"))
        current_meta = basics.get(current) if current else None
        if current and current_meta and not current_meta["adult"]:
            year = row.get("year")
            start_year = current_meta["startYear"]
            end_year = current_meta.get("endYear") or start_year
            year_ok = (
                year is not None
                and start_year is not None
                and start_year - 1 <= int(year) <= end_year + 1
            )
            if (
                basics_type_matches(row["media_type"], current_meta["type"], row.get("runtime"))
                and (
                    current_title_matches(row, current_meta)
                    or current_alias_matches(row, current, alias_candidates)
                )
                and year_ok
            ):
                valid += 1
                continue
        if current:
            invalid += 1

        candidates: Set[str] = set()
        for title in target_titles(row):
            candidates |= alias_candidates.get(title, set())
            candidates |= direct_candidates.get(title, set())

        scored = []
        for tconst in candidates:
            meta = basics.get(tconst)
            if not meta or meta["adult"]:
                continue
            if not basics_type_matches(row["media_type"], meta["type"], row.get("runtime")):
                continue
            year = row.get("year")
            if year is not None:
                if meta["startYear"] is None:
                    continue
                diff = abs(int(year) - int(meta["startYear"]))
                if diff > 1:
                    continue
            else:
                diff = 99
            titles = target_titles(row)
            exact = 1 if (meta["primary"] in titles or meta["original"] in titles) else 0
            scored.append((diff, -exact, _type_rank(row["media_type"], meta["type"]), tconst))
        scored.sort()

        if not scored:
            if current and clear_invalid and current_meta is not None and not dry_run:
                await pool.execute(
                    "UPDATE titles SET imdb_id=NULL, rating_imdb=NULL, votes_imdb=NULL, updated_at=NOW() "
                    "WHERE id=$1 AND media_type=$2 AND imdb_id=$3",
                    row["id"],
                    row["media_type"],
                    current,
                )
                await invalidate_title_caches(pool, row["media_type"], int(row["id"]), credits=True)
                cleared += 1
                report_rows.append({**row, "action": "cleared", "candidate": ""})
            continue

        best = scored[0]
        if len(scored) > 1 and scored[1][:3] == best[:3]:
            ambiguous += 1
            candidate = best[3] if len(best) > 3 else ""
            report_rows.append({**row, "action": "ambiguous", "candidate": candidate, **describe(candidate)})
            continue
        chosen = best[3]
        if chosen == current:
            valid += 1
            continue
        if dry_run:
            if current:
                replaced += 1
            else:
                filled += 1
            report_rows.append({**row, "action": "dry_run", "candidate": chosen, **describe(chosen)})
            continue
        owner = await pool.fetchval(
            "SELECT 1 FROM titles WHERE imdb_id=$1 AND NOT (id=$2 AND media_type=$3) LIMIT 1",
            chosen, row["id"], row["media_type"],
        )
        if owner:
            owned += 1
            report_rows.append({**row, "action": "already_owned", "candidate": chosen, **describe(chosen)})
            continue
        if current:
            await pool.execute(
                "UPDATE titles SET imdb_id=$1, rating_imdb=NULL, votes_imdb=NULL, omdb_ratings=NULL, updated_at=NOW() WHERE id=$2 AND media_type=$3 AND imdb_id=$4",
                chosen,
                row["id"],
                row["media_type"],
                current,
            )
            owner = await pool.fetchval(
                "SELECT 1 FROM titles WHERE imdb_id=$1 AND NOT (id=$2 AND media_type=$3) LIMIT 1",
                current,
                row["id"],
                row["media_type"],
            )
            old_meta = basics.get(current)
            if not owner and old_meta is None:
                await pool.execute(
                    "INSERT INTO imdb_id_aliases(old_id,new_id,source) VALUES ($1,$2,'imdb_dataset_resolver') ON CONFLICT DO NOTHING",
                    current,
                    chosen,
                )
            await invalidate_title_caches(pool, row["media_type"], int(row["id"]), credits=True)
            replaced += 1
        else:
            await pool.execute(
                "UPDATE titles SET imdb_id=$1, updated_at=NOW() WHERE id=$2 AND media_type=$3 AND (imdb_id IS NULL OR imdb_id='')",
                chosen,
                row["id"],
                row["media_type"],
            )
            await invalidate_title_caches(pool, row["media_type"], int(row["id"]), credits=True)
            filled += 1
        report_rows.append({**row, "action": "replaced" if current else "filled", "candidate": chosen, **describe(chosen)})
    return filled, replaced, valid, invalid, ambiguous, cleared, owned, report_rows


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=3,
        server_settings={"application_name": "imdb-id-resolver"},
    )
    try:
        targets = await load_targets(
            pool, args.min_year, args.country, args.limit, args.missing_only,
            args.exclude_country, args.queue, args.recheck_days, args.ids
        )
        print(
            f"targets: {len(targets)} (min_year={args.min_year}, country={args.country!r}, "
            f"missing_only={args.missing_only}, queue={args.queue}, "
            f"exclude_country={args.exclude_country!r}, "
            f"recheck_days={args.recheck_days})",
            flush=True,
        )
        if not targets:
            return 0
        DATASET_DIR.mkdir(parents=True, exist_ok=True)
        basics_path = DATASET_DIR / "title.basics.tsv.gz"
        akas_path = DATASET_DIR / "title.akas.tsv.gz"
        timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=300)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            await download(
                session, BASICS_URL, basics_path, BASICS_MIN_BYTES,
                args.force, DATASET_MAX_AGE_HOURS,
            )
            await download(
                session, AKAS_URL, akas_path, AKAS_MIN_BYTES,
                args.force, DATASET_MAX_AGE_HOURS,
            )
        filled, replaced, valid, invalid, ambiguous, cleared, owned, report_rows = await resolve(
            pool, targets, basics_path, akas_path, args.dry_run, args.clear_invalid
        )
        if not args.dry_run:
            await mark_search_checked(pool, targets)
        print(
            f"result: filled={filled} replaced={replaced} valid={valid} invalid={invalid} "
            f"ambiguous={ambiguous} cleared={cleared} owned={owned}",
            flush=True,
        )
        if args.report:
            with open(args.report, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=[
                    "id", "media_type", "title_ru", "year", "imdb_id", "action",
                    "candidate", "candidate_title", "candidate_type", "candidate_year",
                ])
                writer.writeheader()
                for row in report_rows:
                    writer.writerow({key: row.get(key, "") for key in writer.fieldnames})
            print(f"report: {args.report}", flush=True)
        if not args.keep_files:
            basics_path.unlink(missing_ok=True)
            # ``title.akas.tsv.gz`` is shared with imdb_dataset_worker.  Keep
            # it by default so the weekly worker can reuse the daily resolver
            # download instead of fetching the same 500 MB again.
            if not KEEP_AKAS:
                akas_path.unlink(missing_ok=True)
        return 0
    finally:
        await pool.close()


def russian_args() -> argparse.Namespace:
    return argparse.Namespace(
        min_year=MIN_YEAR,
        country=COUNTRY,
        limit=0,
        missing_only=False,
        exclude_country="",
        queue=False,
        recheck_days=0,
        ids=None,
        dry_run=False,
        force=False,
        keep_files=True,
        report="/tmp/imdb_resolver.csv",
        clear_invalid=False,
    )


def daily_args(limit: int) -> argparse.Namespace:
    """All missing titles, all countries, 1980+ for now.

    TMDB does not have an IMDb id for every title, so the daily pass must not
    be limited to non-Russian cards.  The 1980+ floor keeps the budget on the
    most-used catalog; older titles can be enabled later by setting
    ``IMDB_DATASET_RESOLVER_DAILY_MIN_YEAR=0``.  Rows that were searched and
    found no match come back after ``RECHECK_DAYS`` because the public IMDb
    datasets gain titles and aliases over time.
    """
    return argparse.Namespace(
        min_year=DAILY_MIN_YEAR,
        country="",
        limit=limit,
        missing_only=True,
        exclude_country="",
        queue=True,
        recheck_days=RECHECK_DAYS,
        ids=None,
        dry_run=False,
        force=False,
        keep_files=True,
        report="/tmp/imdb_resolver_daily.csv",
        clear_invalid=False,
    )


async def daemon() -> int:
    stop = install_stop_handlers()

    async def run_kind(kind: str) -> None:
        if kind == "daily":
            await await_with_stop(run(daily_args(DAILY_LIMIT)), stop)
            return
        await await_with_stop(run(russian_args()), stop)
        # The daily pass now covers every missing title, so the weekly
        # popular batch is only needed when the daily pass is disabled.
        if not stop.is_set() and DAILY_LIMIT == 0 and POPULAR_LIMIT > 0:
            await await_with_stop(run(daily_args(POPULAR_LIMIT)), stop)

    now = datetime.now(timezone.utc)
    if DAILY_LIMIT > 0 and catch_up_due(now, DAILY_RUN_AT, TIMEZONE, None):
        print(f"IMDb resolver daily catch-up ({DAILY_RUN_AT} {TIMEZONE})", flush=True)
        try:
            await run_kind("daily")
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
    elif catch_up_due(now, RUN_AT, TIMEZONE, None, weekday=WEEKDAY):
        print(f"IMDb resolver weekly catch-up ({RUN_AT} {TIMEZONE})", flush=True)
        try:
            await run_kind("weekly")
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()

    while not stop.is_set():
        now = datetime.now(timezone.utc)
        events = [(next_weekday_run_at(now, RUN_AT, TIMEZONE, WEEKDAY), "weekly")]
        if DAILY_LIMIT > 0:
            events.append((next_run_at(now, DAILY_RUN_AT, TIMEZONE), "daily"))
        next_at, kind = min(events)
        print(f"next IMDb resolver run: {next_at.isoformat()} ({kind}, {TIMEZONE})", flush=True)
        if await sleep_or_stop(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()), stop):
            break
        if stop.is_set():
            break
        try:
            await run_kind(kind)
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Resolve IMDb ids from the official datasets")
    parser.add_argument("--min-year", type=int, default=MIN_YEAR)
    parser.add_argument("--country", default="Россия", help="Empty string means all countries")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--missing-only", action="store_true", help="Only rows without an IMDb id")
    parser.add_argument("--exclude-country", default="", help="Skip rows whose countries_ru contains this value")
    parser.add_argument("--queue", action="store_true", help="Only rows not yet searched")
    parser.add_argument(
        "--recheck-days", type=int, default=RECHECK_DAYS,
        help="Re-search a missing id after this many days (0 disables rechecks)",
    )
    parser.add_argument("--ids", default="", help="Comma-separated TMDB ids for a targeted repair")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--clear-invalid", action="store_true", help="Clear a current id that is invalid and has no replacement")
    parser.add_argument("--force", action="store_true", help="Download datasets again")
    parser.add_argument("--keep-files", action="store_true")
    parser.add_argument("--report", default="/tmp/imdb_resolver.csv")
    parser.add_argument("--daemon", action="store_true", help="Run weekly at IMDB_DATASET_RESOLVER_RUN_AT")
    args = parser.parse_args()
    args.ids = [int(value) for value in args.ids.split(",") if value.strip().isdigit()]
    if args.daemon:
        sys.exit(asyncio.run(daemon()))
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
