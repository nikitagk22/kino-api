"""TMDB movie/TV id namespaces are separate; never merge unrelated collisions."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_aiohttp = sys.modules.get("aiohttp")
if _aiohttp is None:
    _aiohttp = types.ModuleType("aiohttp")
    sys.modules["aiohttp"] = _aiohttp
if not hasattr(_aiohttp, "ClientSession"):
    _aiohttp.ClientSession = type("ClientSession", (), {})
if not hasattr(_aiohttp, "ClientTimeout"):
    _aiohttp.ClientTimeout = lambda **kwargs: None
if not hasattr(_aiohttp, "ClientError"):
    _aiohttp.ClientError = type("ClientError", (Exception,), {})
_asyncpg = sys.modules.get("asyncpg")
if _asyncpg is None:
    _asyncpg = types.ModuleType("asyncpg")
    sys.modules["asyncpg"] = _asyncpg
if not hasattr(_asyncpg, "Pool"):
    _asyncpg.Pool = type("Pool", (), {})


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


daily = _load("daily_updater_namespace_test", "scripts/daily_updater.py")


class TmdbNamespaceTests(unittest.TestCase):
    def test_english_payload_comes_from_translations_on_the_ru_request(self) -> None:
        data = {
            "name": "Игра в кальмара",
            "videos": {"results": [{"iso_639_1": "en", "key": "abc"}]},
            "translations": {"translations": [
                {"iso_639_1": "en", "iso_3166_1": "US", "data": {
                    "name": "Squid Game", "overview": "English overview", "tagline": "The game begins",
                }},
            ]},
        }
        english = daily._english_payload(data, "tv")
        self.assertEqual(english["name"], "Squid Game")
        self.assertEqual(english["overview"], "English overview")
        self.assertEqual(english["tagline"], "The game begins")
        self.assertEqual(english["videos"], data["videos"])

    def test_shared_imdb_is_a_match(self) -> None:
        row = {"title_ru": "Другое название", "year": 2020, "imdb_id": "tt1234567"}
        data = {"title": "A Different Title", "release_date": "1990-01-01",
                "external_ids": {"imdb_id": "tt1234567"}}
        self.assertTrue(daily._tmdb_other_type_matches(row, data, "movie"))

    def test_unrelated_id_collision_is_rejected(self) -> None:
        row = {
            "title_ru": "Ликорис Рикоил: Друзья — похитители времени",
            "year": 2025, "imdb_id": "tt36590617",
        }
        data = {
            "title": "The Last Day of Hsianyang", "release_date": "1933-01-01",
            "external_ids": {"imdb_id": "tt0025243"},
        }
        self.assertFalse(daily._tmdb_other_type_matches(row, data, "movie"))

    def test_same_title_and_close_year_is_a_match(self) -> None:
        row = {"title_ru": "Тестовый фильм", "year": 2024, "imdb_id": None}
        data = {"title": "Тестовый фильм", "release_date": "2025-01-01"}
        self.assertTrue(daily._tmdb_other_type_matches(row, data, "movie"))

    def test_same_title_but_far_year_is_rejected(self) -> None:
        row = {"title_ru": "Тестовый фильм", "year": 2024, "imdb_id": None}
        data = {"title": "Тестовый фильм", "release_date": "1980-01-01"}
        self.assertFalse(daily._tmdb_other_type_matches(row, data, "movie"))

    def test_missing_titles_are_rejected(self) -> None:
        row = {"title_ru": None, "year": None, "imdb_id": None}
        data = {"title": "Something", "release_date": "2020-01-01"}
        self.assertFalse(daily._tmdb_other_type_matches(row, data, "movie"))

    def test_collects_tmdb_alternative_titles(self) -> None:
        data = {"alternative_titles": {"results": [
            {"iso_3166_1": "RU", "title": "Записки аптекаря"},
            {"iso_3166_1": "RU", "title": "Монолог фармацевта"},
            {"iso_3166_1": "US", "title": "The Apothecary Diaries"},
            {"iso_3166_1": "RU", "title": "  "},
        ]}}
        self.assertEqual(
            daily.collect_tmdb_aliases(data, "tv", ("Монолог фармацевта",)),
            ["Записки аптекаря", "The Apothecary Diaries"],
        )

    def test_movie_and_missing_alternative_titles(self) -> None:
        self.assertEqual(daily.collect_tmdb_aliases({
            "alternative_titles": {"titles": [{"title": "Другое имя"}]},
        }, "movie", ("Основное",)), ["Другое имя"])
        self.assertEqual(daily.collect_tmdb_aliases({}, "tv"), [])

    def test_validation_matrix_matches_worker_gate(self) -> None:
        base = {
            "DB_PASSWORD": "db-secret",
            "TMDB_API_KEY": "tmdb-key",
        }
        self.assertEqual(daily.missing_configuration(base), [])
        optional_only = {
            "DB_PASSWORD": "db-secret",
            "TMDB_API_KEY": "tmdb-key",
            "KP_API_KEY": "",
            "KP_API_KEYS": "",
            "OMDB_API_KEY": "",
            "APBUGALL_TOKEN": "",
            "INTRODB_API_KEYS": "",
            "MAL_CLIENT_ID": "",
        }
        self.assertEqual(daily.missing_configuration(optional_only), [])
        missing_db = dict(base, DB_PASSWORD="")
        self.assertTrue(any("DB_PASSWORD" in item for item in daily.missing_configuration(missing_db)))
        missing_tmdb = dict(base, TMDB_API_KEY="")
        self.assertTrue(any("tmdb key" in item for item in daily.missing_configuration(missing_tmdb)))
        list_key = dict(base, TMDB_API_KEY="", KP_API_KEYS="")
        self.assertTrue(any("tmdb key" in item for item in daily.missing_configuration(list_key)))

    def test_namespace_conflicts_are_hidden_not_deleted(self) -> None:
        text = (ROOT / "scripts" / "daily_updater.py").read_text(encoding="utf-8")
        self.assertNotIn("DELETE FROM titles", text)

    def test_only_explicit_404_marks_a_title_missing(self) -> None:
        self.assertTrue(daily.tmdb_lookup_is_missing({404}))
        self.assertFalse(daily.tmdb_lookup_is_missing({404, None}))
        self.assertFalse(daily.tmdb_lookup_is_missing({404, 429}))
        self.assertFalse(daily.tmdb_lookup_is_missing({404, 500}))
        self.assertFalse(daily.tmdb_lookup_is_missing({None}))

    def test_move_guard_covers_all_child_tables(self) -> None:
        text = (ROOT / "scripts" / "daily_updater.py").read_text(encoding="utf-8")
        for table in (
            "movie_cast",
            "seasons",
            "skip_timestamps",
            "skip_timestamp_providers",
            "skip_timestamp_cuts",
            "item_title_aliases",
            "anime_mappings",
        ):
            self.assertIn(f"FROM {table} WHERE", text)

    def test_tmdb_imdb_id_is_normalized(self) -> None:
        self.assertEqual(daily.normalize_tmdb_imdb_id("tt1234567"), "tt1234567")
        self.assertEqual(daily.normalize_tmdb_imdb_id(" tt1234567 "), "tt1234567")
        self.assertIsNone(daily.normalize_tmdb_imdb_id(""))
        self.assertIsNone(daily.normalize_tmdb_imdb_id(None))
        self.assertIsNone(daily.normalize_tmdb_imdb_id("nm1234567"))
        self.assertIsNone(daily.normalize_tmdb_imdb_id("tt12"))


if __name__ == "__main__":
    unittest.main()
