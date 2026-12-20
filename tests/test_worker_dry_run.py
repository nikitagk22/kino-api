"""Dry-run workers must not write to the database (including job metrics)."""

from __future__ import annotations

import argparse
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


class FakePool:
    def __init__(self) -> None:
        self.executed: list[tuple[object, ...]] = []
        self.closed = False

    async def execute(self, sql, *args):
        self.executed.append((sql, *args))
        return "INSERT 0 1"

    async def fetchval(self, *args, **kwargs):
        return None

    async def fetch(self, *args, **kwargs):
        return []

    async def fetchrow(self, *args, **kwargs):
        return None

    async def close(self):
        self.closed = True


class _Stats:
    def as_dict(self):
        return {}


class _ClientContext:
    def __init__(self, *args, **kwargs):
        self.stats = _Stats()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class DryRunSideEffectTests(unittest.TestCase):
    def test_id_mappings_dry_run_does_not_write_or_record_job_run(self) -> None:
        worker = _load("id_mappings_sync_dry_run_test", "scripts/id_mappings_sync.py")
        pool = FakePool()

        async def create_pool(*args, **kwargs):
            return pool

        async def fake_fetch_source(client, pool_arg, source):
            return worker.SourceResult(
                name=source.name,
                media_type=source.media_type,
                role=source.role,
                rows=[],
                state="fetched",
            )

        args = argparse.Namespace(dry_run=True, timeout=1.0)
        with patch.object(worker.asyncpg, "create_pool", create_pool, create=True), \
             patch.object(worker, "ProviderHttpClient", _ClientContext), \
             patch.object(worker, "fetch_source", fake_fetch_source):
            code = asyncio.run(worker.run_once(args))
        self.assertEqual(code, 0)
        self.assertEqual(pool.executed, [])
        self.assertTrue(pool.closed)

    def test_anime_overlay_dry_run_does_not_write_or_record_job_run(self) -> None:
        worker = _load("anime_mappings_overlay_dry_run_test", "scripts/anime_mappings_overlay.py")
        pool = FakePool()

        async def create_pool(*args, **kwargs):
            return pool

        async def fake_fetch_source(client, pool_arg, source):
            return worker.SourceText(key=source.key, url=source.url, text="", state="fetched")

        args = argparse.Namespace(dry_run=True, timeout=1.0)
        with patch.object(worker.asyncpg, "create_pool", create_pool, create=True), \
             patch.object(worker, "ProviderHttpClient", _ClientContext), \
             patch.object(worker, "fetch_source", fake_fetch_source):
            code = asyncio.run(worker.run_once(args))
        self.assertEqual(code, 0)
        self.assertEqual(pool.executed, [])
        self.assertTrue(pool.closed)


if __name__ == "__main__":
    unittest.main()
