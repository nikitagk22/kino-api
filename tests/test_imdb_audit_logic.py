"""Regression tests for the IMDb audit and resolver type decisions.

The production scripts import ``aiohttp``/``asyncpg`` at module level, but the
logic under test is pure.  Stub those modules so the tests stay dependency-free.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from typing import Any, Dict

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


audit = _load("imdb_graphql_audit_test", "scripts/imdb_graphql_audit.py")
resolver = _load("resolve_imdb_ids_test", "scripts/resolve_imdb_ids.py")


def _row(**overrides: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "media_type": "movie",
        "title_ru": "Доктор Кто: Последнее рождество",
        "title_en": "Doctor Who: Last Christmas",
        "original_title": "Doctor Who: Last Christmas",
        "year": 2014,
        "runtime": 57,
    }
    row.update(overrides)
    return row


def _search(**overrides: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": "tt30491353",
        "titleText": {"text": "Kombinatsiya"},
        "originalTitleText": {"text": "Kombinatsiya"},
        "releaseYear": {"year": 2024},
        "releaseDate": {"year": 2024},
        "runtime": {"seconds": 50 * 60},
        "titleType": {"id": "tvSeries"},
    }
    data.update(overrides)
    return data


def _title(**overrides: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": "tt0000001",
        "titleText": {"text": "Doctor Who: Last Christmas"},
        "originalTitleText": {"text": "Doctor Who: Last Christmas"},
        "releaseYear": {"year": 2014},
        "titleType": {"id": "tvSpecial"},
        "akas": {"edges": []},
    }
    data.update(overrides)
    return data


class AuditDecisionTests(unittest.TestCase):
    def test_tv_special_is_valid_for_movie(self) -> None:
        valid, similarity, year_diff, type_ok, title_type = audit._decision(_row(), _title())
        self.assertTrue(valid)
        self.assertEqual(similarity, 1.0)
        self.assertEqual(year_diff, 0)
        self.assertTrue(type_ok)
        self.assertEqual(title_type, "tvSpecial")

    def test_episode_type_is_cleared(self) -> None:
        data = _title(titleType={"id": "tvEpisode"})
        valid, similarity, _, type_ok, title_type = audit._decision(_row(), data)
        self.assertFalse(valid)
        self.assertEqual(similarity, 1.0)
        self.assertFalse(type_ok)
        self.assertEqual(title_type, "tvEpisode")

    def test_missing_type_is_cleared(self) -> None:
        data = _title(titleType={})
        valid, *_ = audit._decision(_row(), data)
        self.assertFalse(valid)

    def test_tv_movie_is_valid_for_tv(self) -> None:
        row = _row(media_type="tv", title_en="Padre Pio: Between Heaven and Earth",
                   title_ru="Padre Pio - Tra cielo e terra", original_title="Padre Pio - Tra cielo e terra",
                   year=2000, runtime=91)
        data = _title(titleText={"text": "Padre Pio: Tra cielo e terra"},
                      originalTitleText={"text": "Padre Pio: Tra cielo e terra"},
                      releaseYear={"year": 2000}, titleType={"id": "tvMovie"})
        valid, *_ = audit._decision(row, data)
        self.assertTrue(valid)

    def test_different_title_same_year_is_kept(self) -> None:
        # A translated/transliterated title can look completely different;
        # year and type are the stronger signal here.
        data = _title(titleText={"text": "A Completely Different Film"},
                      originalTitleText={"text": "A Completely Different Film"})
        valid, similarity, *_ = audit._decision(_row(), data)
        self.assertTrue(valid)
        self.assertLess(similarity, 0.3)

    def test_different_title_large_year_gap_is_invalid(self) -> None:
        data = _title(titleText={"text": "A Completely Different Film"},
                      originalTitleText={"text": "A Completely Different Film"},
                      releaseYear={"year": 2009})
        valid, similarity, year_diff, *_ = audit._decision(_row(), data)
        self.assertFalse(valid)
        self.assertLess(similarity, 0.3)
        self.assertEqual(year_diff, 5)

    def test_exact_title_year_gap_is_kept_without_runtime(self) -> None:
        data = _title(releaseYear={"year": 2017})
        valid, similarity, year_diff, *_ = audit._decision(_row(), data)
        self.assertTrue(valid)
        self.assertEqual(similarity, 1.0)
        self.assertEqual(year_diff, 3)

    def test_exact_title_large_year_gap_with_close_runtime_is_kept(self) -> None:
        row = _row(title_ru="Chief Zabu", title_en="Chief Zabu", original_title="Chief Zabu",
                   year=2016, runtime=74)
        data = _title(titleText={"text": "Chief Zabu"}, originalTitleText={"text": "Chief Zabu"},
                      releaseYear={"year": 1986}, runtime={"seconds": 74 * 60},
                      titleType={"id": "movie"})
        valid, similarity, year_diff, *_ = audit._decision(row, data)
        self.assertTrue(valid)
        self.assertEqual(similarity, 1.0)
        self.assertEqual(year_diff, 30)

    def test_exact_title_large_year_gap_with_far_runtime_is_invalid(self) -> None:
        row = _row(title_ru="Ukwa", title_en="Ukwa", original_title="Ukwa",
                   year=2001, runtime=101)
        data = _title(titleText={"text": "Ukwa"}, originalTitleText={"text": "Ukwa"},
                      releaseYear={"year": 1995}, runtime={"seconds": 50 * 60},
                      titleType={"id": "video"})
        valid, similarity, year_diff, *_ = audit._decision(row, data)
        self.assertFalse(valid)
        self.assertEqual(similarity, 1.0)
        self.assertEqual(year_diff, 6)

    def test_aka_matches_localized_title(self) -> None:
        row = _row(title_ru="Возвращение", title_en="Vozvrashchenie", original_title=None,
                   year=2011, runtime=0)
        data = _title(titleText={"text": "Return"}, originalTitleText={"text": "Return"},
                      releaseYear={"year": 2011}, titleType={"id": "movie"},
                      akas={"edges": [{"node": {"text": "Возвращение"}}]})
        self.assertGreaterEqual(audit._title_similarity(row, data), 0.99)
        valid, *_ = audit._decision(row, data)
        self.assertTrue(valid)

    def test_release_date_rescues_production_year(self) -> None:
        row = _row(media_type="movie", title_ru="Only People", title_en="Only People",
                   original_title="Only People", year=2021, runtime=0)
        data = _title(titleText={"text": "Only People"}, originalTitleText={"text": "Only People"},
                      releaseYear={"year": 2018}, releaseDate={"year": 2021},
                      titleType={"id": "movie"})
        valid, _, year_diff, *_ = audit._decision(row, data)
        self.assertTrue(valid)
        self.assertEqual(year_diff, 0)

    def test_tv_series_allows_later_season_year(self) -> None:
        row = _row(media_type="tv", title_ru="After They Were Famous",
                   title_en="After They Were Famous", original_title="After They Were Famous",
                   year=2002, runtime=0)
        data = _title(titleText={"text": "After They Were Famous"},
                      originalTitleText={"text": "After They Were Famous"},
                      releaseYear={"year": 1999}, titleType={"id": "tvSeries"})
        valid, _, year_diff, *_ = audit._decision(row, data)
        self.assertTrue(valid)
        self.assertEqual(year_diff, 3)

    def test_unknown_runtime_short_is_valid(self) -> None:
        row = _row(title_ru="Efímera", title_en="Ephemeral", original_title="Epímera",
                   year=2012, runtime=0)
        data = _title(titleText={"text": "Ephemeral"}, originalTitleText={"text": "Efímera"},
                      releaseYear={"year": 2012}, titleType={"id": "short"})
        valid, *_ = audit._decision(row, data)
        self.assertTrue(valid)


class AliasGuardTests(unittest.TestCase):
    def test_alias_audit_clears_a_row_using_the_redirected_id(self) -> None:
        source = Path(audit.__file__).read_text(encoding="utf-8")
        self.assertIn("old_row_cleared", source)
        self.assertIn("WHERE imdb_id=$1", source)


class ResolverTypeTests(unittest.TestCase):
    def test_movie_accepts_tv_special_and_mini_series(self) -> None:
        self.assertTrue(resolver._type_matches("movie", "tvSpecial", 160))
        self.assertTrue(resolver._type_matches("movie", "tvMiniSeries", 170))

    def test_movie_rejects_episode(self) -> None:
        self.assertFalse(resolver._type_matches("movie", "tvEpisode", 45))

    def test_tv_accepts_tv_movie(self) -> None:
        self.assertTrue(resolver._type_matches("tv", "tvMovie", 91))

    def test_short_runtime_rules(self) -> None:
        self.assertTrue(resolver._type_matches("movie", "short", 0))
        self.assertTrue(resolver._type_matches("movie", "short", 31))
        self.assertFalse(resolver._type_matches("movie", "short", 90))

    def test_type_rank_prefers_primary_type(self) -> None:
        self.assertLess(
            resolver._type_rank("movie", "movie"),
            resolver._type_rank("movie", "tvSpecial"),
        )
        self.assertLess(
            resolver._type_rank("movie", "tvSpecial"),
            resolver._type_rank("movie", "short"),
        )

    def test_daily_covers_all_countries_and_weekly_is_russian(self) -> None:
        daily = resolver.daily_args(10)
        weekly = resolver.russian_args()
        self.assertEqual(resolver.DAILY_MIN_YEAR, 1980)
        self.assertEqual(daily.country, "")
        self.assertEqual(daily.exclude_country, "")
        self.assertEqual(daily.min_year, 1980)
        self.assertTrue(daily.missing_only)
        self.assertTrue(daily.queue)
        self.assertEqual(daily.recheck_days, resolver.RECHECK_DAYS)
        self.assertEqual(daily.limit, 10)
        self.assertEqual(weekly.country, resolver.COUNTRY)
        self.assertFalse(weekly.queue)
        self.assertEqual(weekly.limit, 0)

    def test_audit_and_resolver_default_to_1980(self) -> None:
        self.assertEqual(audit.MIN_YEAR, 1980)
        self.assertEqual(resolver.DAILY_MIN_YEAR, 1980)
        self.assertEqual(resolver.RECHECK_DAYS, 30)
        self.assertEqual(resolver.DATASET_MAX_AGE_HOURS, 12)

    def test_alias_match_accepts_localized_series(self) -> None:
        row = _row(media_type="tv", title_ru="После того, как они стали знаменитыми",
                   title_en="After They Were Famous", original_title="After They Were Famous",
                   year=2002, runtime=0)
        aliases = {"after they were famous": {"tt0270109"}}
        self.assertTrue(resolver.current_alias_matches(row, "tt0270109", aliases))


class SearchDecisionTests(unittest.TestCase):
    def test_transliterated_series_matches(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=2024, runtime=50)
        match = audit._search_match(row, [_search()])
        self.assertEqual(match["action"], "match")
        self.assertEqual(match["closest"]["imdb_id"], "tt30491353")
        self.assertGreaterEqual(match["closest"]["similarity"], 0.86)

    def test_release_date_rescues_older_release_year(self) -> None:
        row = _row(title_ru="Я иду играть", title_en="#Blue_Whale",
                   original_title="Я иду играть", year=2024, runtime=95)
        data = _search(
            id="tt15483510", titleText={"text": "#Blue_Whale"},
            originalTitleText={"text": "YA idu igrat"},
            releaseYear={"year": 2021}, releaseDate={"year": 2024},
            titleType={"id": "movie"}, runtime={"seconds": 91 * 60},
        )
        match = audit._search_match(row, [data])
        self.assertEqual(match["action"], "match")
        self.assertEqual(match["closest"]["year_diff"], 0)

    def test_year_outside_tolerance_is_rejected(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=2024, runtime=50)
        data = _search(releaseYear={"year": 2020}, releaseDate={"year": 2020})
        match = audit._search_match(row, [data])
        self.assertEqual(match["action"], "no_match")
        self.assertEqual(match["reason"], "year_mismatch")

    def test_episode_type_is_rejected(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=2024, runtime=50)
        data = _search(titleType={"id": "tvEpisode"})
        match = audit._search_match(row, [data])
        self.assertEqual(match["action"], "no_match")
        self.assertEqual(match["reason"], "type_mismatch")

    def test_unrelated_title_is_rejected(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=2024, runtime=50)
        data = _search(titleText={"text": "A Completely Different Show"},
                       originalTitleText={"text": "A Completely Different Show"})
        match = audit._search_match(row, [data])
        self.assertEqual(match["action"], "no_match")
        self.assertEqual(match["reason"], "title_mismatch")

    def test_runtime_mismatch_is_rejected(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=2024, runtime=50)
        data = _search(runtime={"seconds": 10 * 60})
        match = audit._search_match(row, [data])
        self.assertEqual(match["action"], "no_match")
        self.assertEqual(match["reason"], "runtime_mismatch")

    def test_subtitle_drop_alone_is_not_enough(self) -> None:
        row = _row(media_type="tv", title_ru="МосГаз. Дело № 10: Метроном",
                   title_en="MosGaz. Case No. 10: Metronome",
                   original_title="МосГаз. Дело № 10: Метроном", year=2024, runtime=0)
        data = _search(id="tt32059200", titleText={"text": "Mosgaz. Metronom"},
                       originalTitleText={"text": "Mosgaz. Metronom"},
                       releaseYear={"year": 2024}, releaseDate={"year": 2024},
                       titleType={"id": "tvSeries"}, runtime={"seconds": 51 * 60})
        match = audit._search_match(row, [data])
        self.assertEqual(match["action"], "no_match")
        self.assertEqual(match["reason"], "title_mismatch")
        self.assertTrue(match["closest"]["subset"])

    def test_common_word_subset_is_rejected(self) -> None:
        row = _row(media_type="movie", title_ru="Немой", title_en="The Mute",
                   original_title="Немой", year=2025, runtime=0)
        data = _search(id="tt36107791", titleText={"text": "The Cursed Alpha's Mute Bride"},
                       originalTitleText={"text": "The Cursed Alpha's Mute Bride"},
                       releaseYear={"year": 2025}, releaseDate={"year": 2025},
                       titleType={"id": "tvMiniSeries"}, runtime=None)
        match = audit._search_match(row, [data])
        self.assertEqual(match["action"], "no_match")
        self.assertEqual(match["reason"], "title_mismatch")

    def test_two_plausible_candidates_are_ambiguous(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=2024, runtime=50)
        first = _search(id="tt30491353")
        second = _search(id="tt99999999")
        match = audit._search_match(row, [first, second])
        self.assertEqual(match["action"], "ambiguous")
        self.assertEqual(match["reason"], "similar_candidates")

    def test_same_candidate_twice_is_not_ambiguous(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=2024, runtime=50)
        match = audit._search_match(row, [_search(), _search()])
        self.assertEqual(match["action"], "match")

    def test_unknown_year_is_rejected(self) -> None:
        row = _row(media_type="tv", title_ru="Комбинация", title_en="Kombinaciya",
                   original_title="Комбинация", year=None, runtime=50)
        match = audit._search_match(row, [_search()])
        self.assertEqual(match["action"], "no_match")
        self.assertEqual(match["reason"], "year_mismatch")

    def test_search_terms_prefer_latin_and_deduplicate(self) -> None:
        row = _row(title_en="Kombinaciya", original_title="Комбинация",
                   title_ru="Комбинация")
        self.assertEqual(audit._search_terms(row), ["Kombinaciya", "Комбинация"])

    def test_search_payload_parser_ignores_malformed_edges(self) -> None:
        payload = {"data": {"mainSearch": {"edges": [
            {"node": {"entity": {"id": "tt30491353"}}},
            {"node": {"entity": {"id": "not-an-id"}}},
            {"node": {}},
            {},
        ]}}}
        entities = audit._search_entities(payload)
        self.assertEqual([entity["id"] for entity in entities], ["tt30491353"])
        self.assertEqual(audit._search_entities(None), [])
        self.assertEqual(audit._search_entities({"data": None}), [])


class FakePool:
    def __init__(self, owner: Any = None, status: str = "UPDATE 1", rows: Any = None) -> None:
        self.owner = owner
        self.status = status
        self.rows = rows or []
        self.fetchval_calls = []
        self.execute_calls = []
        self.fetch_calls = []

    async def fetchval(self, query: str, *args: Any) -> Any:
        self.fetchval_calls.append((query, args))
        return self.owner

    async def execute(self, query: str, *args: Any) -> str:
        self.execute_calls.append((query, args))
        return self.status

    async def fetch(self, query: str, *args: Any) -> Any:
        self.fetch_calls.append((query, args))
        return self.rows


class FakeSearchClient:
    def __init__(self, entities: Any) -> None:
        self.entities = entities
        self.terms = []

    async def search(self, term: str, first: int = 8) -> Any:
        self.terms.append(term)
        return self.entities


class SearchWriteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        if not hasattr(audit.asyncpg, "UniqueViolationError"):
            audit.asyncpg.UniqueViolationError = type("UniqueViolationError", (Exception,), {})

    def _row(self) -> Dict[str, Any]:
        return {"id": 270483, "media_type": "tv"}

    async def test_dry_run_never_writes(self) -> None:
        pool = FakePool()
        match = {"closest": {"imdb_id": "tt30491353"}}
        action = await audit.apply_search_match(pool, self._row(), match, True)
        self.assertEqual(action, "would_fill")
        self.assertEqual(pool.execute_calls, [])

    async def test_owned_id_is_not_written(self) -> None:
        pool = FakePool(owner=1)
        match = {"closest": {"imdb_id": "tt30491353"}}
        action = await audit.apply_search_match(pool, self._row(), match, False)
        self.assertEqual(action, "id_taken")
        self.assertEqual(pool.execute_calls, [])

    async def test_write_requires_empty_imdb_id(self) -> None:
        pool = FakePool()
        match = {"closest": {"imdb_id": "tt30491353"}}
        action = await audit.apply_search_match(pool, self._row(), match, False)
        self.assertEqual(action, "filled")
        query, args = pool.execute_calls[0]
        self.assertIn("(imdb_id IS NULL OR imdb_id = '')", query)
        self.assertEqual(args, ("tt30491353", 270483, "tv"))

    async def test_zero_updated_rows_is_reported(self) -> None:
        pool = FakePool(status="UPDATE 0")
        match = {"closest": {"imdb_id": "tt30491353"}}
        action = await audit.apply_search_match(pool, self._row(), match, False)
        self.assertEqual(action, "not_updated")

    async def test_invalid_candidate_is_not_written(self) -> None:
        pool = FakePool()
        action = await audit.apply_search_match(pool, self._row(), {"closest": {"imdb_id": "bad"}}, False)
        self.assertEqual(action, "invalid_candidate")

    async def test_search_targets_skip_recently_checked(self) -> None:
        pool = FakePool(rows=[])
        await audit.load_search_targets(pool, 400, 2024, "Россия", recheck_days=30)
        query, args = pool.fetch_calls[0]
        self.assertIn("imdb_search_checked_at", query)
        self.assertIn("(imdb_id IS NULL OR imdb_id = '')", query)
        self.assertEqual(args, (2024, "Россия", 30, "", 0.0, 400))

    async def test_non_russian_search_excludes_russia_and_keeps_popular(self) -> None:
        pool = FakePool(rows=[])
        await audit.load_search_targets(
            pool, 400, 2000, "", recheck_days=30,
            exclude_country="Россия", min_popularity=5,
        )
        query, args = pool.fetch_calls[0]
        self.assertIn("countries_ru NOT ILIKE", query)
        self.assertIn("COALESCE(popularity, 0) >= $5", query)
        self.assertEqual(args, (2000, "", 30, "Россия", 5.0, 400))

    async def test_marker_does_not_touch_existing_ids(self) -> None:
        pool = FakePool()
        await audit.mark_search_checked(pool, [{"id": 1, "media_type": "movie"}])
        query, args = pool.execute_calls[0]
        self.assertIn("(i.imdb_id IS NULL OR i.imdb_id = '')", query)
        self.assertEqual(args, ([1], ["movie"]))

    def _target(self) -> Dict[str, Any]:
        return {
            "id": 714567, "media_type": "movie", "title_ru": "Я иду играть",
            "title_en": "#Blue_Whale", "original_title": "Я иду играть",
            "year": 2024, "runtime": 95, "imdb_id": None,
        }

    def _match(self) -> Dict[str, Any]:
        return _search(
            id="tt15483510", titleText={"text": "#Blue_Whale"},
            originalTitleText={"text": "YA idu igrat"},
            releaseYear={"year": 2021}, releaseDate={"year": 2024},
            titleType={"id": "movie"}, runtime={"seconds": 91 * 60},
        )

    async def test_search_missing_fills_and_clears_cache(self) -> None:
        pool = FakePool(rows=[self._target()])
        client = FakeSearchClient([self._match()])
        counts, report = await audit.search_missing(
            pool, client, 1, 2024, "Россия", False, [714567], 30,
        )
        self.assertEqual(counts["filled"], 1)
        queries = [query for query, _ in pool.execute_calls]
        self.assertTrue(any("DELETE FROM api_response_cache" in query for query in queries))
        self.assertTrue(any("imdb_id=$1" in query for query in queries))
        self.assertEqual(report[0]["action"], "filled")
        self.assertEqual(report[0]["imdb_id"], "tt15483510")

    async def test_search_missing_marks_no_match(self) -> None:
        pool = FakePool(rows=[self._target()])
        client = FakeSearchClient([])
        counts, _ = await audit.search_missing(
            pool, client, 1, 2024, "Россия", False, [714567], 30,
        )
        self.assertEqual(counts["no_match"], 1)
        queries = [query for query, _ in pool.execute_calls]
        self.assertTrue(any("imdb_search_checked_at = NOW()" in query for query in queries))
        self.assertFalse(any("DELETE FROM api_response_cache" in query for query in queries))

    async def test_search_missing_dry_run_does_not_write(self) -> None:
        pool = FakePool(rows=[self._target()])
        client = FakeSearchClient([self._match()])
        counts, report = await audit.search_missing(
            pool, client, 1, 2024, "Россия", True, [714567], 30,
        )
        self.assertEqual(counts["would_fill"], 1)
        self.assertEqual(pool.execute_calls, [])
        self.assertEqual(report[0]["action"], "would_fill")

    async def test_search_missing_marks_ambiguous(self) -> None:
        pool = FakePool(rows=[self._target()])
        second = {**self._match(), "id": "tt99999999"}
        client = FakeSearchClient([self._match(), second])
        counts, report = await audit.search_missing(
            pool, client, 1, 2024, "Россия", False, [714567], 30,
        )
        self.assertEqual(counts["ambiguous"], 1)
        self.assertEqual(report[0]["action"], "ambiguous")
        queries = [query for query, _ in pool.execute_calls]
        self.assertTrue(any("imdb_search_checked_at = NOW()" in query for query in queries))
        self.assertFalse(any("DELETE FROM api_response_cache" in query for query in queries))


class ResolverTargetSqlTests(unittest.IsolatedAsyncioTestCase):
    async def test_daily_queue_covers_all_countries_and_rechecks(self) -> None:
        class Pool:
            def __init__(self) -> None:
                self.sql = ""
                self.params: tuple[Any, ...] = ()

            async def fetch(self, sql: str, *params: Any):
                self.sql = sql
                self.params = params
                return []

        pool = Pool()
        await resolver.load_targets(
            pool, 2000, "", limit=10, missing_only=True,
            exclude_country="", queue=True, recheck_days=30,
        )
        sql = " ".join(pool.sql.split())
        self.assertIn("year >= $1", sql)
        self.assertNotIn("NOT ILIKE", sql)
        self.assertIn(
            "imdb_search_checked_at IS NULL OR imdb_search_checked_at < NOW() - "
            "($2::int * INTERVAL '1 day')",
            sql,
        )
        self.assertEqual(pool.params, (2000, 30, 10))


class DatasetFreshnessTests(unittest.TestCase):
    def test_dataset_is_reused_only_when_fresh_and_complete(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "title.basics.tsv.gz"
            path.write_bytes(b"x" * 100)
            now = time.time()
            self.assertTrue(resolver.dataset_is_fresh(path, 50, 12, now=now))
            os.utime(path, (now - 13 * 3600, now - 13 * 3600))
            self.assertFalse(resolver.dataset_is_fresh(path, 50, 12, now=now))
            self.assertFalse(resolver.dataset_is_fresh(path, 200, 12, now=now))
            self.assertFalse(resolver.dataset_is_fresh(Path(directory) / "missing", 50, 12, now=now))


if __name__ == "__main__":
    unittest.main()
