#!/usr/bin/env python3
"""Validate unverified Kinopoisk ids against Alloha ``/v2/movies/kp/{id}``.

Alloha is used only as an independent anchor: it must return the same KP id
(or list it in ``kp_alternative``), and for TMDB-backed rows the TMDB id must
match.  An existing IMDb id must not conflict.  The script never changes a
KP id; it only promotes an existing, matching mapping to ``verified`` and
fills the year/IMDb/poster fields that Alloha provides.

This is deliberately a standalone worker: no SSH session or interactive
commands are required.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_run_at  # noqa: E402
from scripts.alloha_bulk_import import (  # noqa: E402
    APBUGALL_TOKEN,
    RateLimiter,
    parse_item,
    validate_title_year,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
DETAILS_URL = os.environ["APBUGALL_DETAILS_URL"].rstrip("/")
DEFAULT_LIMIT = max(1, int(os.environ["ALLOHA_VALIDATE_LIMIT"]))
RPS = max(0.5, float(os.environ["ALLOHA_VALIDATE_RPS"]))
RUN_AT = os.environ["ALLOHA_VALIDATE_RUN_AT"]
TIMEZONE = os.environ["ALLOHA_VALIDATE_TIMEZONE"]

TARGETS_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year,
       imdb_id, kp_id, mapping_status
FROM titles
WHERE kp_id IS NOT NULL
  AND kp_id > 0
  AND COALESCE(mapping_status, '') <> 'verified'
ORDER BY (kp_id >= 15000000) DESC, popularity DESC NULLS LAST, id
LIMIT $1
"""

UPDATE_SQL = """
UPDATE titles
SET mapping_status='verified',
    kp_status='done',
    mapping_conflict=NULL,
    mapping_checked_at=NOW(),
    kp_year=COALESCE(kp_year, $2::smallint),
    imdb_id=COALESCE(NULLIF(imdb_id, ''), $3),
    kp_images=CASE
      WHEN $4::jsonb <> '{}'::jsonb
        THEN COALESCE(kp_images, '{}'::jsonb) || $4::jsonb
      ELSE kp_images
    END,
    voiceovers=$7::jsonb,
    alloha_voiceovers_checked_at=NOW(),
    updated_at=NOW()
WHERE id=$1 AND media_type=$5 AND kp_id=$6
"""

REPORT_FIELDS = ["id", "media_type", "title", "year", "kp_id", "action", "reason"]


def card_kp_ids(data: Dict[str, Any]) -> set[int]:
    ids = data.get("ids") if isinstance(data.get("ids"), dict) else {}
    result = set()
    for value in [ids.get("kp"), *(ids.get("kp_alternative") or [])]:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            result.add(number)
    return result


def validate_card(row: Dict[str, Any], data: Dict[str, Any]) -> tuple[bool, str]:
    """Check Alloha's card against an existing local KP id."""
    kp_id = int(row["kp_id"])
    if kp_id not in card_kp_ids(data):
        return False, "kp_id_not_in_card"

    ids = data.get("ids") if isinstance(data.get("ids"), dict) else {}
    card_imdb = str(ids.get("imdb") or "").strip().casefold()
    row_imdb = str(row.get("imdb_id") or "").strip().casefold()
    if row_imdb and card_imdb and row_imdb != card_imdb:
        return False, f"imdb_mismatch:{row_imdb}!={card_imdb}"

    item = parse_item(data)
    if item is None:
        return False, "unparsable_card"

    card_tmdb = item.get("tmdb_id")
    if row["id"] > 0 and card_tmdb is not None:
        if int(card_tmdb) != int(row["id"]):
            return False, f"tmdb_mismatch:{card_tmdb}!={row['id']}"
        # The TMDB id is the strongest anchor; title may be localized.
        return True, "tmdb_match"

    valid, reason = validate_title_year(row, item)
    if not valid:
        return False, reason
    return True, "title_year"


async def fetch_card(
    session: aiohttp.ClientSession,
    kp_id: int,
    token: str,
    limiter: RateLimiter,
) -> Optional[Dict[str, Any]]:
    await limiter.wait()
    try:
        async with session.get(
            f"{DETAILS_URL}/kp/{kp_id}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=20,
        ) as response:
            if response.status != 200:
                return None
            payload = await response.json(content_type=None)
            data = payload.get("data") if isinstance(payload, dict) else None
            return data if isinstance(data, dict) else None
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return None


async def run(args: argparse.Namespace) -> int:
    token = (getattr(args, "token", None) or APBUGALL_TOKEN).strip()
    if not token:
        print("APBUGALL_TOKEN is not set", file=sys.stderr, flush=True)
        return 2
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "validate-kp-alloha"},
    )
    limiter = RateLimiter(RPS)
    counts: Dict[str, int] = {
        "rows": 0, "verified": 0, "skipped": 0, "missing": 0, "errors": 0,
    }
    report_handle = None
    writer = None
    try:
        rows = [dict(row) for row in await pool.fetch(TARGETS_SQL, int(args.limit))]
        counts["rows"] = len(rows)
        print(f"targets: {len(rows)}", flush=True)
        if args.report:
            report_handle = open(args.report, "w", newline="", encoding="utf-8")
            writer = csv.DictWriter(report_handle, fieldnames=REPORT_FIELDS)
            writer.writeheader()
            report_handle.flush()
        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for position, row in enumerate(rows, 1):
                data = await fetch_card(session, int(row["kp_id"]), token, limiter)
                if data is None:
                    counts["missing"] += 1
                    action, reason = "missing", "no_alloha_card"
                else:
                    ok, reason = validate_card(row, data)
                    if not ok:
                        counts["skipped"] += 1
                        action = "skipped"
                    else:
                        item = parse_item(data) or {}
                        images = json.dumps(
                            {"poster": item.get("poster")} if item.get("poster") else {},
                            ensure_ascii=False,
                        )
                        voiceovers = json.dumps(item.get("voiceovers") or [], ensure_ascii=False)
                        if args.dry_run:
                            counts["verified"] += 1
                            action = "would_verify"
                        else:
                            await pool.execute(
                                UPDATE_SQL,
                                row["id"], item.get("year"), item.get("imdb_id"),
                                images, row["media_type"], row["kp_id"], voiceovers,
                            )
                            counts["verified"] += 1
                            action = "verified"
                if writer is not None:
                    writer.writerow({
                        "id": row["id"], "media_type": row["media_type"],
                        "title": row["title_ru"] or row["title_en"] or "",
                        "year": row["year"] or "", "kp_id": row["kp_id"],
                        "action": action, "reason": reason,
                    })
                    report_handle.flush()
                if position % 100 == 0:
                    print(f"progress {position}/{len(rows)}: {counts}", flush=True)
    finally:
        if report_handle is not None:
            report_handle.close()
        await pool.close()
    print("result: " + json.dumps(counts, ensure_ascii=False), flush=True)
    return 0


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next Alloha KP validation: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"Alloha KP validation failed: {error!r}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
