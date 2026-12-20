"""Tests for shared Python worker runtime helpers."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import types
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))

from worker_runtime import (
    catch_up_due,
    env_limit,
    latest_scheduled_slot,
    local_run_date,
    optional_env_limit,
    positive_limit,
    scheduled_slot_today,
)


class LimitParsingTests(unittest.TestCase):
    def test_non_positive_limit_falls_back_to_default(self) -> None:
        self.assertEqual(positive_limit(0, 200000), 200000)
        self.assertEqual(positive_limit(-5, 200000), 200000)
        self.assertEqual(positive_limit("0", 1500), 1500)
        self.assertEqual(positive_limit("7", 1500), 7)
        self.assertEqual(positive_limit("bad", 500), 500)

    def test_env_limit_ignores_zero_override(self) -> None:
        with patch.dict(os.environ, {"PEOPLE_LIMIT": "0"}, clear=False):
            self.assertEqual(env_limit("PEOPLE_LIMIT", 200000), 200000)
        with patch.dict(os.environ, {"PEOPLE_LIMIT": "42"}, clear=False):
            self.assertEqual(env_limit("PEOPLE_LIMIT", 200000), 42)

    def test_optional_env_limit_keeps_zero_meaning_unlimited(self) -> None:
        with patch.dict(os.environ, {"IMDB_GRAPHQL_AUDIT_LIMIT": "0"}, clear=False):
            self.assertEqual(optional_env_limit("IMDB_GRAPHQL_AUDIT_LIMIT", 100), 0)
        with patch.dict(os.environ, {"IMDB_GRAPHQL_AUDIT_LIMIT": "15"}, clear=False):
            self.assertEqual(optional_env_limit("IMDB_GRAPHQL_AUDIT_LIMIT", 100), 15)


class LocalDateAndCatchUpTests(unittest.TestCase):
    def test_local_run_date_uses_schedule_timezone(self) -> None:
        now = datetime(2026, 12, 20, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(local_run_date("Europe/Minsk", now), date(2026, 12, 21))
        self.assertEqual(local_run_date("UTC", now), date(2026, 12, 20))

    def test_slot_and_catch_up_use_local_time(self) -> None:
        # 02:00 Minsk on Dec 21 == 23:00 UTC on Dec 20.
        now = datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc)
        slot = latest_scheduled_slot(now, "02:30", "Europe/Minsk")
        self.assertIsNone(slot)
        self.assertFalse(catch_up_due(now, "02:30", "Europe/Minsk", None))
        after = datetime(2026, 12, 20, 23, 45, tzinfo=timezone.utc)
        self.assertEqual(
            scheduled_slot_today(after, "02:30", "Europe/Minsk").date(),
            date(2026, 12, 21),
        )
        self.assertTrue(catch_up_due(after, "02:30", "Europe/Minsk", None))
        self.assertFalse(catch_up_due(
            after, "02:30", "Europe/Minsk",
            datetime(2026, 12, 21, 0, 5, tzinfo=timezone.utc),
        ))
        self.assertTrue(catch_up_due(
            after, "02:30", "Europe/Minsk",
            datetime(2026, 12, 20, 0, 5, tzinfo=timezone.utc),
        ))

    def test_multi_slot_catch_up_compares_latest_slot(self) -> None:
        now = datetime(2026, 12, 20, 19, 0, tzinfo=timezone.utc)  # 22:00 Minsk
        self.assertTrue(catch_up_due(
            now, "06:00,18:00", "Europe/Minsk",
            datetime(2026, 12, 20, 5, 5, tzinfo=timezone.utc),  # morning run
        ))
        self.assertFalse(catch_up_due(
            now, "06:00,18:00", "Europe/Minsk",
            datetime(2026, 12, 20, 16, 5, tzinfo=timezone.utc),  # evening run
        ))

    def test_weekly_catch_up_only_on_matching_weekday(self) -> None:
        # 2026-12-20 is Sunday (weekday 6).
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(catch_up_due(now, "09:00", "UTC", None, weekday=6))
        self.assertFalse(catch_up_due(now, "09:00", "UTC", None, weekday=0))


class _Tx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakePool:
    def __init__(self):
        self.calls = []
        self.conn = self

    def acquire(self):
        return _Acquire(self)

    def transaction(self):
        return _Tx()

    async def execute(self, sql, *args):
        self.calls.append((sql, args))
        return "INSERT 0 1"

    async def fetchval(self, *args, **kwargs):
        return 0

    async def close(self):
        return None


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    module.__package__ = ""
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class RunDateParameterTests(unittest.TestCase):
    def _assert_local_run_date(self, module, invoke) -> None:
        pool = FakePool()
        with patch.object(module, "local_run_date", lambda _tz: date(2026, 12, 21)):
            asyncio.run(invoke(pool))
        sql, args = pool.calls[-1]
        self.assertNotIn("CURRENT_DATE", sql)
        self.assertIn(date(2026, 12, 21), args)

    def test_metadata_worker_passes_local_run_date(self) -> None:
        worker = _load("metadata_runtime_date_test", "scripts/metadata_worker.py")
        self._assert_local_run_date(worker, lambda pool: worker.record_job_run(pool, "running"))

    def test_id_mappings_passes_local_run_date(self) -> None:
        worker = _load("id_mappings_runtime_date_test", "scripts/id_mappings_sync.py")
        started = datetime(2026, 12, 20, 22, 30, tzinfo=timezone.utc)
        self._assert_local_run_date(
            worker,
            lambda pool: worker.record_job_run(pool, "succeeded", started, {"dry_run": False}),
        )

    def test_daily_updater_auxiliary_run_uses_local_date(self) -> None:
        worker = _load("daily_runtime_date_test", "scripts/daily_updater.py")
        pool = FakePool()

        async def fake_connect(*args, **kwargs):
            return pool

        # local_run_date is imported from worker_runtime; patch module attribute.
        with patch.object(worker, "local_run_date", lambda _tz: date(2026, 12, 21)), \
             patch.object(worker.asyncpg, "connect", fake_connect, create=True):
            asyncio.run(worker.record_job_run("skipdb-api-sync", "succeeded"))
        sql, args = pool.calls[-1]
        self.assertNotIn("CURRENT_DATE", sql)
        self.assertEqual(args[1], date(2026, 12, 21))


if __name__ == "__main__":
    unittest.main()
