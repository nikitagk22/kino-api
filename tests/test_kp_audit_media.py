"""Tests for KP audit media writes, distribution shortcuts and IMDb lookup.

No network/DB: aiohttp/asyncpg are stubbed and the HTTP calls are faked.
"""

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


audit = _load("kp_audit_media_test", "scripts/kp_audit_worker.py")


class FakeConn:
    def __init__(self):
        self.calls = []

    async def execute(self, sql, *args):
        self.calls.append((sql, args))
        return "UPDATE 1"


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
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected request")
        status, payload = self.responses.pop(0)
        return FakeResponse(status, payload)


def _row(**overrides):
    row = {
        "id": 603,
        "media_type": "movie",
        "title_ru": "",
        "original_title": "The Matrix",
        "year": 1999,
        "imdb_id": "tt0133093",
        "kp_id": 301,
        "kp_release_date": None,
        "popularity": 100,
    }
    row.update(overrides)
    return row


class MediaWriteTests(unittest.IsolatedAsyncioTestCase):
    async def test_writes_all_russian_text_fields_and_marks_description_checked(self):
        conn = FakeConn()
        await audit._apply_kp_media(conn, _row(), {
            "nameRu": "Матрица",
            "description": "Полное описание.",
            "shortDescription": "Короткое описание.",
            "slogan": "Добро пожаловать в реальный мир",
            "posterUrl": "https://example.test/poster.jpg",
        })
        sql, args = conn.calls[0]
        for field in ("title_ru", "overview_ru", "short_description_ru", "tagline_ru"):
            self.assertIn(field, sql)
        self.assertIn("kp_description_checked_at = NOW()", sql)
        self.assertIn("!~ '[А-Яа-яЁё]'", sql)
        self.assertEqual(args[:3], (603, "movie", '{"poster": "https://example.test/poster.jpg"}'))
        self.assertEqual(args[5:], (
            "Матрица", "Полное описание.", "Короткое описание.",
            "Добро пожаловать в реальный мир",
        ))

    async def test_cleans_markup_the_same_way_as_the_description_worker(self):
        conn = FakeConn()
        await audit._apply_kp_media(conn, _row(), {
            "nameRu": "Матрица &amp;quot;Перезагрузка&amp;quot;",
            "description": "<p>Первый&nbsp;абзац</p><p>Второй</p>",
            "shortDescription": "Коротко",
            "slogan": "Слоган",
        })
        _sql, args = conn.calls[0]
        self.assertEqual(args[5], 'Матрица "Перезагрузка"')
        self.assertEqual(args[6], "Первый абзац Второй")

    async def test_does_not_write_english_or_empty_text(self):
        conn = FakeConn()
        await audit._apply_kp_media(conn, _row(), {
            "nameRu": "The Matrix",
            "description": "",
            "shortDescription": "An English short description.",
            "slogan": None,
        })
        _sql, args = conn.calls[0]
        self.assertEqual(args[5:], (None, None, None, None))


class DistributionTests(unittest.TestCase):
    def test_remap_does_not_keep_the_old_cards_year_or_date(self):
        sql = " ".join(audit.APPLY_SQL.split())
        self.assertIn(
            "kp_year = CASE WHEN kp_id IS DISTINCT FROM $1 THEN $5::smallint ELSE COALESCE($5::smallint, kp_year) END",
            sql,
        )
        self.assertIn(
            "kp_release_date = CASE WHEN kp_id IS DISTINCT FROM $1 THEN $6::date ELSE COALESCE($6::date, kp_release_date) END",
            sql,
        )
        self.assertIn(
            "WHEN kp_id IS DISTINCT FROM $1 AND $9::real IS NOT NULL THEN $9::real",
            sql,
        )
        self.assertIn(
            "WHEN kp_id IS DISTINCT FROM $1 AND $10::int IS NOT NULL THEN $10::int",
            sql,
        )

    def test_skips_distributions_when_release_date_is_already_known(self):
        row = _row(kp_release_date="1999-03-31")
        self.assertFalse(audit._needs_distribution_date(
            row, {"type": "FILM", "year": 1999}, 301,
        ))

    def test_refetches_distributions_for_a_new_mapping(self):
        row = _row(kp_release_date="1999-03-31")
        self.assertTrue(audit._needs_distribution_date(
            row, {"type": "FILM", "year": 1999}, 302,
        ))

    def test_prefers_the_card_premiere_over_distributions(self):
        row = _row(kp_release_date=None)
        self.assertFalse(audit._needs_distribution_date(
            row, {"type": "FILM", "year": 1999, "premiereRu": "1999-03-31"}, 301,
        ))


class ImdbLookupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._rps = audit.KP_RPS
        audit.KP_RPS = 100000

    def tearDown(self):
        audit.KP_RPS = self._rps

    async def test_lookup_uses_the_films_endpoint_with_imdb_id(self):
        session = FakeSession([(200, {"items": [{
            "kinopoiskId": 301,
            "imdbId": "tt0133093",
            "nameRu": "Матрица",
            "nameOriginal": "The Matrix",
            "year": 1999,
            "type": "FILM",
        }]})])
        items = await audit.fetch_kp_by_imdb(session, "tt0133093")
        self.assertEqual([item["kinopoiskId"] for item in items], [301])
        url, kwargs = session.calls[0]
        self.assertTrue(url.endswith("/api/v2.2/films"))
        self.assertEqual(kwargs["params"], {"imdbId": "tt0133093", "page": 1})

    async def test_lookup_rejects_invalid_imdb_before_a_request(self):
        session = FakeSession([])
        self.assertEqual(await audit.fetch_kp_by_imdb(session, "not-an-id"), [])
        self.assertEqual(session.calls, [])

    def test_listing_filter_checks_type_title_and_year(self):
        row = _row()
        good = {
            "kinopoiskId": 301, "imdbId": "tt0133093", "nameRu": "Матрица",
            "nameOriginal": "The Matrix", "year": 1999, "type": "FILM",
        }
        self.assertTrue(audit._listing_matches(row, good))
        self.assertFalse(audit._listing_matches(row, {**good, "type": "TV_SERIES"}))
        self.assertFalse(audit._listing_matches(row, {**good, "year": 2010}))
        self.assertFalse(audit._listing_matches(row, {
            **good, "nameRu": "Другой фильм", "nameOriginal": "Another Film",
        }))

    async def test_resolve_uses_imdb_first_and_skips_keyword_search(self):
        row = _row()
        details = {
            "kinopoiskId": 301, "imdbId": "tt0133093", "type": "FILM",
            "nameRu": "Матрица", "nameOriginal": "The Matrix", "year": 1999,
            "ratingKinopoisk": 8.5, "ratingKinopoiskVoteCount": 500000,
        }

        async def fake_lookup(_session, _imdb_id, _pool=None):
            return [{
                "kinopoiskId": 301, "imdbId": "tt0133093", "nameRu": "Матрица",
                "nameOriginal": "The Matrix", "year": 1999, "type": "FILM",
            }]

        async def fake_fetch(_session, _kp_id, _pool=None):
            return details, 200

        async def forbidden_search(*_args, **_kwargs):
            raise AssertionError("keyword search must not run after a valid IMDb hit")

        original_lookup, original_fetch, original_search = (
            audit.fetch_kp_by_imdb, audit.fetch_kp, audit.search_kp,
        )
        audit.fetch_kp_by_imdb, audit.fetch_kp, audit.search_kp = (
            fake_lookup, fake_fetch, forbidden_search,
        )
        try:
            result = await audit.resolve_candidate(FakeSession([]), row, details)
        finally:
            audit.fetch_kp_by_imdb, audit.fetch_kp, audit.search_kp = (
                original_lookup, original_fetch, original_search,
            )
        self.assertIsNotNone(result)
        self.assertEqual(result[0], 301)

    async def test_resolve_does_not_fetch_the_same_bad_candidate_twice(self):
        row = _row(title_ru="Нужный фильм", original_title="The Right Film")
        details = {
            "kinopoiskId": 5, "imdbId": "tt0133093", "type": "FILM",
            "nameRu": "Другой фильм", "nameOriginal": "Another Film", "year": 1999,
        }
        fetch_calls = []

        async def fake_lookup(_session, _imdb_id, _pool=None):
            return [{
                "kinopoiskId": 5, "imdbId": "tt0133093", "nameRu": "Нужный фильм",
                "nameOriginal": "The Right Film", "year": 1999, "type": "FILM",
            }]

        async def fake_search(_session, _query, _pool=None):
            return [5]

        async def fake_fetch(_session, kp_id, _pool=None):
            fetch_calls.append(kp_id)
            return details, 200

        original_lookup, original_search, original_fetch = (
            audit.fetch_kp_by_imdb, audit.search_kp, audit.fetch_kp,
        )
        audit.fetch_kp_by_imdb, audit.search_kp, audit.fetch_kp = (
            fake_lookup, fake_search, fake_fetch,
        )
        try:
            result = await audit.resolve_candidate(FakeSession([]), row, details)
        finally:
            audit.fetch_kp_by_imdb, audit.search_kp, audit.fetch_kp = (
                original_lookup, original_search, original_fetch,
            )
        self.assertIsNone(result)
        self.assertEqual(fetch_calls, [5])

    async def test_resolve_falls_back_to_keyword_when_imdb_has_no_card(self):
        row = _row()
        details = {
            "kinopoiskId": 301, "imdbId": "tt0133093", "type": "FILM",
            "nameRu": "Матрица", "nameOriginal": "The Matrix", "year": 1999,
        }
        calls = []

        async def empty_lookup(_session, _imdb_id, _pool=None):
            return []

        async def fake_search(_session, query, _pool=None):
            calls.append(query)
            return [301]

        async def fake_fetch(_session, _kp_id, _pool=None):
            return details, 200

        original_lookup, original_search, original_fetch = (
            audit.fetch_kp_by_imdb, audit.search_kp, audit.fetch_kp,
        )
        audit.fetch_kp_by_imdb, audit.search_kp, audit.fetch_kp = (
            empty_lookup, fake_search, fake_fetch,
        )
        try:
            result = await audit.resolve_candidate(FakeSession([]), row, details)
        finally:
            audit.fetch_kp_by_imdb, audit.search_kp, audit.fetch_kp = (
                original_lookup, original_search, original_fetch,
            )
        self.assertEqual(result[0], 301)
        self.assertTrue(calls)


if __name__ == "__main__":
    unittest.main()
