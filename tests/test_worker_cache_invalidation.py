"""Contract tests: workers that mutate titles invalidate title response caches."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    module.__package__ = ""
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _Tx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeConn:
    def __init__(self, fetch_rows=None) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.fetch_rows = list(fetch_rows or [])

    def transaction(self):
        return _Tx()

    async def execute(self, sql, *args):
        self.calls.append((sql, args))
        if "INSERT INTO scheduled_job_runs" in sql:
            return "INSERT 0 1"
        if sql.lstrip().upper().startswith("UPDATE "):
            return "UPDATE 1"
        return "OK"

    async def executemany(self, sql, rows):
        self.calls.append((sql, tuple(rows)))
        return "OK"

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return list(self.fetch_rows)

    async def fetchval(self, sql, *args):
        self.calls.append((sql, args))
        if "pg_try_advisory_lock" in sql:
            return True
        return 0

    def cache_deletes(self) -> list[tuple]:
        return [args for sql, args in self.calls if "DELETE FROM api_response_cache" in sql]


class FakePool:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.closed = False

    def acquire(self):
        pool = self

        class _Acquire:
            async def __aenter__(self):
                return pool.conn

            async def __aexit__(self, exc_type, exc, tb):
                return False

        return _Acquire()

    async def execute(self, sql, *args):
        return await self.conn.execute(sql, *args)

    async def fetch(self, sql, *args):
        return await self.conn.fetch(sql, *args)

    async def fetchval(self, sql, *args):
        return await self.conn.fetchval(sql, *args)

    async def close(self):
        self.closed = True


class _FakeSession:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class WorkerCacheInvalidationTests(unittest.TestCase):
    def test_kp_description_worker_invalidates_title_after_update(self) -> None:
        worker = _load("kp_description_cache_test", "scripts/kp_description_worker.py")
        conn = FakeConn(fetch_rows=[{
            "id": 603, "media_type": "movie", "kp_id": 301,
            "imdb_id": "tt0133093", "title_ru": "Матрица",
            "title_en": "The Matrix", "original_title": "The Matrix", "year": 1999,
        }])
        pool = FakePool(conn)

        async def create_pool(*args, **kwargs):
            return pool

        async def fake_lock(*args, **kwargs):
            return object()

        async def fake_release(*args, **kwargs):
            return None

        async def fake_reserve(*args, **kwargs):
            return None

        async def fake_fetch_details(session, kp_id, key):
            return {
                "nameRu": "Матрица", "description": "Описание",
                "shortDescription": "Кратко", "slogan": "Слоган",
                "type": "FILM", "year": 1999, "nameOriginal": "The Matrix",
            }, 200

        async def fake_sleep(*args, **kwargs):
            return None

        class _Aiohttp:
            ClientSession = _FakeSession
            ClientTimeout = lambda *a, **k: None

        with patch.object(worker.asyncpg, "create_pool", create_pool, create=True), \
             patch.object(worker, "acquire_provider_lock", fake_lock), \
             patch.object(worker, "release_provider_lock", fake_release), \
             patch.object(worker, "reserve_kp", fake_reserve), \
             patch.object(worker, "fetch_details", fake_fetch_details), \
             patch.object(worker, "validate_kp_details", lambda *a, **k: (True, "")), \
             patch.object(worker, "aiohttp", _Aiohttp), \
             patch.object(worker.asyncio, "sleep", fake_sleep):
            code = asyncio.run(worker.run_once(1, dry_run=False))
        self.assertEqual(code, 0)
        deletes = conn.cache_deletes()
        self.assertTrue(deletes)
        self.assertTrue(any("title:movie:603:%" in args[0] for args in deletes))

    def test_id_mappings_sync_invalidates_updated_titles(self) -> None:
        worker = _load("id_mappings_cache_test", "scripts/id_mappings_sync.py")
        conn = FakeConn(fetch_rows=[{"id": 603, "media_type": "movie"}])
        pool = FakePool(conn)
        updated, conflicts, matched = asyncio.run(
            worker.apply_external_ids(pool, {"movie": [{"tmdb_id": 603, "tvdb_id": 1}]})
        )
        self.assertEqual((updated, conflicts, matched), (1, 0, 0))
        deletes = conn.cache_deletes()
        self.assertTrue(any("title:movie:603:%" in args[0] for args in deletes))

    def test_anime_overlay_invalidates_titles_for_updated_rows(self) -> None:
        worker = _load("anime_overlay_cache_test", "scripts/anime_mappings_overlay.py")
        conn = FakeConn(fetch_rows=[{"tmdb_id": 1399, "media_type": "tv"}])
        pool = FakePool(conn)
        applied = asyncio.run(worker.apply_updates(pool, [{"id": 5, "anidb_id": 1}]))
        self.assertEqual(applied, 1)
        deletes = conn.cache_deletes()
        self.assertTrue(any("title:tv:1399:%" in args[0] for args in deletes))
        self.assertTrue(any("tv:episodes:1399:%" in args[0] for args in deletes))

    def test_daily_updater_conflict_invalidates_title_cache(self) -> None:
        daily = _load("daily_updater_cache_test", "scripts/daily_updater.py")
        conn = FakeConn()
        pool = FakePool(conn)
        asyncio.run(daily.mark_kp_conflict(pool, 603, "movie", "kp_404", 301))
        deletes = conn.cache_deletes()
        self.assertTrue(any("title:movie:603:%" in args[0] for args in deletes))

    def test_imdb_dataset_title_ratings_invalidates_title_cache(self) -> None:
        worker = _load("imdb_dataset_cache_test", "scripts/imdb_dataset_worker.py")
        conn = FakeConn(fetch_rows=[{"id": 603, "media_type": "movie"}])
        pool = FakePool(conn)
        updated = asyncio.run(worker.apply_title_ratings(pool))
        self.assertEqual(updated, 1)
        deletes = conn.cache_deletes()
        self.assertTrue(any("title:movie:603:%" in args[0] for args in deletes))


if __name__ == "__main__":
    unittest.main()
