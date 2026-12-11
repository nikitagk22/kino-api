"""Tests for the durable Kinopoisk collection refresher.

The worker needs a live API; these tests cover URL building, response
inspection and page planning without network access.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync = _load("kp_collections_sync_test", "scripts/kp_collections_sync.py")


class CollectionSyncTests(unittest.TestCase):
    def test_collection_url_has_no_double_slash(self):
        self.assertEqual(
            sync.collection_url("http://app:3000/", "top250-movies", 2),
            "http://app:3000/api/v1/collections/top250-movies?page=2",
        )

    def test_collection_url_can_force_a_refresh(self):
        self.assertEqual(
            sync.collection_url("http://app:3000", "popular", 5, refresh=True),
            "http://app:3000/api/v1/collections/popular?page=5&refresh=true",
        )

    def test_page_info_reads_total_pages_and_items(self):
        total, count, stale = sync.page_info({
            "data": [{"id": 1}, {"id": 2}],
            "meta": {"totalPages": 13},
        })
        self.assertEqual(total, 13)
        self.assertEqual(count, 2)
        self.assertFalse(stale)

    def test_page_info_treats_stale_and_invalid_payloads_as_failures(self):
        self.assertEqual(sync.page_info({"data": [], "meta": {"stale": True}}), (None, 0, True))
        self.assertEqual(sync.page_info(None), (None, 0, True))
        self.assertEqual(sync.page_info({"data": [], "meta": {}}), (None, 0, False))

    def test_pages_to_fetch_is_bounded(self):
        self.assertEqual(sync.pages_to_fetch(13, 50), list(range(1, 14)))
        self.assertEqual(sync.pages_to_fetch(50, 3), [1, 2, 3])
        self.assertEqual(sync.pages_to_fetch(0, 50), [1])
        self.assertEqual(sync.pages_to_fetch(13, 0), [])

    def test_api_key_uses_the_first_non_empty_key(self):
        with mock.patch.dict(os.environ, {"API_KEYS": " , first-key, second-key "}, clear=False):
            self.assertEqual(sync.api_key_from_env(), "first-key")
        with mock.patch.dict(os.environ, {"API_KEYS": ""}, clear=False):
            self.assertEqual(sync.api_key_from_env(), "")


if __name__ == "__main__":
    unittest.main()
