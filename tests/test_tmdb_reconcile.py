"""Tests for type-aware TMDB investigation and reconciliation decisions."""

from __future__ import annotations

import sys
import types
import unittest

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))

import asyncio
from unittest.mock import patch

from provider_budget import BudgetReservation
from tmdb_reconcile import (
    Candidate,
    TmdbClient,
    decide,
    find_url,
    other_type,
    record_matches,
    title_url,
)


def _row(**overrides):
    row = {
        "id": 100, "media_type": "movie", "title_ru": "Тестовый фильм",
        "title_en": "Test Film", "original_title": "Test Film", "year": 2020,
        "imdb_id": "tt1234567", "kp_id": None,
    }
    row.update(overrides)
    return row


def _data(title="Test Film", year=2020, imdb="tt1234567", **extra):
    data = {
        "title": title, "original_title": title, "release_date": f"{year}-01-01",
        "external_ids": {"imdb_id": imdb},
    }
    data.update(extra)
    return data


def _tv(title="Test Film", year=2020, imdb="tt1234567"):
    return {
        "name": title, "original_name": title, "first_air_date": f"{year}-01-01",
        "external_ids": {"imdb_id": imdb},
    }


class UrlTests(unittest.TestCase):
    def test_title_url_always_contains_media_type_and_id(self) -> None:
        self.assertEqual(title_url("https://tmdb/3", "movie", 42), "https://tmdb/3/movie/42")
        self.assertEqual(title_url("https://tmdb/3/", "tv", 42), "https://tmdb/3/tv/42")
        with self.assertRaises(ValueError):
            title_url("https://tmdb/3", "person", 42)
        with self.assertRaises(ValueError):
            title_url("https://tmdb/3", "movie", 0)

    def test_other_type(self) -> None:
        self.assertEqual(other_type("movie"), "tv")
        self.assertEqual(other_type("tv"), "movie")

    def test_find_uses_external_id(self) -> None:
        self.assertIn("/find/tt123?", find_url("https://tmdb/3", "tt123"))


class FakeResponse:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        return {"results": [], "movie_results": [], "tv_results": []}


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        return FakeResponse()


class ClientUrlTests(unittest.IsolatedAsyncioTestCase):
    async def test_detail_requests_include_media_type_and_id(self) -> None:
        session = FakeSession()
        client = TmdbClient(session, "key", "https://tmdb/3", object())
        async def allowed(*args, **kwargs):
            return BudgetReservation(True, 999, 1, 1000, "update")

        with patch("tmdb_reconcile.reserve_budget", side_effect=allowed):
            await client.title("tv", 1399)
            await client.title("movie", 27205)
        self.assertEqual(session.calls, ["https://tmdb/3/tv/1399", "https://tmdb/3/movie/27205"])

    async def test_search_is_typed(self) -> None:
        session = FakeSession()
        client = TmdbClient(session, "key", "https://tmdb/3", object())
        async def allowed(*args, **kwargs):
            return BudgetReservation(True, 999, 1, 1000, "investigation")

        with patch("tmdb_reconcile.reserve_budget", side_effect=allowed):
            await client.search("movie", "Inception", 2010)
        self.assertEqual(session.calls, ["https://tmdb/3/search/movie?query=Inception"])


class DecisionTests(unittest.TestCase):
    def test_current_type_match_is_kept(self) -> None:
        decision = decide(_row(), _data(), None, [], [])
        self.assertEqual(decision.action, "keep")

    def test_matching_other_type_is_moved(self) -> None:
        decision = decide(_row(), None, _tv(), [], [])
        self.assertEqual(decision.action, "move_type")
        self.assertEqual(decision.target_media_type, "tv")

    def test_unrelated_other_type_is_not_moved(self) -> None:
        decision = decide(
            _row(), None, _tv(title="Unrelated", year=1933, imdb=None), [], [],
        )
        self.assertEqual(decision.action, "namespace_conflict")

    def test_unique_find_result_can_correct_id(self) -> None:
        found = Candidate("movie", 777, _data())
        decision = decide(_row(), None, None, [found], [])
        self.assertEqual(decision.action, "correct_id")
        self.assertEqual(decision.target_id, 777)

    def test_same_id_from_find_is_kept(self) -> None:
        found = Candidate("movie", 100, _data())
        decision = decide(_row(), None, None, [found], [])
        self.assertEqual(decision.action, "keep")

    def test_multiple_find_results_are_ambiguous(self) -> None:
        decision = decide(
            _row(), None, None,
            [Candidate("movie", 777, _data()), Candidate("movie", 778, _data())],
            [],
        )
        self.assertEqual(decision.action, "ambiguous")

    def test_record_matches_translated_titles(self) -> None:
        row = _row(title_ru="Начало", title_en="Inception", original_title="Inception",
                   imdb_id=None)
        data = _data(title="Inception", imdb=None)
        self.assertTrue(record_matches(row, data, "movie"))

    def test_record_rejects_wrong_year(self) -> None:
        row = _row(year=2020, imdb_id=None)
        data = _data(year=1980, imdb=None)
        self.assertFalse(record_matches(row, data, "movie"))


if __name__ == "__main__":
    unittest.main()
