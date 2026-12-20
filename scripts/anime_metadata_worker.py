#!/usr/bin/env python3
"""Dedicated anime id + rating worker.

The worker runs two small batches on a fixed interval:

* id audit: validates/corrects Shikimori and MAL ids against the official
  Shikimori/MAL APIs only (Kodik and anime_mappings are never write sources);
* rating refresh: refreshes Shikimori and MAL scores for anime rows.

Batching keeps the worker cheap enough to run continuously, like the KP and
IMDb workers, instead of doing one large weekly/daily pass.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import anime_id_audit  # noqa: E402
import anime_ratings_refresh  # noqa: E402
from worker_runtime import await_with_stop, install_stop_handlers, sleep_or_stop  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
ID_BATCH = max(1, int(os.environ["ANIME_ID_BATCH"]))
RATING_BATCH = max(1, int(os.environ["ANIME_RATING_BATCH"]))
INTERVAL = max(60, int(os.environ["ANIME_WORKER_INTERVAL_SECONDS"]))
REPORT_DIR = os.environ["ANIME_WORKER_REPORT_DIR"]
LOCK_NAME = "anime-metadata-worker"


def id_args(args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        limit=args.id_batch,
        apply=not args.dry_run,
        thorough=False,
        official_only=True,
        force=False,
        ids=args.ids,
        kodik_json="",
        report=os.path.join(REPORT_DIR, "anime_id_audit.csv"),
        daemon=False,
    )


def rating_args(args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        limit=args.rating_batch,
        ids="",
        dry_run=args.dry_run,
    )


async def cycle(args: argparse.Namespace) -> Dict[str, Any]:
    started = datetime.now(timezone.utc)
    print(
        f"anime cycle start at={started.isoformat()} "
        f"id_batch={args.id_batch} rating_batch={args.rating_batch} "
        f"dry_run={args.dry_run}",
        flush=True,
    )
    await anime_id_audit.run(id_args(args))
    await anime_ratings_refresh.run(rating_args(args))
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    print(f"anime cycle done elapsed={elapsed:.1f}s", flush=True)
    return {"elapsed": elapsed}


async def acquire_lock(pool: asyncpg.Pool) -> Optional[asyncpg.pool.PoolConnectionProxy]:
    connection = await pool.acquire()
    try:
        acquired = await connection.fetchval(
            "SELECT pg_try_advisory_lock(hashtext($1))", LOCK_NAME
        )
    except Exception:
        await pool.release(connection)
        raise
    if not acquired:
        await pool.release(connection)
        return None
    return connection


async def release_lock(pool: asyncpg.Pool, connection: Optional[asyncpg.pool.PoolConnectionProxy]) -> None:
    if connection is None:
        return
    try:
        await connection.execute(
            "SELECT pg_advisory_unlock(hashtext($1))", LOCK_NAME
        )
    finally:
        await pool.release(connection)


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=1,
        server_settings={"application_name": "anime-metadata-worker"},
    )
    stop = install_stop_handlers()
    try:
        while not stop.is_set():
            lock_connection = await acquire_lock(pool)
            if lock_connection is None:
                print("anime cycle skipped: another worker holds the lock", flush=True)
            else:
                try:
                    await await_with_stop(cycle(args), stop)
                except Exception as error:  # noqa: BLE001 - keep the daemon alive
                    print(f"anime cycle failed: {error!r}", flush=True)
                finally:
                    await release_lock(pool, lock_connection)
            if not args.daemon or stop.is_set():
                return 0
            next_at = datetime.now(timezone.utc).timestamp() + INTERVAL
            print(
                f"next anime cycle in {INTERVAL}s "
                f"({datetime.fromtimestamp(next_at, timezone.utc).isoformat()})",
                flush=True,
            )
            if await sleep_or_stop(INTERVAL, stop):
                break
    finally:
        await pool.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daemon", action="store_true", help="run forever")
    parser.add_argument("--dry-run", action="store_true", help="do not write")
    parser.add_argument("--id-batch", type=int, default=ID_BATCH)
    parser.add_argument("--rating-batch", type=int, default=RATING_BATCH)
    parser.add_argument("--ids", default="", help="manual id audit target list")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
