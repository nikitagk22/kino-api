"""Unit tests for the shared Python cache invalidation helper."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cache_invalidation import (
    invalidate_title_caches,
    invalidate_title_caches_many,
    title_cache_patterns,
    title_cache_patterns_many,
)


class FakeConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def execute(self, sql: str, *args: object) -> None:
        self.calls.append((sql, args))


class TitleCachePatternTests(unittest.TestCase):
    def test_base_patterns_cover_title_and_related_lists(self) -> None:
        patterns = title_cache_patterns("movie", 603)
        self.assertIn("title:movie:603:%", patterns)
        self.assertIn("similar:v2:movie:603:%", patterns)
        self.assertIn("recommendations:v2:movie:603:%", patterns)

    def test_credits_tv_and_people_are_optional(self) -> None:
        patterns = title_cache_patterns(
            "tv",
            1399,
            credits=True,
            tv=True,
            person_ids=[1, 2, 2],
        )
        self.assertIn("credits:tv:1399", patterns)
        self.assertIn("tv:seasons:1399", patterns)
        self.assertIn("tv:episodes:1399:%", patterns)
        self.assertEqual(patterns.count("person:filmography:2:%"), 1)
        self.assertIn("person:filmography:1:%", patterns)

    def test_negative_and_none_people_are_ignored(self) -> None:
        patterns = title_cache_patterns("movie", 1, person_ids=[None, -1, "x", 7])
        self.assertEqual([p for p in patterns if p.startswith("person:")], ["person:filmography:7:%"])


class TitleCachePatternManyTests(unittest.TestCase):
    def test_merges_patterns_for_multiple_titles(self) -> None:
        patterns = title_cache_patterns_many([("movie", 1), ("tv", 2), ("movie", 1)], credits=True)
        self.assertIn("title:movie:1:%", patterns)
        self.assertIn("title:tv:2:%", patterns)
        self.assertEqual(patterns.count("title:movie:1:%"), 1)


class InvalidateTitleCachesTests(unittest.IsolatedAsyncioTestCase):
    async def test_executes_one_delete_with_pattern_array(self) -> None:
        conn = FakeConnection()
        await invalidate_title_caches(conn, "movie", 603, credits=True)
        self.assertEqual(len(conn.calls), 1)
        sql, args = conn.calls[0]
        self.assertIn("DELETE FROM api_response_cache", sql)
        self.assertIn("cache_key LIKE ANY($1::text[])", sql)
        self.assertEqual(
            args[0],
            [
                "title:movie:603:%",
                "similar:v2:movie:603:%",
                "recommendations:v2:movie:603:%",
                "credits:movie:603",
            ],
        )

    async def test_invalidate_many_executes_single_delete(self) -> None:
        conn = FakeConnection()
        await invalidate_title_caches_many(conn, [("movie", 1), ("tv", 2)], tv=True)
        self.assertEqual(len(conn.calls), 1)
        sql, args = conn.calls[0]
        self.assertIn("DELETE FROM api_response_cache", sql)
        self.assertIn("title:movie:1:%", args[0])
        self.assertIn("tv:episodes:2:%", args[0])


if __name__ == "__main__":
    unittest.main()
