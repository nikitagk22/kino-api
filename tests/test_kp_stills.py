"""Tests for the Kinopoisk stills worker.

No network/DB: aiohttp/asyncpg are stubbed and the quota reserve is patched.
The important contract is that stills stay in their own array and never get
mixed into posters/backdrops.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _ClientTimeout:
    def __init__(self, total=None, **kwargs):
        self.total = total


class _ClientError(Exception):
    pass


aiohttp_stub = sys.modules.get("aiohttp")
if aiohttp_stub is None:
    aiohttp_stub = types.ModuleType("aiohttp")
aiohttp_stub.ClientTimeout = _ClientTimeout
aiohttp_stub.ClientError = _ClientError
sys.modules["aiohttp"] = aiohttp_stub
sys.modules.setdefault("asyncpg", types.ModuleType("asyncpg"))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stills = _load("kp_stills_sync_test", "scripts/kp_stills_sync.py")


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload

    async def json(self, content_type=None):
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected request")
        status, payload = self.responses.pop(0)
        return FakeResponse(status, payload)


class FakePool:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.fetch_calls = []
        self.execute_calls = []

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        return [dict(row) for row in self.rows]

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        return "UPDATE 1"


def run_args(**overrides):
    values = {
        "ids": [],
        "limit": 500,
        "dry_run": False,
        "rps": 10000.0,
        "recheck_days": 90,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class ParseTests(unittest.TestCase):
    def test_keeps_valid_stills_and_previews(self):
        payload = {"items": [
            {"imageUrl": "https://example.test/still.jpg", "previewUrl": "https://example.test/still-300.jpg"},
            {"imageUrl": "https://example.test/still.jpg", "previewUrl": "https://example.test/other.jpg"},
        ]}
        self.assertEqual(stills.parse_images(payload), [{
            "url": "https://example.test/still.jpg",
            "previewUrl": "https://example.test/still-300.jpg",
        }])

    def test_rejects_placeholders_relative_and_empty(self):
        payload = {"items": [
            {"imageUrl": "https://example.test/no-poster.png"},
            {"imageUrl": "/relative.jpg"},
            {"imageUrl": ""},
            {"imageUrl": None},
            {"imageUrl": "https://example.test/ok.jpg"},
        ]}
        self.assertEqual(stills.parse_images(payload), [{"url": "https://example.test/ok.jpg", "previewUrl": None}])

    def test_caps_pages_at_twenty(self):
        self.assertEqual(stills.total_pages({"totalPages": 99}), 20)
        self.assertEqual(stills.total_pages({"totalPages": 0}), 1)
        self.assertEqual(stills.total_pages({}), 1)

    def test_deduplicates_the_same_frame_on_different_cdn_hosts(self):
        payload = {"items": [
            {"imageUrl": "https://cdn.example/get-kinopoisk-image/1600647/uuid/orig"},
            {"imageUrl": "https://avatars.example/get-kinopoisk-image/1600647/uuid/300x"},
            {"imageUrl": "https://cdn.example/get-kinopoisk-image/1600647/other/orig"},
        ]}
        self.assertEqual(
            [item["url"] for item in stills.parse_images(payload)],
            [
                "https://cdn.example/get-kinopoisk-image/1600647/uuid/orig",
                "https://cdn.example/get-kinopoisk-image/1600647/other/orig",
            ],
        )


class FetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetches_all_pages_and_deduplicates(self):
        async def reserve(_pool):
            return None

        original = stills.reserve_kp
        stills.reserve_kp = reserve
        try:
            session = FakeSession([
                (200, {"totalPages": 2, "items": [{"imageUrl": "https://example.test/a.jpg"}]}),
                (200, {"totalPages": 2, "items": [
                    {"imageUrl": "https://example.test/a.jpg"},
                    {"imageUrl": "https://example.test/b.jpg", "previewUrl": "https://example.test/b-300.jpg"},
                ]}),
            ])
            status, result = await stills.fetch_stills(session, FakePool(), 301, "key")
        finally:
            stills.reserve_kp = original
        self.assertEqual(status, 200)
        self.assertEqual(result, [
            {"url": "https://example.test/a.jpg", "previewUrl": None},
            {"url": "https://example.test/b.jpg", "previewUrl": "https://example.test/b-300.jpg"},
        ])
        self.assertEqual(len(session.calls), 2)
        for _url, kwargs in session.calls:
            self.assertEqual(kwargs["params"], {"type": "STILL", "page": 1} if session.calls.index((_url, kwargs)) == 0 else {"type": "STILL", "page": 2})

    async def test_stops_after_twenty_unique_stills(self):
        async def reserve(_pool):
            return None
        original = stills.reserve_kp
        stills.reserve_kp = reserve
        try:
            payload = {"totalPages": 5, "items": [
                {"imageUrl": f"https://example.test/get-kinopoisk-image/1/{index}/orig"}
                for index in range(25)
            ]}
            session = FakeSession([(200, payload)])
            status, result = await stills.fetch_stills(session, FakePool(), 301, "key")
        finally:
            stills.reserve_kp = original
        self.assertEqual(status, 200)
        self.assertEqual(len(result), 20)
        self.assertEqual(len(session.calls), 1)

    async def test_http_400_is_not_written(self):
        async def reserve(_pool):
            return None
        original = stills.reserve_kp
        stills.reserve_kp = reserve
        try:
            status, result = await stills.fetch_stills(FakeSession([(400, None)]), FakePool(), 16000000, "key")
        finally:
            stills.reserve_kp = original
        self.assertEqual(status, 400)
        self.assertEqual(result, [])


class RunTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_writes_separate_stills_json(self):
        pool = FakePool(rows=[{"id": 603, "media_type": "movie", "kp_id": 301, "title_ru": "Матрица", "popularity": 10}])

        async def fake_fetch(session, pool, kp_id, key):
            return 200, [{"url": "https://example.test/a.jpg", "previewUrl": None}]

        original = stills.fetch_stills
        stills.fetch_stills = fake_fetch
        try:
            counts = await stills.run(run_args(ids=[603], limit=1), pool, FakeSession([]), "key")
        finally:
            stills.fetch_stills = original
        self.assertEqual(counts["updated"], 1)
        sql, args = pool.execute_calls[0]
        self.assertIn("kp_stills = $2::jsonb", sql)
        self.assertIn("kp_stills_checked_at = NOW()", sql)
        self.assertEqual(args[0], 603)
        self.assertIn("https://example.test/a.jpg", args[1])
        self.assertEqual(args[2], "movie")

    async def test_dry_run_does_not_write(self):
        pool = FakePool(rows=[{"id": 603, "media_type": "movie", "kp_id": 301, "title_ru": "Матрица", "popularity": 10}])

        async def fake_fetch(session, pool, kp_id, key):
            return 200, [{"url": "https://example.test/a.jpg", "previewUrl": None}]

        original = stills.fetch_stills
        stills.fetch_stills = fake_fetch
        try:
            counts = await stills.run(run_args(ids=[603], limit=1, dry_run=True), pool, FakeSession([]), "key")
        finally:
            stills.fetch_stills = original
        self.assertEqual(counts["would_update"], 1)
        self.assertEqual(pool.execute_calls, [])

    async def test_15m_ids_are_skipped_before_fetch(self):
        pool = FakePool(rows=[{"id": 1, "media_type": "movie", "kp_id": 15_000_000, "title_ru": "x", "popularity": 1}])
        counts = await stills.run(run_args(ids=[1], limit=1), pool, FakeSession([]), "key")
        self.assertEqual(counts["http_400"], 1)
        self.assertEqual(pool.execute_calls, [])

    async def test_missing_stills_are_marked_checked_without_clearing_values(self):
        for status in (400, 404):
            pool = FakePool(rows=[{"id": 603, "media_type": "movie", "kp_id": 301, "title_ru": "Матрица", "popularity": 10}])

            async def fake_fetch(session, pool, kp_id, key, status=status):
                return status, []

            original = stills.fetch_stills
            stills.fetch_stills = fake_fetch
            try:
                counts = await stills.run(run_args(ids=[603], limit=1), pool, FakeSession([]), "key")
            finally:
                stills.fetch_stills = original
            self.assertEqual(counts[f"http_{status}"], 1)
            self.assertEqual(len(pool.execute_calls), 1)
            sql, args = pool.execute_calls[0]
            self.assertIn("kp_stills_checked_at = NOW()", sql)
            self.assertNotIn("kp_stills = $2::jsonb", sql)
            self.assertEqual(args, (603, "movie"))

    async def test_transient_stills_errors_stay_in_the_queue(self):
        for status in (429, 500):
            pool = FakePool(rows=[{"id": 603, "media_type": "movie", "kp_id": 301, "title_ru": "Матрица", "popularity": 10}])

            async def fake_fetch(session, pool, kp_id, key, status=status):
                return status, []

            original = stills.fetch_stills
            stills.fetch_stills = fake_fetch
            try:
                counts = await stills.run(run_args(ids=[603], limit=1), pool, FakeSession([]), "key")
            finally:
                stills.fetch_stills = original
            self.assertEqual(counts["http_error"], 1)
            self.assertEqual(pool.execute_calls, [])

    async def test_empty_stills_still_clear_the_array(self):
        pool = FakePool(rows=[{"id": 603, "media_type": "movie", "kp_id": 301, "title_ru": "Матрица", "popularity": 10}])

        async def fake_fetch(session, pool, kp_id, key):
            return 200, []

        original = stills.fetch_stills
        stills.fetch_stills = fake_fetch
        try:
            counts = await stills.run(run_args(ids=[603], limit=1), pool, FakeSession([]), "key")
        finally:
            stills.fetch_stills = original
        self.assertEqual(counts["empty"], 1)
        self.assertEqual(pool.execute_calls[0][1][1], "[]")


if __name__ == "__main__":
    unittest.main()
