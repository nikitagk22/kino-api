"""Shared KP quota and advisory-lock helpers."""

from __future__ import annotations

import asyncio
import sys
import types
import unittest

sys.modules.setdefault("asyncpg", types.ModuleType("asyncpg"))

import provider_quota as quota


class FakeConnection:
    def __init__(self, locked: bool = True) -> None:
        self.locked = locked
        self.unlocked = False

    async def fetchval(self, query, *args):
        if "pg_try_advisory_lock" in query:
            return self.locked
        if "pg_advisory_unlock" in query:
            self.unlocked = True
        return None


class FakePool:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.released = False

    async def acquire(self):
        return self.connection

    async def release(self, connection):
        self.released = True


class KpQuotaTests(unittest.TestCase):
    def test_reserve_kp_ok(self):
        original = quota.reserve_request

        async def fake_reserve(*args, **kwargs):
            return "ok"

        quota.reserve_request = fake_reserve
        try:
            asyncio.run(quota.reserve_kp(None))
        finally:
            quota.reserve_request = original

    def test_reserve_kp_exhausted_raises(self):
        original = quota.reserve_request

        async def fake_reserve(*args, **kwargs):
            return "background_exhausted"

        quota.reserve_request = fake_reserve
        try:
            with self.assertRaises(quota.KpBudgetExhausted):
                asyncio.run(quota.reserve_kp(None))
        finally:
            quota.reserve_request = original

    def test_background_reserve_stops_before_the_daily_updater(self):
        original = quota.reserve_request
        calls = []

        async def fake_reserve(*args, **kwargs):
            calls.append(args)
            return "ok"

        quota.reserve_request = fake_reserve
        try:
            asyncio.run(quota.reserve_kp(None))
        finally:
            quota.reserve_request = original
        self.assertEqual(calls[0][0], None)
        self.assertEqual(calls[0][1], "kp")
        self.assertTrue(calls[0][2])
        self.assertEqual(calls[0][4], quota.KP_BACKGROUND_LIMIT)

    def test_daily_updater_reserve_can_use_the_full_budget(self):
        original = quota.reserve_request
        calls = []

        async def fake_reserve(*args, **kwargs):
            calls.append(args)
            return "ok"

        quota.reserve_request = fake_reserve
        try:
            asyncio.run(quota.reserve_kp(None, priority=True))
        finally:
            quota.reserve_request = original
        self.assertFalse(calls[0][2])
        self.assertEqual(calls[0][3], quota.KP_DAILY_LIMIT)
        self.assertEqual(calls[0][4], quota.KP_DAILY_LIMIT)

    def test_lock_is_acquired_and_released(self):
        connection = FakeConnection(True)
        pool = FakePool(connection)
        lock = asyncio.run(quota.acquire_provider_lock(pool))
        self.assertIs(lock, connection)
        asyncio.run(quota.release_provider_lock(pool, lock))
        self.assertTrue(connection.unlocked)
        self.assertTrue(pool.released)

    def test_busy_lock_returns_none(self):
        pool = FakePool(FakeConnection(False))
        lock = asyncio.run(quota.acquire_provider_lock(pool))
        self.assertIsNone(lock)
        self.assertTrue(pool.released)


if __name__ == "__main__":
    unittest.main()
