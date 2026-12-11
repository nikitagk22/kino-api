"""Tests for the missing-episode backfill worker."""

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
    spec.loader.exec_module(module)
    return module


backfill = _load("backfill_missing_episodes_test", "scripts/backfill_missing_episodes.py")


class EpisodeBackfillTests(unittest.TestCase):
    def test_builds_bilingual_episode_rows(self):
        rows = backfill.episode_rows(
            {"episodes": [
                {"episode_number": 1, "name": "Пилот", "overview": "Русское описание", "air_date": "2024-01-01", "runtime": 45, "vote_average": 8.1, "still_path": "/ru.jpg"},
                {"episode_number": 2, "name": "Episode 2", "overview": "English fallback", "air_date": "2024-01-08"},
            ]},
            {"episodes": [
                {"episode_number": 1, "name": "Pilot", "overview": "English description", "air_date": "2024-01-01", "runtime": 45, "vote_average": 8.1, "still_path": "/en.jpg"},
                {"episode_number": 2, "name": "Second", "overview": "Second description", "air_date": "2024-01-08"},
            ]},
        )
        self.assertEqual([row["episode_number"] for row in rows], [1, 2])
        self.assertEqual(rows[0]["name_ru"], "Пилот")
        self.assertEqual(rows[0]["name_en"], "Pilot")
        self.assertEqual(rows[0]["overview_ru"], "Русское описание")
        self.assertEqual(rows[0]["overview_en"], "English description")
        self.assertEqual(rows[0]["still_path"], "https://image.tmdb.org/t/p/w300/en.jpg")
        self.assertEqual(rows[1]["name_en"], "Second")
        self.assertIsNone(rows[1]["name_ru"])
        self.assertIsNone(rows[1]["overview_ru"])

    def test_rejects_invalid_dates_and_non_latin_names(self):
        self.assertIsNone(backfill.valid_date("2024-13-40"))
        self.assertIsNone(backfill.english_text("Игра в кальмара"))
        self.assertIsNone(backfill.english_text("ちびまる子ちゃん"))
        self.assertEqual(backfill.english_text("Squid Game"), "Squid Game")

    def test_targets_positive_gaps_and_marks_checked(self):
        sql = " ".join(backfill.TARGETS_SQL.split())
        self.assertIn("COALESCE(s.episode_count, 0) > 0", sql)
        self.assertIn("(SELECT count(*) FROM episodes e WHERE e.season_id = s.id) < COALESCE(s.episode_count, 0)", sql)
        self.assertIn("episodes_checked_at", sql)
        mark = " ".join(backfill.MARK_SEASON_SQL.split())
        self.assertIn("episodes_checked_at=NOW()", mark)
        self.assertNotIn("updated_at", mark)

    def test_upsert_never_clears_existing_episode_fields(self):
        sql = " ".join(backfill.UPSERT_EPISODE_SQL.split())
        for field in ("name_ru", "name_en", "overview_ru", "overview_en", "air_date", "runtime", "still_path"):
            self.assertIn(f"{field}=COALESCE(EXCLUDED.{field}, episodes.{field})", sql)


if __name__ == "__main__":
    unittest.main()
