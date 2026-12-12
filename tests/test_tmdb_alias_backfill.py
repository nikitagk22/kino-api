"""Tests for the TMDB alternative-title backfill."""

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


backfill = _load("tmdb_alias_backfill_test", "scripts/tmdb_alias_backfill.py")


class AliasTests(unittest.TestCase):
    def test_collects_tv_results_and_skips_primary_titles(self):
        payload = {"results": [
            {"iso_3166_1": "RU", "title": "Записки аптекаря"},
            {"iso_3166_1": "RU", "title": "Монолог фармацевта"},
            {"iso_3166_1": "US", "title": "The Apothecary Diaries"},
        ]}
        self.assertEqual(
            backfill.collect_aliases(payload, "tv", ("Монолог фармацевта",)),
            ["Записки аптекаря", "The Apothecary Diaries"],
        )

    def test_collects_movie_titles_and_deduplicates(self):
        payload = {"titles": [{"title": "Другое имя"}, {"title": " другое имя "}]}
        self.assertEqual(backfill.collect_aliases(payload, "movie", ()), ["Другое имя"])

    def test_rejects_empty_control_and_overlong_aliases(self):
        payload = {"titles": [
            {"title": ""},
            {"title": "A\x00B"},
            {"title": "x" * 401},
            {"title": "ok"},
        ]}
        self.assertEqual(backfill.collect_aliases(payload, "movie", ()), ["ok"])

    def test_target_query_is_rotating(self):
        sql = " ".join(backfill.TARGETS_SQL.split())
        self.assertIn("tmdb_alias_checked_at IS NULL", sql)
        self.assertIn("tmdb_alias_checked_at < NOW()", sql)
        self.assertIn("ORDER BY tmdb_alias_checked_at ASC NULLS FIRST", sql)

    def test_404_is_marked_checked_instead_of_retried(self):
        self.assertEqual(backfill.alias_status_action(200), "parse")
        self.assertEqual(backfill.alias_status_action(404), "missing")
        self.assertEqual(backfill.alias_status_action(401), "abort")
        self.assertEqual(backfill.alias_status_action(403), "abort")
        self.assertEqual(backfill.alias_status_action(429), "error")
        self.assertEqual(backfill.alias_status_action(0), "error")
        source = Path(backfill.__file__).read_text(encoding="utf-8")
        self.assertIn('if action == "missing"', source)
        self.assertIn('await pool.execute(MARK_SQL, row["id"], row["media_type"])', source)

    def test_transient_failures_are_retried(self):
        source = Path(backfill.__file__).read_text(encoding="utf-8")
        self.assertIn("response.status in (429, 500, 502, 503, 504)", source)
        self.assertIn("for attempt in range(3)", source)


if __name__ == "__main__":
    unittest.main()
