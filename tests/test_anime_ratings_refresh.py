"""Tests for the periodic Shikimori/MAL rating refresh."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


refresh = _load("anime_ratings_refresh_test", "scripts/anime_ratings_refresh.py")


class RatingTests(unittest.TestCase):
    def test_accepts_only_valid_scores(self):
        self.assertEqual(refresh.rating("8.52"), 8.52)
        self.assertEqual(refresh.rating(7), 7.0)
        for value in (None, "", 0, -1, 10.1, "n/a"):
            self.assertIsNone(refresh.rating(value))

    def test_target_query_rotates_by_checked_at(self):
        sql = " ".join(refresh.TARGETS_SQL.split())
        self.assertIn("anime_rating_checked_at IS NULL", sql)
        self.assertIn("anime_rating_checked_at < NOW()", sql)
        self.assertIn("shikimori_id IS NOT NULL OR myanimelist_id IS NOT NULL", sql)
        self.assertIn("ORDER BY anime_rating_checked_at ASC NULLS FIRST", sql)

    def test_empty_answers_still_mark_the_row_checked(self):
        sql = " ".join(refresh.UPDATE_SQL.split())
        self.assertIn("anime_rating_checked_at=CASE WHEN $5 THEN NOW()", sql)
        self.assertGreaterEqual(refresh.DEFAULT_LIMIT, 1000)

    def test_rating_updates_invalidate_title_cache(self):
        self.assertIn("api_response_cache", refresh.CACHE_SQL)
        self.assertIn("cache_key LIKE", refresh.CACHE_SQL)


if __name__ == "__main__":
    unittest.main()
