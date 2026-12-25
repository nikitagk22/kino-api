"""Tests for the Kinopoisk seasons/episode dates sync.

No network and no database are used: the module-level ``aiohttp``/``asyncpg``
imports are stubbed and all work goes through fake pools, connections and
sessions.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _ClientTimeout:
    def __init__(self, total=None, **kwargs):
        self.total = total


class _ClientError(Exception):
    pass


aiohttp_stub = sys.modules.get("aiohttp")
if aiohttp_stub is None:
    aiohttp_stub = types.ModuleType("aiohttp")
# Other test modules may have installed a bare aiohttp stub first; add the
# attributes this script needs without replacing that shared module.
aiohttp_stub.ClientTimeout = _ClientTimeout
aiohttp_stub.ClientError = _ClientError
sys.modules["aiohttp"] = aiohttp_stub
sys.modules.setdefault("asyncpg", types.ModuleType("asyncpg"))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


seasons_sync = _load("kp_seasons_sync_test", "scripts/kp_seasons_sync.py")


SAMPLE = {
    "total": 2,
    "items": [
        {
            "number": 1,
            "episodes": [
                {
                    "seasonNumber": 1,
                    "episodeNumber": 2,
                    "nameRu": None,
                    "nameEn": "The Second",
                    "synopsis": "Второй эпизод",
                    "releaseDate": "2024-03-10",
                },
                {
                    "seasonNumber": 1,
                    "episodeNumber": 1,
                    "nameRu": "Первый",
                    "nameEn": None,
                    "synopsis": None,
                    "releaseDate": "2024-03-03",
                },
            ],
        },
        {
            "number": 2,
            "episodes": [
                {
                    "seasonNumber": 2,
                    "episodeNumber": 1,
                    "nameRu": "",
                    "nameEn": "   ",
                    "synopsis": "",
                    "releaseDate": "not-a-date",
                }
            ],
        },
    ],
}


class FakeConnection:
    def __init__(self, season_ids=None):
        self.calls = []
        self.season_ids = list(season_ids or [901, 902])
        self._next_season = 0

    async def fetchval(self, query, *args):
        self.calls.append(("fetchval", query, args))
        if "INSERT INTO seasons" in query:
            value = self.season_ids[self._next_season]
            self._next_season += 1
            return value
        return None

    async def execute(self, query, *args):
        self.calls.append(("execute", query, args))
        return "INSERT 0 1"


class FakeAcquire:
    def __init__(self, pool):
        self.pool = pool

    async def __aenter__(self):
        self.pool.acquires += 1
        if self.pool.forbid_acquire:
            raise AssertionError("database should not be touched")
        return self.pool.connection

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakePool:
    def __init__(self, connection=None, rows=None, reserve="ok", season_cards=None):
        self.connection = connection or FakeConnection()
        self.rows = list(rows or [])
        self.season_cards = list(season_cards or [])
        self.reserve = reserve
        self.forbid_acquire = False
        self.acquires = 0
        self.fetch_calls = []
        self.budget_calls = []

    async def fetch(self, query, *args):
        self.fetch_calls.append((query, args))
        if "FROM kp_season_cards" in query:
            return [dict(row) for row in self.season_cards]
        return [dict(row) for row in self.rows]

    async def execute(self, query, *args):
        self.fetch_calls.append((query, args))
        return "UPDATE 1"

    async def fetchval(self, query, *args):
        if "reserve_provider_request" in query:
            self.budget_calls.append((query, args))
            return self.reserve
        return "ok"

    def acquire(self):
        return FakeAcquire(self)


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload

    async def json(self, content_type=None):
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeSession:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        if not self.responses:
            raise AssertionError(f"unexpected request: {url}")
        status, payload = self.responses.pop(0)
        return FakeResponse(status, payload)


def run_args(**overrides):
    values = {
        "ids": [],
        "limit": 500,
        "rps": 10000.0,
        "dry_run": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class NormalizeTests(unittest.TestCase):
    def test_sorted_seasons_and_earliest_episode_air_date(self):
        result = seasons_sync.normalize_seasons(SAMPLE)
        self.assertEqual([season["season_number"] for season in result], [1, 2])
        self.assertEqual(result[0]["episode_count"], 2)
        self.assertEqual(result[0]["air_date"], "2024-03-03")
        self.assertEqual([ep["episode_number"] for ep in result[0]["episodes"]], [1, 2])
        self.assertEqual(result[1]["air_date"], None)

    def test_empty_and_wrong_language_text_becomes_none(self):
        self.assertIsNone(seasons_sync.russian_text("English only"))
        self.assertIsNone(seasons_sync.russian_text("   "))
        self.assertIsNone(seasons_sync.russian_text(None))
        self.assertIsNone(seasons_sync.english_text("Игра в кальмара"))
        self.assertIsNone(seasons_sync.english_text("  "))
        self.assertEqual(seasons_sync.english_text("Squid Game"), "Squid Game")

    def test_invalid_dates_are_rejected(self):
        self.assertIsNone(seasons_sync.valid_date("2024-02-30"))
        self.assertIsNone(seasons_sync.valid_date("2024-3-3"))
        self.assertIsNone(seasons_sync.valid_date(""))
        self.assertEqual(seasons_sync.valid_date("2024-03-03"), "2024-03-03")

    def test_duplicate_episode_number_is_written_once(self):
        payload = {
            "items": [
                {
                    "number": 1,
                    "episodes": [
                        {"episodeNumber": 1, "releaseDate": "2024-03-03"},
                        {"episodeNumber": 1, "releaseDate": "2024-03-04"},
                    ],
                }
            ]
        }
        result = seasons_sync.normalize_seasons(payload)
        self.assertEqual(len(result[0]["episodes"]), 1)
        self.assertEqual(result[0]["air_date"], "2024-03-04")


class SyncShowTests(unittest.TestCase):
    def test_upsert_params_map_season_and_episodes(self):
        connection = FakeConnection([901, 902])
        pool = FakePool(connection)
        result = asyncio.run(seasons_sync.sync_show(pool, 555, SAMPLE))

        self.assertEqual(result, {"seasons": 2, "episodes": 3, "empty": 0})
        season_calls = [call for call in connection.calls if "INSERT INTO seasons" in call[1]]
        episode_calls = [call for call in connection.calls if "INSERT INTO episodes" in call[1]]

        self.assertEqual(
            [call[2] for call in season_calls],
            [
                (555, 1, None, None, None, 2, "2024-03-03"),
                (555, 2, None, None, None, 1, None),
            ],
        )
        self.assertEqual(
            [call[2] for call in episode_calls],
            [
                (901, 1, "Первый", None, None, "2024-03-03"),
                (901, 2, None, "The Second", "Второй эпизод", "2024-03-10"),
                (902, 1, None, None, None, None),
            ],
        )

    def test_upsert_sql_never_overwrites_nonempty_names_with_empty(self):
        season_sql = " ".join(seasons_sync.SEASON_UPSERT_SQL.split())
        episode_sql = " ".join(seasons_sync.EPISODE_UPSERT_SQL.split())
        for sql, table in ((season_sql, "seasons"), (episode_sql, "episodes")):
            for column in ("name_ru", "name_en", "overview_ru"):
                self.assertIn(
                    f"WHEN {table}.{column} IS NULL OR btrim({table}.{column}) = '' "
                    f"THEN EXCLUDED.{column} ELSE {table}.{column}",
                    sql,
                )
        self.assertNotIn("rating_tmdb", episode_sql)
        self.assertNotIn("still_path", episode_sql)
        self.assertNotIn("runtime", episode_sql)

    def test_conflict_targets_match_the_real_unique_constraints(self):
        self.assertIn(
            "ON CONFLICT (tmdb_id, season_number)", seasons_sync.SEASON_UPSERT_SQL
        )
        self.assertIn(
            "ON CONFLICT (season_id, episode_number)",
            seasons_sync.EPISODE_UPSERT_SQL,
        )

    def test_air_date_only_updates_to_a_valid_value(self):
        self.assertIn(
            "air_date = COALESCE(EXCLUDED.air_date, seasons.air_date)",
            " ".join(seasons_sync.SEASON_UPSERT_SQL.split()),
        )
        self.assertIn(
            "air_date = COALESCE(EXCLUDED.air_date, episodes.air_date)",
            " ".join(seasons_sync.EPISODE_UPSERT_SQL.split()),
        )

    def test_dry_run_does_not_touch_the_database(self):
        pool = FakePool()
        pool.forbid_acquire = True
        result = asyncio.run(seasons_sync.sync_show(pool, 555, SAMPLE, dry_run=True))
        self.assertEqual(result, {"seasons": 2, "episodes": 3, "empty": 0})
        self.assertEqual(pool.acquires, 0)
        self.assertEqual(pool.connection.calls, [])

    def test_season_card_remaps_its_only_season_to_the_target_number(self):
        connection = FakeConnection([901])
        pool = FakePool(connection)
        payload = {"items": [{
            "number": 1,
            "episodes": [{"episodeNumber": 1, "releaseDate": "2025-11-23"}],
        }]}
        result = asyncio.run(seasons_sync.sync_season_card(
            pool, 248189, 5, payload, kp_season_number=1,
        ))
        self.assertEqual(result["seasons"], 1)
        season_calls = [call for call in connection.calls if "INSERT INTO seasons" in call[1]]
        self.assertEqual(season_calls[0][2][:2], (248189, 5))


class RunTests(unittest.TestCase):
    def test_15m_kp_ids_are_skipped_before_any_request(self):
        pool = FakePool(
            rows=[
                {
                    "id": 100,
                    "media_type": "tv",
                    "kp_id": 15_000_000,
                    "title_ru": "Тест",
                    "title_en": "Test",
                    "popularity": 1.0,
                }
            ]
        )
        session = FakeSession([])
        stats = asyncio.run(
            seasons_sync.run(run_args(limit=1), pool, session, key="test-key")
        )
        self.assertEqual(stats["skipped_15m"], 1)
        self.assertEqual(stats["rows"], 1)
        self.assertEqual(pool.budget_calls, [])
        self.assertEqual(session.urls, [])

    def test_run_uses_season_card_mapping_and_skips_that_main_season(self):
        pool = FakePool(
            rows=[{"id": 248189, "media_type": "tv", "kp_id": 5399286}],
            season_cards=[{
                "tmdb_id": 248189, "season_number": 5,
                "kp_id": 10213063, "kp_season_number": 1,
            }],
            connection=FakeConnection([901, 902, 903]),
        )
        mapped_payload = {"items": [{
            "number": 1,
            "episodes": [{"episodeNumber": 1, "releaseDate": "2025-11-23"}],
        }]}
        session = FakeSession([(200, SAMPLE), (200, mapped_payload)])
        stats = asyncio.run(
            seasons_sync.run(run_args(limit=1), pool, session, key="test-key")
        )
        self.assertEqual(len(session.urls), 2)
        self.assertEqual(stats["mapped_seasons"], 1)
        season_calls = [
            call for call in pool.connection.calls if "INSERT INTO seasons" in call[1]
        ]
        # SAMPLE has seasons 1 and 2; season 5 comes from the mapped card.
        self.assertEqual([call[2][1] for call in season_calls], [1, 2, 5])
        self.assertEqual(season_calls[-1][2][6], "2025-11-23")

    def test_http_400_is_counted_without_writing(self):
        pool = FakePool(rows=[{"id": 100, "media_type": "tv", "kp_id": 123}])
        session = FakeSession([(400, None)])
        stats = asyncio.run(
            seasons_sync.run(run_args(limit=1), pool, session, key="test-key")
        )
        self.assertEqual(stats["http_400"], 1)
        self.assertEqual(stats["seasons"], 0)
        self.assertEqual(stats["episodes"], 0)
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(pool.connection.calls, [])

    def test_empty_response_is_counted(self):
        pool = FakePool(rows=[{"id": 100, "media_type": "tv", "kp_id": 123}])
        session = FakeSession([(200, {"total": 0, "items": []})])
        stats = asyncio.run(
            seasons_sync.run(run_args(limit=1), pool, session, key="test-key")
        )
        self.assertEqual(stats["empty"], 1)
        self.assertEqual(stats["seasons"], 0)
        self.assertEqual(stats["episodes"], 0)
        self.assertEqual(pool.connection.calls, [])
        self.assertTrue(any("kp_seasons_checked_at = NOW()" in call[0] for call in pool.fetch_calls))

    def test_transient_errors_do_not_mark_the_show_checked(self):
        for status in (429, 500):
            pool = FakePool(rows=[{"id": 100, "media_type": "tv", "kp_id": 123}])
            session = FakeSession([(status, None)])
            stats = asyncio.run(
                seasons_sync.run(run_args(limit=1), pool, session, key="test-key")
            )
            self.assertFalse(any("kp_seasons_checked_at = NOW()" in call[0] for call in pool.fetch_calls))
            self.assertEqual(stats["seasons"], 0)

    def test_dry_run_run_writes_nothing(self):
        pool = FakePool(rows=[{"id": 100, "media_type": "tv", "kp_id": 123}])
        session = FakeSession([(200, SAMPLE)])
        stats = asyncio.run(
            seasons_sync.run(
                run_args(limit=1, dry_run=True), pool, session, key="test-key"
            )
        )
        self.assertEqual(stats["seasons"], 2)
        self.assertEqual(stats["episodes"], 3)
        self.assertEqual(pool.connection.calls, [])

    def test_ids_and_limit_are_forwarded_to_selection(self):
        pool = FakePool(rows=[])
        session = FakeSession([])
        asyncio.run(
            seasons_sync.run(
                run_args(ids=[1399, 1668], limit=2), pool, session, key="test-key"
            )
        )
        query, args = pool.fetch_calls[0]
        self.assertIn("id = ANY($1::bigint[])", query)
        self.assertEqual(args, ([1399, 1668], 2, seasons_sync.RECHECK_DAYS))


class CliTests(unittest.TestCase):
    def test_parse_ids_accepts_commas_and_spaces(self):
        self.assertEqual(
            seasons_sync.parse_ids("1399, 1668  2000"), [1399, 1668, 2000]
        )
        self.assertEqual(seasons_sync.parse_ids("1399,1399"), [1399])
        with self.assertRaises(ValueError):
            seasons_sync.parse_ids("abc")

    def test_targets_sql_uses_popularity_and_kp_tv_rows(self):
        sql = " ".join(seasons_sync.TARGETS_SQL.split())
        self.assertIn("media_type = 'tv'", sql)
        self.assertIn("tmdb_status IN ('done', 'ignored')", sql)
        self.assertIn("kp_id IS NOT NULL", sql)
        self.assertIn("kp_seasons_checked_at IS NULL", sql)
        self.assertIn("ORDER BY kp_seasons_checked_at ASC NULLS FIRST", sql)
        self.assertIn("LIMIT $2", sql)

    def test_description_worker_also_covers_kp_only_rows(self):
        source = (ROOT / "scripts" / "kp_description_worker.py").read_text(encoding="utf-8")
        self.assertIn("tmdb_status IN ('done', 'ignored')", source)


if __name__ == "__main__":
    unittest.main()
