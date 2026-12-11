"""Tests for the collection-only Kinopoisk IMDb audit worker."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = _load("kp_collection_ids_audit_test", "scripts/kp_collection_ids_audit.py")


def imdb_data(imdb_id: str, title: str, year: int, runtime_minutes: int, title_type: str = "movie") -> Dict[str, Any]:
    return {
        "id": imdb_id,
        "titleText": {"text": title},
        "originalTitleText": {"text": title},
        "releaseYear": {"year": year},
        "releaseDate": {"year": year},
        "runtime": {"seconds": runtime_minutes * 60},
        "titleType": {"id": title_type},
        "akas": {"edges": []},
    }


class FakeGraphql:
    def __init__(self, titles: Dict[str, Dict[str, Any]], search_results: List[Dict[str, Any]]):
        self.titles = titles
        self.search_results = search_results

    async def title(self, imdb_id: str):
        return self.titles.get(imdb_id)

    async def search(self, term: str):
        return self.search_results


ROW = {
    "media_type": "movie",
    "title_ru": "Одержимость",
    "title_en": "Whiplash",
    "original_title": "Whiplash",
    "year": 2014,
    "runtime": 107,
    "imdb_id": "tt2654430",
}
SHORT = imdb_data("tt2654430", "Whiplash", 2013, 18)
FEATURE = imdb_data("tt2582802", "Whiplash", 2014, 107)


class CollectionIdsAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_a_short_with_the_same_title_and_year(self):
        client = FakeGraphql({"tt2654430": SHORT, "tt2582802": FEATURE}, [FEATURE])
        imdb_id, reason = await audit.verify_imdb(client, ROW)
        self.assertEqual(imdb_id, "tt2582802")
        self.assertEqual(reason, "imdb_search")

    async def test_accepts_a_runtime_matching_kp_id(self):
        row = {**ROW, "imdb_id": "tt2582802"}
        client = FakeGraphql({"tt2582802": FEATURE}, [])
        imdb_id, reason = await audit.verify_imdb(client, row)
        self.assertEqual(imdb_id, "tt2582802")
        self.assertEqual(reason, "kp_imdb_valid")

    def test_runtime_mismatch_is_not_a_match(self):
        self.assertFalse(audit.imdb_is_match(ROW, SHORT))
        self.assertTrue(audit.imdb_is_match(ROW, FEATURE))

    def test_sql_targets_collection_only_cards_and_upserts_status(self):
        targets = " ".join(audit.TARGETS_SQL.split())
        self.assertIn("FROM kp_collections", targets)
        self.assertIn("kp_external_ids", targets)
        self.assertIn("imdb_id", targets)
        upsert = " ".join(audit.UPSERT_SQL.split())
        self.assertIn("ON CONFLICT (kp_id) DO UPDATE", upsert)
        self.assertIn("EXCLUDED.status", upsert)
        self.assertIn("'pending'", upsert)
        self.assertIn('details.get("_400")', Path(audit.__file__).read_text(encoding="utf-8"))
        self.assertEqual(audit.kp_media_type("TV_SERIES", "movie"), "tv")
        self.assertEqual(audit.kp_media_type("FILM", "tv"), "movie")


if __name__ == "__main__":
    unittest.main()
