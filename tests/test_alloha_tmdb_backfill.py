"""Tests for the Alloha TMDB-id backfill."""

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


backfill = _load("alloha_tmdb_backfill_test", "scripts/alloha_tmdb_backfill.py")


class DetailParseTests(unittest.TestCase):
    def test_parses_a_single_detail_card(self):
        payload = {"data": {
            "name": "Матрица",
            "original_name": "The Matrix",
            "year": 1999,
            "ids": {"kp": 301, "imdb": "tt0133093", "tmdb": 603},
            "category": {"slug": "movie"},
        }}
        items = backfill.detail_items(payload)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kp_id"], 301)
        self.assertEqual(items[0]["tmdb_id"], 603)
        self.assertEqual(items[0]["media_type"], "movie")

    def test_parses_a_list_and_skips_unusable_cards(self):
        payload = {"data": [
            {"name": "Сериал", "year": 2024, "ids": {"kp": 1, "tmdb": 2}, "category": {"slug": "serial"}},
            {"name": "Без категории", "ids": {"kp": 3}},
            None,
        ]}
        items = backfill.detail_items(payload)
        self.assertEqual([item["kp_id"] for item in items], [1])
        self.assertEqual(items[0]["media_type"], "tv")

    def test_target_query_only_touches_missing_kp_rows(self):
        sql = " ".join(backfill.TARGETS_SQL.split())
        self.assertIn("kp_id IS NULL", sql)
        self.assertIn("id > 0", sql)
        self.assertIn("tmdb_status IN ('done', 'ignored')", sql)
        self.assertIn("alloha_tmdb_checked_at IS NULL", sql)
        self.assertIn("alloha_tmdb_status = 'error'", sql)
        self.assertIn("ORDER BY alloha_tmdb_checked_at NULLS FIRST", sql)

    def test_daemon_schedule_uses_minsk_time(self):
        now = datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc)
        target = backfill.next_run_at(now, 9, 0, "Europe/Minsk")
        self.assertEqual(target.isoformat(), "2026-12-06T06:00:00+00:00")
        next_day = backfill.next_run_at(
            datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc), 9, 0, "Europe/Minsk"
        )
        self.assertEqual(next_day.isoformat(), "2026-12-07T06:00:00+00:00")

    def test_daemon_limit_and_rps_are_bounded(self):
        self.assertGreater(backfill.LIMIT, 0)
        self.assertGreater(backfill.RPS, 0)
        self.assertEqual(backfill.JOB_NAME, "alloha-tmdb-backfill")

    def test_rate_limit_retry_is_bounded(self):
        self.assertTrue(backfill.retry_provider_failure(429, 0))
        self.assertTrue(backfill.retry_provider_failure(429, backfill.PROVIDER_RETRY_LIMIT - 1))
        self.assertFalse(backfill.retry_provider_failure(429, backfill.PROVIDER_RETRY_LIMIT))
        self.assertFalse(backfill.retry_provider_failure(401, 0))
        self.assertFalse(backfill.retry_provider_failure(500, 0))
        self.assertFalse(backfill.retry_provider_failure(None, 0))

    def test_per_title_4xx_is_not_a_provider_failure(self):
        self.assertTrue(backfill.detail_status_is_missing(404))
        self.assertTrue(backfill.detail_status_is_missing(400))
        self.assertFalse(backfill.detail_status_is_missing(401))
        self.assertFalse(backfill.detail_status_is_missing(403))
        self.assertFalse(backfill.detail_status_is_missing(429))
        self.assertFalse(backfill.detail_status_is_missing(500))
        self.assertFalse(backfill.detail_status_is_missing(200))

    def test_retry_after_reads_provider_headers(self):
        self.assertEqual(backfill.retry_after_seconds({"Retry-After": "30"}, now=1000), 30)
        self.assertEqual(
            backfill.retry_after_seconds({"X-RateLimit-Reset": "1060"}, now=1000), 60,
        )
        self.assertEqual(
            backfill.retry_after_seconds({}, now=1000), backfill.PROVIDER_RETRY_WAIT_SEC,
        )
        self.assertEqual(
            backfill.retry_after_seconds({"Retry-After": "bad"}, now=1000),
            backfill.PROVIDER_RETRY_WAIT_SEC,
        )

    def test_attempt_marker_rotates_the_queue(self):
        sql = " ".join(backfill.MARK_ATTEMPT_SQL.split())
        self.assertIn("alloha_tmdb_checked_at = NOW()", sql)
        self.assertIn("alloha_tmdb_status = $3::varchar(20)", sql)

    def test_filled_mapping_invalidates_title_cache(self):
        source = Path(backfill.__file__).read_text(encoding="utf-8")
        self.assertIn("invalidate_title_cache(pool, row[\"id\"], row[\"media_type\"])", source)
        self.assertIn("DELETE FROM api_response_cache WHERE cache_key LIKE $1", source)


if __name__ == "__main__":
    unittest.main()
