"""Tests for extending TMDB similar/recommendations beyond page 1."""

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


pages = _load("tmdb_links_pages_test", "scripts/tmdb_links_pages.py")


class MergeTests(unittest.TestCase):
    def test_keeps_order_and_removes_duplicates(self):
        self.assertEqual(
            pages.merge_ids([1, 2, 3], [3, 4, 5], 10),
            [1, 2, 3, 4, 5],
        )

    def test_caps_at_requested_limit(self):
        self.assertEqual(pages.merge_ids([1, 2], [3, 4, 5], 3), [1, 2, 3])

    def test_page_two_starts_after_existing_page_one(self):
        self.assertEqual(pages.page_numbers(list(range(1, 21)), 3), [2, 3])
        self.assertEqual(pages.page_numbers([], 3), [1, 2, 3])
        self.assertEqual(pages.page_numbers([1, 2, 3], 3), [1, 2, 3])

    def test_effective_limit_never_exceeds_max_ids(self):
        self.assertEqual(pages.effective_limit(3, 100), 60)
        self.assertEqual(pages.effective_limit(5, 100), 100)
        self.assertEqual(pages.effective_limit(10, 100), 100)
        self.assertEqual(pages.effective_limit(3, 40), 40)


class SourceGuardTests(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "scripts/tmdb_links_pages.py").read_text(encoding="utf-8")

    def test_only_short_lists_are_selected(self):
        self.assertIn("cardinality(l.similar_ids) > 0", self.source)
        self.assertIn("cardinality(l.similar_ids) < $2", self.source)
        self.assertIn("cardinality(l.recommendation_ids) > 0", self.source)
        self.assertIn("cardinality(l.recommendation_ids) < $2", self.source)
        self.assertIn("l.pages_checked_at IS NULL OR l.pages_checked_at < NOW() - INTERVAL '30 days'", self.source)
        self.assertIn("ORDER BY l.pages_checked_at NULLS FIRST, i.popularity DESC", self.source)
        self.assertIn("pages_checked_at=NOW()", self.source)

    def test_updates_both_lists_and_invalidates_both_caches(self):
        self.assertIn("UPDATE title_tmdb_links", self.source)
        self.assertIn("similar_ids=$3::integer[]", self.source)
        self.assertIn("recommendation_ids=$4::integer[]", self.source)
        self.assertIn('f"similar:v2:', self.source)
        self.assertIn('f"recommendations:v2:', self.source)


if __name__ == "__main__":
    unittest.main()
