#!/usr/bin/env python3
"""Refresh exact catalog counters used by GET /api/v1/stats.

The query is intentionally outside the request path: counting 6.25M episodes
takes about a second. This worker runs every 15 minutes by default and stores
one row, so the API serves /stats with a primary-key lookup.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict

import asyncpg

from worker_runtime import install_stop_handlers, sleep_or_stop

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]
INTERVAL = int(os.environ["CATALOG_STATS_INTERVAL_SECONDS"])

STATS_SQL = """
SELECT
  count(*) FILTER (WHERE media_type='movie')::bigint AS movies,
  count(*) FILTER (WHERE media_type='tv')::bigint AS shows,
  (SELECT count(*) FROM seasons)::bigint AS seasons,
  (SELECT count(*) FROM episodes)::bigint AS episodes,
  (SELECT count(*) FROM cast_crew)::bigint AS people,
  (SELECT count(*) FROM skip_timestamps)::bigint AS markers
FROM titles WHERE tmdb_status='done';
"""

UPSERT_SQL = """
INSERT INTO catalog_stats (id, movies, shows, seasons, episodes, people, markers, updated_at)
VALUES (TRUE, $1, $2, $3, $4, $5, $6, NOW())
ON CONFLICT (id) DO UPDATE SET
  movies=EXCLUDED.movies,
  shows=EXCLUDED.shows,
  seasons=EXCLUDED.seasons,
  episodes=EXCLUDED.episodes,
  people=EXCLUDED.people,
  markers=EXCLUDED.markers,
  updated_at=NOW();
"""


async def refresh(pool: asyncpg.Pool) -> Dict[str, Any]:
    row = await pool.fetchrow(STATS_SQL)
    values = {key: int(row[key]) for key in ("movies", "shows", "seasons", "episodes", "people", "markers")}
    await pool.execute(UPSERT_SQL, *(values[key] for key in ("movies", "shows", "seasons", "episodes", "people", "markers")))
    return values


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=1,
        server_settings={"application_name": "catalog-stats"},
    )
    stop = install_stop_handlers()
    try:
        while not stop.is_set():
            started = datetime.now(timezone.utc)
            values = await refresh(pool)
            print(
                f"catalog_stats updated at={started.isoformat()} "
                + " ".join(f"{key}={value}" for key, value in values.items()),
                flush=True,
            )
            if not args.daemon:
                return 0
            if await sleep_or_stop(max(30, args.interval), stop):
                break
    finally:
        await pool.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh exact catalog counters")
    parser.add_argument("--daemon", action="store_true", help="run forever")
    parser.add_argument("--interval", type=int, default=INTERVAL, help="seconds between refreshes")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
