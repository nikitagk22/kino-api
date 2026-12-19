#!/usr/bin/env python3
"""Investigate suspicious TMDB movie/tv ids before changing anything.

The worker fetches the current namespace, the other namespace, /find by IMDb
and /search by title; only a strong match produces an action.  It never
deletes rows.  ``correct_id`` is report-only because changing a primary key can
break children and external links.  Dry-run by default.

Every TMDB title request is ``/{media_type}/{tmdb_id}``; every request is
charged to the shared daily provider budget.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_run_at  # noqa: E402
from provider_budget import budget_status  # noqa: E402
from tmdb_reconcile import (  # noqa: E402
    BudgetExhausted,
    Candidate,
    Decision,
    TmdbClient,
    decide,
    other_type,
)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

TMDB_API_BASE = os.environ["TMDB_API_BASE"].rstrip("/")
TMDB_API_KEY = (os.environ["TMDB_API_KEY"] or "").strip()
TMDB_PROXY = os.environ["TMDB_PROXY"].strip() or None
BUDGET_PROVIDER = os.environ["TMDB_RECONCILE_PROVIDER"]
BUDGET_LIMIT = max(1, int(os.environ["TMDB_RECONCILE_BUDGET"]))
BATCH_SIZE = max(1, int(os.environ["TMDB_RECONCILE_LIMIT"]))
RUN_AT = os.environ["TMDB_RECONCILE_RUN_AT"]
TIMEZONE = os.environ["TMDB_RECONCILE_TIMEZONE"]
ALERT_MOVES = int(os.environ["TMDB_RECONCILE_ALERT_MOVES"])
ALERT_NAMESPACE = int(os.environ["TMDB_RECONCILE_ALERT_NAMESPACE"])
ALERT_FILE = os.environ["TMDB_RECONCILE_ALERT_FILE"]

QUEUE_SQL = """
SELECT id, media_type, title_ru, title_en, original_title, year,
       imdb_id, kp_id, tmdb_status, mapping_status, mapping_conflict
FROM titles
WHERE (
        tmdb_status = 'pending'
        OR (
          tmdb_status = 'failed'
          AND (
            mapping_checked_at IS NULL
            OR mapping_checked_at < NOW() - INTERVAL '30 days'
            OR mapping_conflict LIKE 'recovered_type_dedupe%'
          )
        )
        OR (
          mapping_conflict LIKE 'tmdb_id_namespace_conflict%'
          AND (mapping_checked_at IS NULL OR mapping_checked_at < NOW() - INTERVAL '30 days')
        )
        OR mapping_conflict LIKE 'recovered_type_dedupe%'
        OR (
          mapping_conflict LIKE 'type_conflict_with:%'
          AND (mapping_checked_at IS NULL OR mapping_checked_at < NOW() - INTERVAL '30 days')
        )
      )
  AND ($1::bigint[] IS NULL OR id = ANY($1::bigint[]))
ORDER BY
  (mapping_conflict LIKE 'tmdb_id_namespace_conflict%') DESC,
  (mapping_conflict LIKE 'recovered_type_dedupe%') DESC,
  id
LIMIT $2
"""

CHILD_SQL = """
SELECT EXISTS (SELECT 1 FROM movie_cast WHERE movie_id=$1 AND media_type=$2)
    OR EXISTS (SELECT 1 FROM seasons WHERE tmdb_id=$1 AND media_type=$2)
    OR EXISTS (SELECT 1 FROM skip_timestamps WHERE tmdb_id=$1 AND media_type=$2)
    OR EXISTS (SELECT 1 FROM skip_timestamp_providers WHERE tmdb_id=$1 AND media_type=$2)
    OR EXISTS (SELECT 1 FROM skip_timestamp_cuts WHERE tmdb_id=$1 AND media_type=$2)
    OR EXISTS (SELECT 1 FROM item_title_aliases WHERE tmdb_id=$1 AND media_type=$2)
    OR EXISTS (SELECT 1 FROM anime_mappings WHERE tmdb_id=$1 AND media_type=$2)
"""

FIELDS = [
    "id", "media_type", "title_ru", "year", "imdb_id", "action", "reason",
    "target_media_type", "target_id", "status", "update_requests",
    "investigation_requests", "budget_remaining",
]


async def run(args: argparse.Namespace) -> int:
    if not TMDB_API_KEY:
        raise RuntimeError("TMDB_API_KEY is required")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "tmdb-reconcile"},
    )
    handle = None
    writer = None
    if args.report:
        handle = open(args.report, "w", newline="", encoding="utf-8")
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        handle.flush()
    counts: Dict[str, int] = {}
    stopped = False
    try:
        ids = [int(value) for value in args.ids.split(",") if value.strip().isdigit()] if args.ids else None
        rows = [dict(row) for row in await pool.fetch(QUEUE_SQL, ids, args.limit)]
        print(f"targets: {len(rows)} (budget {BUDGET_LIMIT}/day)", flush=True)
        timeout = aiohttp.ClientTimeout(total=25, connect=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            client = TmdbClient(
                session, TMDB_API_KEY, TMDB_API_BASE, pool,
                provider=BUDGET_PROVIDER, budget_limit=BUDGET_LIMIT,
                proxy=TMDB_PROXY,
            )
            for row in rows:
                try:
                    decision = await investigate(pool, client, row)
                except BudgetExhausted as error:
                    print(f"stopping: {error}", flush=True)
                    counts["budget_exhausted"] = counts.get("budget_exhausted", 0) + 1
                    stopped = True
                    break
                except Exception as error:  # noqa: BLE001
                    traceback.print_exc()
                    counts["error"] = counts.get("error", 0) + 1
                    decision = Decision("error", repr(error))
                try:
                    status = await apply_decision(pool, row, decision, args, client)
                except Exception as error:  # noqa: BLE001
                    traceback.print_exc()
                    counts["error"] = counts.get("error", 0) + 1
                    status = "error"
                    decision = Decision("error", repr(error))
                else:
                    counts[decision.action] = counts.get(decision.action, 0) + 1
                remaining = BUDGET_LIMIT - client.requests
                if writer and handle:
                    writer.writerow({
                        "id": row["id"], "media_type": row["media_type"],
                        "title_ru": row.get("title_ru") or "",
                        "year": row.get("year") or "",
                        "imdb_id": row.get("imdb_id") or "",
                        "action": decision.action, "reason": decision.reason,
                        "target_media_type": decision.target_media_type,
                        "target_id": decision.target_id,
                        "status": status,
                        "update_requests": client.update_requests,
                        "investigation_requests": client.investigation_requests,
                        "budget_remaining": remaining,
                    })
                    handle.flush()
                print(
                    f"{row['id']}/{row['media_type']} -> {decision.action} "
                    f"{decision.target_media_type}/{decision.target_id} ({status})",
                    flush=True,
                )
        budget = await budget_status(pool, BUDGET_PROVIDER)
        print("result:", counts, flush=True)
        alerts = []
        if counts.get("move_type", 0) > ALERT_MOVES:
            alerts.append(
                f"move_type={counts['move_type']} > {ALERT_MOVES}"
            )
        if counts.get("namespace_conflict", 0) > ALERT_NAMESPACE:
            alerts.append(
                f"namespace_conflict={counts['namespace_conflict']} > {ALERT_NAMESPACE}"
            )
        if alerts:
            message = (
                f"{datetime.now(timezone.utc).isoformat()} "
                + "; ".join(alerts)
            )
            print("ALERT:", message, flush=True)
            try:
                with open(ALERT_FILE, "w", encoding="utf-8") as handle:
                    handle.write(message + "\n")
            except OSError:
                traceback.print_exc()
        else:
            try:
                os.unlink(ALERT_FILE)
            except FileNotFoundError:
                pass
        print("requests:", {
            "update": client.update_requests,
            "investigation": client.investigation_requests,
            "total": client.requests,
            "remaining": budget["remaining"] if budget else BUDGET_LIMIT,
        }, flush=True)
        return 1 if stopped else 0
    finally:
        if handle:
            handle.close()
        await pool.close()


async def investigate(pool: asyncpg.Pool, client: TmdbClient, row: Dict[str, Any]) -> Decision:
    media_type = row["media_type"]
    current = await client.title(media_type, int(row["id"]), phase="update")
    if current is not None:
        local = decide(row, current, None, [], [])
        if local.action == "keep":
            return local
    other = await client.title(other_type(media_type), int(row["id"]), phase="investigation")
    find_candidates: List[Candidate] = []
    if row.get("imdb_id"):
        find_candidates = await client.discover_by_imdb(str(row["imdb_id"]))
    search_candidates: List[Candidate] = []
    if not find_candidates and not (other and local_matches(row, other, other_type(media_type))):
        search_candidates = await client.search_titles(row, media_type)
        if not search_candidates:
            search_candidates = await client.search_titles(row, other_type(media_type))
    return decide(row, current, other, find_candidates, search_candidates)


def local_matches(row: Dict[str, Any], data: Dict[str, Any], media_type: str) -> bool:
    from tmdb_reconcile import record_matches
    return record_matches(row, data, media_type)


async def apply_decision(
    pool: asyncpg.Pool,
    row: Dict[str, Any],
    decision: Decision,
    args: argparse.Namespace,
    client: TmdbClient,
) -> str:
    if not args.apply:
        return "dry_run"
    if decision.action == "keep":
        if row["media_type"] == decision.target_media_type and int(row["id"]) == decision.target_id:
            await pool.execute(
                """
                UPDATE titles
                SET tmdb_status='done', mapping_status='verified',
                    mapping_conflict=NULL, mapping_checked_at=NOW(), updated_at=NOW()
                WHERE id=$1 AND media_type=$2
                  AND (mapping_conflict IS NULL OR mapping_conflict NOT LIKE 'recovered_type_dedupe%')
                """,
                row["id"], row["media_type"],
            )
            await clear_cache(pool, row["media_type"], row["id"])
            return "reactivated"
        return "kept"
    if decision.action == "move_type" and args.allow_type_move:
        target_type = decision.target_media_type
        target_exists = await pool.fetchval(
            "SELECT 1 FROM titles WHERE id=$1 AND media_type=$2",
            row["id"], target_type,
        )
        children = await pool.fetchval(CHILD_SQL, row["id"], row["media_type"])
        if target_exists:
            await mark_conflict(pool, row, "target_type_exists")
            return "target_type_exists"
        if children:
            await mark_conflict(pool, row, "move_blocked_by_children")
            return "blocked_by_children"
        status = await pool.execute(
            """
            UPDATE titles
            SET media_type=$3, tmdb_status='done', mapping_status='verified',
                mapping_conflict=NULL, mapping_checked_at=NOW(), updated_at=NOW()
            WHERE id=$1 AND media_type=$2
            """,
            row["id"], row["media_type"], target_type,
        )
        if status == "UPDATE 1":
            await clear_cache(pool, row["media_type"], row["id"])
            await clear_cache(pool, target_type, row["id"])
            return "moved_type"
        return "not_updated"
    if decision.action in ("ambiguous", "unresolved", "namespace_conflict", "correct_id"):
        reason = {
            "ambiguous": "reconcile_ambiguous",
            "unresolved": "reconcile_unresolved",
            "namespace_conflict": "tmdb_id_namespace_conflict",
            "correct_id": f"candidate_tmdb_id:{decision.target_media_type}:{decision.target_id}",
        }[decision.action]
        await mark_conflict(pool, row, reason)
        return "marked"
    if decision.action == "error":
        return "error"
    return "noop"


async def mark_conflict(pool: asyncpg.Pool, row: Dict[str, Any], reason: str) -> None:
    await pool.execute(
        """
        UPDATE titles
        SET mapping_status='conflict', mapping_conflict=$3,
            mapping_checked_at=NOW(), updated_at=NOW()
        WHERE id=$1 AND media_type=$2
        """,
        row["id"], row["media_type"], reason[:500],
    )
    await clear_cache(pool, row["media_type"], row["id"])


async def clear_cache(pool: asyncpg.Pool, media_type: str, tmdb_id: int) -> None:
    await pool.execute(
        "DELETE FROM api_response_cache WHERE (namespace='title' OR namespace LIKE 'title@e%') AND cache_key LIKE $1",
        f"title:{media_type}:{tmdb_id}:%",
    )


async def daemon(args: argparse.Namespace) -> None:
    """Run once a day at TMDB_RECONCILE_RUN_AT (Europe/Minsk by default)."""
    while True:
        now = datetime.now(timezone.utc)
        next_at = next_run_at(now, RUN_AT, TIMEZONE)
        print(f"next TMDB reconcile: {next_at.isoformat()} ({TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - now).total_seconds()))
        run_args = argparse.Namespace(**vars(args))
        if not run_args.report:
            run_args.report = (
                f"/audit/tmdb_reconcile_{datetime.now(timezone.utc):%Y%m%d}.csv"
            )
        try:
            await run(run_args)
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def main() -> None:
    parser = argparse.ArgumentParser(description="Investigate suspicious TMDB movie/tv ids")
    parser.add_argument("--limit", type=int, default=BATCH_SIZE)
    parser.add_argument("--ids", default="", help="comma-separated TMDB ids for a targeted test")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allow-type-move", action="store_true",
                        help="allow a guarded media_type move when no target/children exist")
    parser.add_argument("--report", default="")
    parser.add_argument("--daemon", action="store_true",
                        help="run every day at TMDB_RECONCILE_RUN_AT")
    args = parser.parse_args()
    if args.daemon:
        asyncio.run(daemon(args))
    else:
        sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
