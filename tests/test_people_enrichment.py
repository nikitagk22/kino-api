"""Tests for the TMDB person enrichment worker."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from datetime import datetime, timezone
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


people = _load("people_enrichment_test", "scripts/people_enrichment.py")


class PersonParseTests(unittest.TestCase):
    def test_parses_russian_name_birthday_and_imdb_id(self):
        person = people.parse_person({
            "id": 819,
            "name": "Эдвард Нортон",
            "birthday": "1969-08-18",
            "deathday": None,
            "place_of_birth": "Boston, Massachusetts, USA",
            "gender": 2,
            "known_for_department": "Acting",
            "popularity": 6.445,
            "profile_path": "/photo.jpg",
            "external_ids": {"imdb_id": "nm0001570"},
        })
        self.assertEqual(person["id"], 819)
        self.assertEqual(person["name_ru"], "Эдвард Нортон")
        self.assertEqual(person["birth_date"], "1969-08-18")
        self.assertIsNone(person["death_date"])
        self.assertEqual(person["place_of_birth"], "Boston, Massachusetts, USA")
        self.assertEqual(person["gender"], 2)
        self.assertEqual(person["known_for_department"], "Acting")
        self.assertEqual(person["popularity"], 6.445)
        self.assertEqual(person["imdb_id"], "nm0001570")
        self.assertTrue(person["profile_path"].endswith("/photo.jpg"))

    def test_rejects_invalid_payload_and_imdb_id(self):
        self.assertIsNone(people.parse_person(None))
        self.assertIsNone(people.parse_person({"name": "Без ID"}))
        person = people.parse_person({"id": 1, "name": "Test", "external_ids": {"imdb_id": "tt123"}})
        self.assertIsNone(person["imdb_id"])

    def test_update_sql_never_overwrites_non_empty_values(self):
        sql = " ".join(people.UPDATE_SQL.split())
        self.assertIn("COALESCE(NULLIF(birth_date, ''), $3::text)", sql)
        self.assertIn("COALESCE(NULLIF(imdb_id, ''), $9::text)", sql)
        self.assertIn("WHEN name_ru ~ '[А-Яа-яЁё]' THEN name_ru", sql)
        self.assertIn("tmdb_person_checked_at = NOW()", sql)

    def test_queue_rotates_checked_people(self):
        sql = " ".join(people.QUEUE_SQL.split())
        self.assertIn("tmdb_person_checked_at IS NULL", sql)
        self.assertIn("tmdb_person_checked_at < NOW()", sql)
        self.assertIn("tmdb_person_status = 'error'", sql)
        self.assertIn("$3::int * INTERVAL '1 day'", sql)
        self.assertIn("ORDER BY (c.tmdb_person_checked_at IS NOT NULL)", sql)

    def test_next_run_at_uses_the_configured_timezone(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        nxt = people.next_run_at(now, 19, 0)
        self.assertEqual(nxt.isoformat(), "2026-12-06T16:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
