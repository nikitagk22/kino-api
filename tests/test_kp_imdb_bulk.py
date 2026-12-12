"""Tests for the exact-IMDb KP id backfill."""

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


bulk = _load("kp_imdb_bulk_test", "scripts/kp_imdb_bulk.py")


class CacheInvalidationTests(unittest.TestCase):
    def test_filled_rows_drop_title_and_credit_caches(self):
        source = (ROOT / "scripts/kp_imdb_bulk.py").read_text(encoding="utf-8")
        self.assertIn("from cache_invalidation import invalidate_title_caches", source)
        self.assertIn("await invalidate_title_caches(", source)
        self.assertIn("credits=True", source)


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "id": 1, "media_type": "movie", "title_ru": "Матрица",
            "original_title": "The Matrix", "year": 1999, "imdb_id": "tt0133093",
        }

    def test_accepts_one_exact_match(self):
        item = {
            "kinopoiskId": 301, "imdbId": "tt0133093", "nameRu": "Матрица",
            "nameOriginal": "The Matrix", "year": 1999, "type": "FILM",
        }
        self.assertEqual(bulk.pick_candidate(self.row, [item])["kinopoiskId"], 301)

    def test_rejects_a_different_imdb_even_with_the_same_title(self):
        item = {
            "kinopoiskId": 5, "imdbId": "tt9999999", "nameRu": "Матрица",
            "nameOriginal": "The Matrix", "year": 1999, "type": "FILM",
        }
        self.assertIsNone(bulk.pick_candidate(self.row, [item]))

    def test_rejects_ambiguous_results(self):
        first = {
            "kinopoiskId": 1, "imdbId": "tt0133093", "nameRu": "Матрица",
            "nameOriginal": "The Matrix", "year": 1999, "type": "FILM",
        }
        second = {**first, "kinopoiskId": 2}
        self.assertIsNone(bulk.pick_candidate(self.row, [first, second]))

    def test_rejects_a_title_or_year_mismatch(self):
        wrong_title = {
            "kinopoiskId": 1, "imdbId": "tt0133093", "nameRu": "Другой фильм",
            "nameOriginal": "Another Film", "year": 1999, "type": "FILM",
        }
        wrong_year = {
            "kinopoiskId": 1, "imdbId": "tt0133093", "nameRu": "Матрица",
            "nameOriginal": "The Matrix", "year": 2010, "type": "FILM",
        }
        self.assertIsNone(bulk.pick_candidate(self.row, [wrong_title]))
        self.assertIsNone(bulk.pick_candidate(self.row, [wrong_year]))

    def test_target_query_only_uses_imdb_and_missing_kp(self):
        sql = " ".join(bulk.TARGETS_SQL.split())
        self.assertIn("kp_id IS NULL", sql)
        self.assertIn("imdb_id ~ '^tt[0-9]{5,12}$'", sql)
        self.assertIn("id > 0", sql)
        self.assertIn("kp_imdb_bulk_checked_at IS NULL", sql)
        self.assertIn("ORDER BY kp_imdb_bulk_checked_at NULLS FIRST", sql)

    def test_not_found_and_skipped_rows_advance_the_queue(self):
        mark = " ".join(bulk.MARK_SQL.split())
        self.assertIn("kp_imdb_bulk_checked_at=NOW()", mark)
        self.assertIn("kp_id IS NULL", mark)


if __name__ == "__main__":
    unittest.main()
