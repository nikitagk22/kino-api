"""Tests for the Alloha fallback used by KP ids >= 15M."""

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


fallback = _load("alloha_kp_fallback_test", "scripts/alloha_kp_fallback.py")


class ParserTests(unittest.TestCase):
    def test_runtime_accepts_hh_mm_and_minutes(self):
        self.assertEqual(fallback.parse_runtime("01:46"), 106)
        self.assertEqual(fallback.parse_runtime("2:03"), 123)
        self.assertEqual(fallback.parse_runtime(95), 95)
        self.assertIsNone(fallback.parse_runtime("0:00"))
        self.assertIsNone(fallback.parse_runtime(None))

    def test_age_and_mpaa_normalization(self):
        self.assertEqual(fallback.parse_age_rating(18), "18+")
        self.assertEqual(fallback.parse_age_rating("age16"), "16+")
        self.assertEqual(fallback.parse_age_rating("12+"), "12+")
        self.assertIsNone(fallback.parse_age_rating(None))
        self.assertEqual(fallback.normalize_mpaa("pg13"), "PG-13")
        self.assertEqual(fallback.normalize_mpaa("R"), "R")
        self.assertIsNone(fallback.normalize_mpaa("unknown"))

    def test_english_text_rejects_non_latin_and_cyrillic(self):
        self.assertEqual(fallback.english_text("El niño"), "El niño")
        self.assertIsNone(fallback.english_text("十万狂花入梦来"))
        self.assertIsNone(fallback.english_text("Дом"))

    def test_payload_maps_only_russian_text_into_russian_fields(self):
        parsed = fallback.parse_payload({
            "name": "Мальчик",
            "original_name": "El niño",
            "description": "1976 год. В Рождество происходят события.",
            "tagline": "English tagline",
            "year": 2026,
            "genre": "драма",
            "country": "Испания",
            "poster": "https://example.test/poster.jpg",
            "runtime": "01:46",
            "rating": {"age": 18, "mpaa": "r", "kp": 7.1, "imdb": 5.5},
            "premiere": {"ru": "2026-11-26", "world": "2026-10-22"},
            "translations": [{"name": "Дублированный"}, {"name": "LostFilm"}, {"name": "Дублированный"}],
        })
        self.assertEqual(parsed["title_ru"], "Мальчик")
        self.assertEqual(parsed["original_title"], "El niño")
        self.assertEqual(parsed["title_en"], "El niño")
        self.assertEqual(parsed["overview_ru"], "1976 год. В Рождество происходят события.")
        self.assertIsNone(parsed["tagline_ru"])
        self.assertEqual(parsed["genres_ru"], "драма")
        self.assertEqual(parsed["countries_ru"], "Испания")
        self.assertEqual(parsed["age_rating"], "18+")
        self.assertEqual(parsed["rating_mpaa"], "R")
        self.assertEqual(parsed["rating_kp"], 7.1)
        self.assertEqual(parsed["rating_imdb"], 5.5)
        self.assertEqual(parsed["runtime"], 106)
        self.assertEqual(parsed["premiere_world"].isoformat(), "2026-10-22")
        self.assertEqual(parsed["premiere_ru"].isoformat(), "2026-11-26")
        self.assertEqual(parsed["voiceovers"], ["Дублированный", "LostFilm"])

    def test_english_payload_never_writes_russian_fields(self):
        parsed = fallback.parse_payload({
            "name": "The Boy",
            "original_name": "The Boy",
            "description": "English description",
            "genre": "drama",
            "country": "Spain",
        })
        self.assertIsNone(parsed["title_ru"])
        self.assertIsNone(parsed["overview_ru"])
        self.assertIsNone(parsed["genres_ru"])
        self.assertIsNone(parsed["countries_ru"])
        self.assertEqual(parsed["title_en"], "The Boy")

    def test_compact_payload_never_stores_iframe_or_translations(self):
        details = fallback.compact_details({
            "name": "Собирай и прославляй",
            "original_name": "Collect & Praise",
            "ids": {"kp": 15416798, "imdb": "tt43728785"},
            "translations": [{"iframe": "https://pirate.test/1"}],
            "iframe": "https://pirate.test/2",
            "token": "secret",
            "rating": {"imdb": 7.5},
        })
        self.assertNotIn("translations", details)
        self.assertNotIn("iframe", details)
        self.assertNotIn("token", details)
        self.assertEqual(details["ids"]["kp"], 15416798)
        self.assertEqual(details["rating"]["imdb"], 7.5)


class SqlTests(unittest.TestCase):
    def test_targets_only_high_ids_and_rechecks(self):
        sql = " ".join(fallback.TARGETS_SQL.split())
        self.assertIn("kp_id >= 15000000", sql)
        self.assertIn("tmdb_status IN ('done', 'ignored')", sql)
        self.assertIn("alloha_checked_at IS NULL", sql)
        self.assertIn("alloha_checked_at < NOW()", sql)
        self.assertIn("$4::boolean", sql)
        self.assertIn("ORDER BY popularity DESC NULLS LAST", sql)

    def test_update_replaces_non_russian_text_when_alloha_has_russian(self):
        sql = " ".join(fallback.UPDATE_SQL.split())
        self.assertIn("title_ru = CASE", sql)
        self.assertIn("COALESCE($3::text, title_ru)", sql)
        self.assertIn("overview_ru = CASE", sql)
        self.assertIn("COALESCE($6::text, overview_ru)", sql)
        self.assertIn("countries_ru = CASE", sql)
        self.assertIn("age_rating ~", sql)
        self.assertIn("alloha_details = $19::jsonb", sql)
        self.assertIn("voiceovers = $20::jsonb", sql)
        self.assertIn("alloha_voiceovers_checked_at = NOW()", sql)
        self.assertIn("alloha_checked_at = NOW()", sql)


if __name__ == "__main__":
    unittest.main()
