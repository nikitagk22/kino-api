from __future__ import annotations

import base64
import asyncio
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Workers import asyncpg/aiohttp at module import time; pure helpers do not.
try:
    import asyncpg as _asyncpg_module  # noqa: F401
except ImportError:
    sys.modules.setdefault("asyncpg", types.ModuleType("asyncpg"))
try:
    import aiohttp as _aiohttp_stub  # type: ignore
except ImportError:
    _aiohttp_stub = sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
    _aiohttp_stub.ClientTimeout = lambda **kwargs: None
    _aiohttp_stub.ClientError = Exception
    _aiohttp_stub.ClientSession = object
    _aiohttp_stub.ClientResponse = object
    _aiohttp_stub.TCPConnector = lambda **kwargs: None

from anime_mapping_overlays import (  # noqa: E402
    AnimeApiEntry,
    KitsuImdbEntry,
    TraktAnimeMovie,
    apply_anime_overlays,
    parse_animeapi_tsv,
    parse_kitsu_imdb_json,
    parse_trakt_anime_movies,
)
from id_mapping_data import MappingRecord, merge_mappings, parse_mapping_csv  # noqa: E402
from metadata_enrichment import (  # noqa: E402
    build_metadata_changes,
    tmdb_external_tvdb_id,
    tmdb_extras_from_payload,
)


class IdMappingDataTests(unittest.TestCase):
    def test_parses_dins_and_wikidata_headers_and_validates_rows(self):
        csv_text = "imdb_id,tmdb_id,tvdb_id,tvmaze_id\n" \
                   "tt0133093,603,2344,123\n" \
                   "bad,604,1,2\n" \
                   "tt0000001,0,5,6\n" \
                   "tt0000002,,,\n" \
                   "tt0000003,605,0,\n" \
                   "tt0000004,606,777,\n"
        parsed = parse_mapping_csv(csv_text, "tv")
        self.assertEqual(len(parsed.rows), 3)
        self.assertEqual(parsed.rows[0], MappingRecord("tt0133093", 603, 2344, 123))
        self.assertEqual(parsed.rows[1], MappingRecord("tt0000002", None, None, None))
        self.assertEqual(parsed.rows[2], MappingRecord("tt0000004", 606, 777, None))
        self.assertEqual(parsed.invalid, 3)
        wiki = parse_mapping_csv("imdbId,tvdbId,tmdbId,tvmazeId\nTT0133093,2344,603,123\n", "tv")
        self.assertEqual(wiki.rows[0], MappingRecord("tt0133093", 603, 2344, 123))
        movie = parse_mapping_csv("imdb_id,tmdb_id,tvdb_id\n tt0133093 ,603,2344\n", "movie")
        self.assertEqual(movie.rows[0], MappingRecord("tt0133093", 603, 2344, None))

    def test_rejects_csv_without_known_columns(self):
        with self.assertRaises(ValueError):
            parse_mapping_csv("title,year\nFoo,2020\n", "tv")

    def test_merge_primary_and_backfill_only_fills_safe_series_fields(self):
        primary = [
            MappingRecord("tt0000001", 10, 100, None),
            MappingRecord("tt0000002", 20, 200, 222),
            MappingRecord("tt0000003", 30, 300, 333),
        ]
        backfill = [
            # Fills empty tvmaze on the matching primary row; existing tvdb agrees.
            MappingRecord("tt0000001", 10, 100, 111),
            # Disagrees on tvdb: rejected entirely.
            MappingRecord("tt0000002", 20, 201, 999),
            # Matches two different primary rows: ambiguous, rejected.
            MappingRecord("tt0000003", 10, 300, 333),
            # No primary match: may become a new row.
            MappingRecord("tt0000004", 40, 400, 444),
        ]
        rows, stats = merge_mappings("tv", primary, backfill)
        by_tmdb = {row.get("tmdb_id"): row for row in rows}
        self.assertEqual(by_tmdb[10]["tvdb_id"], 100)  # existing value never overwritten
        self.assertEqual(by_tmdb[10]["tvmaze_id"], 111)
        # Disputed primary fields are quarantined too: neither source is
        # trusted, so the row keeps only uncontested identifiers.
        self.assertNotIn("tvdb_id", by_tmdb[20])
        self.assertNotIn("tvmaze_id", by_tmdb[20])
        self.assertEqual(by_tmdb[30]["tvdb_id"], 300)
        self.assertEqual(by_tmdb[40]["tvdb_id"], 400)
        self.assertEqual(stats.conflicts, 2)
        self.assertEqual(stats.quarantined_tvdb, 1)
        self.assertEqual(stats.quarantined_tvmaze, 1)
        self.assertEqual(stats.filled_tvmaze, 1)
        self.assertEqual(stats.filled_tvdb, 0)

    def test_movie_never_imports_or_overwrites_from_backfill(self):
        primary = [MappingRecord("tt0000001", 10, 100)]
        backfill = [
            MappingRecord("tt0000001", 10, 999),
            MappingRecord("tt0000002", 20, 200),
        ]
        rows, stats = merge_mappings("movie", primary, backfill)
        self.assertEqual(rows, [{"imdb_id": "tt0000001", "tmdb_id": 10, "tvdb_id": 100}])
        self.assertEqual(stats.primary_rows, 1)
        self.assertEqual(stats.total_rows, 1)
        self.assertEqual(stats.backfilled_rows, 0)
        self.assertEqual(stats.conflicts, 0)
        self.assertEqual(stats.filled_tvdb, 0)
        self.assertEqual(stats.filled_tvmaze, 0)


class AnimeOverlayTests(unittest.TestCase):
    def test_parses_animeapi_tsv_with_quotes_and_types(self):
        text = (
            'title\tanidb\tanilist\tkitsu\tmyanimelist\tthemoviedb\tthemoviedb_type\tthetvdb\tsimkl\ttrakt_type\timdb\n'
            '"Quoted ""Title"""\t101\t202\t303\t404\t603\ttv\t505\t606\t\ttt0133093\n'
            'plain\t\t\t\t\t\t\t\t\t\t\n'
            'bad\tx\t\t\t5\t\t\t\t\t\tfoo\n'
        )
        rows, invalid = parse_animeapi_tsv(text)
        self.assertEqual(invalid, 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], AnimeApiEntry(404, 101, 202, 303, 505, 603, "tv", "tt0133093", 606))
        self.assertEqual(rows[1], AnimeApiEntry(mal_id=5))

    def test_parses_kitsu_and_trakt_overlays(self):
        kitsu, invalid = parse_kitsu_imdb_json(json.dumps([
            {"kitsu_id": 1, "imdb_id": "tt0213338"},
            {"kitsu_id": 2, "imdb_id": "bad"},
            "oops",
        ]))
        self.assertEqual(kitsu, [KitsuImdbEntry(1, "tt0213338")])
        self.assertEqual(invalid, 2)
        trakt, invalid = parse_trakt_anime_movies(json.dumps([
            {"myanimelist": {"id": 5, "title": "X"}, "externals": {"tmdb": 11299, "imdb": "tt0275277"}},
            {"myanimelist": {"id": 0}, "externals": {"tmdb": 0}},
            "bad",
        ]))
        self.assertEqual(trakt, [TraktAnimeMovie(5, 11299, "tt0275277", "X")])
        self.assertEqual(invalid, 2)

    def test_applies_only_safe_empty_fields_and_quarantines_conflicts(self):
        api = [
            AnimeApiEntry(mal_id=10, anidb_id=100, anilist_id=200, kitsu_id=300, tvdb_id=400, tmdb_id=50, tmdb_type="tv"),
            AnimeApiEntry(mal_id=11, anidb_id=101, tvdb_id=401, tmdb_id=51, tmdb_type="tv"),
            AnimeApiEntry(mal_id=12, anidb_id=102, tvdb_id=402, tmdb_id=52, tmdb_type="tv"),
        ]
        db_rows = [
            {"id": 1, "tmdb_id": 50, "media_type": "tv", "mal_id": 10, "anidb_id": 100,
             "anilist_id": None, "kitsu_id": None, "tvdb_id": None, "title_imdb_id": None},
            # Same mal_id but conflicting existing anidb_id -> skipped.
            {"id": 2, "tmdb_id": 51, "media_type": "tv", "mal_id": 11, "anidb_id": 999,
             "anilist_id": None, "kitsu_id": None, "tvdb_id": None, "title_imdb_id": None},
            # No API match; fills kitsu from unique Kitsu->IMDb mapping.
            {"id": 3, "tmdb_id": 52, "media_type": "tv", "mal_id": 12, "anidb_id": None,
             "anilist_id": None, "kitsu_id": None, "tvdb_id": None, "title_imdb_id": "tt0213338"},
        ]
        updates, stats = apply_anime_overlays(
            db_rows,
            api,
            [KitsuImdbEntry(1, "tt0213338")],
            [],
        )
        by_id = {item["id"]: item for item in updates}
        self.assertEqual(by_id[1], {"id": 1, "anilist_id": 200, "kitsu_id": 300, "tvdb_id": 400})
        self.assertNotIn(2, by_id)
        self.assertEqual(by_id[3], {"id": 3, "anidb_id": 102, "tvdb_id": 402, "kitsu_id": 1})
        self.assertEqual(stats.conflicts, 1)
        self.assertEqual(stats.updated_rows, 2)

    def test_tmdb_type_and_trakt_conflict_are_rejected(self):
        api = [AnimeApiEntry(mal_id=20, tmdb_id=99, tmdb_type="tv", tvdb_id=500)]
        db_rows = [
            # DB row is a movie while animeApi says tv -> conflict.
            {"id": 1, "tmdb_id": 99, "media_type": "movie", "mal_id": 20, "anidb_id": None,
             "anilist_id": None, "kitsu_id": None, "tvdb_id": None, "title_imdb_id": None},
            # Trakt says the same MAL movie is TMDB 123, DB says 98 -> conflict.
            {"id": 2, "tmdb_id": 98, "media_type": "movie", "mal_id": 21, "anidb_id": None,
             "anilist_id": None, "kitsu_id": None, "tvdb_id": None, "title_imdb_id": None},
        ]
        api.append(AnimeApiEntry(mal_id=21, tmdb_id=98, tmdb_type="movie", tvdb_id=501))
        trakt = [TraktAnimeMovie(mal_id=21, tmdb_id=123, imdb_id="tt0000021")]
        updates, stats = apply_anime_overlays(db_rows, api, [], trakt)
        self.assertEqual(updates, [])
        self.assertGreaterEqual(stats.conflicts, 1)
        self.assertGreaterEqual(stats.trakt_conflicts, 1)


    def test_tmdb_conflict_is_rejected_even_without_tmdb_type(self):
        api = [AnimeApiEntry(mal_id=30, tmdb_id=77, tvdb_id=700)]
        db_rows = [
            {"id": 1, "tmdb_id": 88, "media_type": "tv", "mal_id": 30, "anidb_id": None,
             "anilist_id": None, "kitsu_id": None, "tvdb_id": None, "title_imdb_id": None},
        ]
        updates, stats = apply_anime_overlays(db_rows, api, [], [])
        self.assertEqual(updates, [])
        self.assertEqual(stats.conflicts, 1)

    def test_overlay_parse_failure_uses_cache_and_never_poisons_it(self):
        env = {
            "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
            "DB_PASSWORD": "test", "DB_NAME": "test",
            "ANIME_OVERLAY_API_URL": "https://example.test/anime.tsv",
            "ANIME_OVERLAY_KITSU_URL": "https://example.test/kitsu.json",
            "ANIME_OVERLAY_TRAKT_URL": "https://example.test/trakt.json",
            "ANIME_OVERLAY_TIMEOUT_SECONDS": "20", "ANIME_OVERLAY_MAX_BYTES": "1000000",
            "ANIME_OVERLAY_RETRIES": "2", "ANIME_OVERLAY_SYNC_RUN_AT": "03:00",
            "ANIME_OVERLAY_SYNC_TIMEZONE": "Europe/Minsk", "ANIME_OVERLAY_CACHE_TTL_DAYS": "30",
        }
        saved = {key: os.environ.get(key) for key in env}
        try:
            os.environ.update(env)
            sys.modules.pop("anime_mappings_overlay", None)
            import anime_mappings_overlay as worker
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        good = (
            "title\tmyanimelist\tanidb\tanilist\tkitsu\tthemoviedb\tthetvdb\tthemoviedb_type\timdb\n"
            "X\t1\t2\t3\t4\t\t5\ttv\ttt0000001\n"
        )
        payload = {"body_b64": base64.b64encode(good.encode("utf-8")).decode("ascii")}

        class FakePool:
            def __init__(self, cached):
                self.cached = cached
            async def fetchval(self, *args):
                return self.cached

        results = {"animeapi": worker.SourceText(key="animeapi", url="", text="<html>bad</html>")}
        stats = {"sources": {"animeapi": {"state": "fetched", "error": None, "bytes": 16}}}
        rows, invalid, error = asyncio.run(worker.parse_with_cache(
            FakePool(payload), results, stats, "animeapi", "animeApi", parse_animeapi_tsv,
        ))
        self.assertIsNone(error)
        self.assertEqual((len(rows), invalid), (1, 0))
        self.assertEqual(results["animeapi"].state, "cached")
        self.assertTrue(results["animeapi"].error)
        self.assertEqual(stats["sources"]["animeapi"]["state"], "cached")

        failed = {"animeapi": worker.SourceText(key="animeapi", url="", text="<html>bad</html>")}
        failed_stats = {"sources": {"animeapi": {"state": "fetched", "error": None, "bytes": 16}}}
        rows, invalid, error = asyncio.run(worker.parse_with_cache(
            FakePool(None), failed, failed_stats, "animeapi", "animeApi", parse_animeapi_tsv,
        ))
        self.assertEqual(rows, [])
        self.assertTrue(error)
        self.assertEqual(failed["animeapi"].state, "error")
        self.assertEqual(failed_stats["sources"]["animeapi"]["state"], "error")


class ArtworkAndExternalIdExtractionTests(unittest.TestCase):
    def payload(self):
        return {
            "id": 603,
            "title": "Матрица",
            "original_title": "The Matrix",
            "original_language": "en",
            "external_ids": {"imdb_id": "tt0133093", "tvdb_id": "2344"},
            "images": {
                "posters": [
                    {"file_path": "/ru-low.jpg", "iso_639_1": "ru", "vote_average": 5.0},
                    {"file_path": "/ru-high.jpg", "iso_639_1": "ru", "vote_average": 9.2},
                    {"file_path": "/en.jpg", "iso_639_1": "en", "vote_average": 7.0},
                    {"file_path": "/neutral.jpg", "iso_639_1": None, "vote_average": 8.0},
                    {"file_path": "/bad-placeholder.jpg", "iso_639_1": "ru", "vote_average": 10.0},
                    {"file_path": "/dup.jpg", "iso_639_1": "en", "vote_average": 1.0},
                    {"file_path": "/dup.jpg", "iso_639_1": "en", "vote_average": 9.0},
                ],
                "backdrops": [{"file_path": "/backdrop.jpg", "iso_639_1": "xx", "vote_average": 8.0}],
                "logos": [{"file_path": "/logo.png", "iso_639_1": "en", "vote_average": 4.5}],
            },
        }

    def test_extracts_language_ranked_artwork_and_tvdb_id(self):
        payload = self.payload()
        self.assertEqual(tmdb_external_tvdb_id(payload), 2344)
        self.assertIsNone(tmdb_external_tvdb_id({"external_ids": {"tvdb_id": "bad"}}))
        self.assertIsNone(tmdb_external_tvdb_id({"external_ids": {"tvdb_id": str(2 ** 63)}}))
        extras = tmdb_extras_from_payload(payload, "movie")
        artwork = extras["tmdb_artwork"]
        self.assertEqual(
            [item["url"] for item in artwork["posters"]][:4],
            [
                "https://image.tmdb.org/t/p/original/ru-high.jpg",
                "https://image.tmdb.org/t/p/original/dup.jpg",
                "https://image.tmdb.org/t/p/original/neutral.jpg",
                "https://image.tmdb.org/t/p/original/en.jpg",
            ],
        )
        self.assertEqual(
            sum(1 for item in artwork["posters"] if item["url"].endswith("/dup.jpg")), 1
        )
        self.assertEqual(artwork["posters"][0]["language"], "ru")
        self.assertEqual(artwork["posters"][0]["votes"], 9.2)
        self.assertEqual(artwork["backdrops"][0]["language"], None)
        self.assertEqual(artwork["logos"][0]["url"], "https://image.tmdb.org/t/p/original/logo.png")

    def test_build_changes_fills_tvdb_and_notes_mismatch(self):
        payload = self.payload()
        first = build_metadata_changes({}, payload, "movie")
        self.assertEqual(first.changes["tvdb_id"], 2344)
        self.assertIn("tmdb_artwork", first.changes)
        current = {"tvdb_id": 999, "tmdb_artwork": first.changes["tmdb_artwork"]}
        second = build_metadata_changes(current, payload, "movie")
        self.assertNotIn("tvdb_id", second.changes)
        self.assertIn("tvdb_mismatch:999!=2344", second.notes)


class OptionalSync129Tests(unittest.TestCase):
    def test_migration_129_columns_are_optional_and_manifest_compatible(self):
        import catalog_sync_worker as sync

        self.assertIn("129", sync.OPTIONAL_MIGRATIONS)
        self.assertIn("130", sync.OPTIONAL_MIGRATIONS)
        self.assertIn("131", sync.OPTIONAL_MIGRATIONS)
        for column in ("tvdb_id", "tvmaze_id", "tmdb_artwork"):
            self.assertIn(column, sync.OPTIONAL_SYNC_COLUMNS["titles"])
        old_cols = [
            {"name": "id", "data_type": "integer", "identity": False, "generated": False},
            {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
        ]
        new_cols = old_cols + [
            {"name": "tvdb_id", "data_type": "bigint", "identity": False, "generated": False},
            {"name": "tvmaze_id", "data_type": "bigint", "identity": False, "generated": False},
            {"name": "tmdb_artwork", "data_type": "jsonb", "identity": False, "generated": False},
        ]
        old_meta = {"titles": {"columns": old_cols, "primary_key": ["id", "media_type"], "dependencies": set()}}
        new_meta = {"titles": {"columns": new_cols, "primary_key": ["id", "media_type"], "dependencies": set()}}
        migrations = [
            "127_drop_users_is_admin.sql",
            "128_tmdb_collections_metadata.sql",
            "129_external_ids_and_artwork.sql",
            "130_cache_namespace_primary_key.sql",
        ]
        old_snapshot = sync.schema_snapshot(old_meta, ["127_drop_users_is_admin.sql"])
        new_snapshot = sync.schema_snapshot(new_meta, migrations)
        self.assertEqual(new_snapshot, old_snapshot)
        # New manifest/schema must be accepted by an old target (129 columns hidden).
        sync.validate_manifest_schema({"schema": new_snapshot}, old_meta, ["127_drop_users_is_admin.sql", "128_tmdb_collections_metadata.sql"], ["titles"])
        sync.validate_manifest_schema({"schema": new_snapshot}, new_meta, ["127_drop_users_is_admin.sql", "128_tmdb_collections_metadata.sql"], ["titles"])
        # Old manifest/schema must be accepted by a new target.
        sync.validate_manifest_schema({"schema": old_snapshot}, new_meta, ["127_drop_users_is_admin.sql", "128_tmdb_collections_metadata.sql", "129_external_ids_and_artwork.sql"], ["titles"])
        old_row = {"id": 603, "media_type": "movie"}
        new_row = {"id": 603, "media_type": "movie", "tvdb_id": 2344, "tvmaze_id": 123, "tmdb_artwork": {"posters": []}}
        sync.validate_payload({"version": 1, "tables": {"titles": {"upserts": [old_row], "deletes": []}}}, new_meta, ["titles"])
        sync.validate_payload({"version": 1, "tables": {"titles": {"upserts": [new_row], "deletes": []}}}, old_meta, ["titles"])
        sql_new, _ = sync.build_upsert(new_meta["titles"], "titles", [new_row], frozenset(), "source_wins")
        sql_old, _ = sync.build_upsert(new_meta["titles"], "titles", [old_row], frozenset(), "source_wins")
        self.assertIn('"tvdb_id"', sql_new)
        self.assertNotIn('"tvdb_id"', sql_old)
        mixed_sql, mixed_payload = sync.build_upsert(
            new_meta["titles"],
            "titles",
            [
                {"id": 603, "media_type": "movie"},
                new_row,
            ],
            frozenset(),
            "source_wins",
        )
        for column in ("tvdb_id", "tvmaze_id", "tmdb_artwork"):
            self.assertIn(f'"{column}"', mixed_sql)
            self.assertIn(
                f"CASE WHEN j.data ? '{column}' THEN r.\"{column}\" ELSE existing.\"{column}\" END",
                mixed_sql,
            )
            self.assertIn(f'"{column}" = EXCLUDED."{column}"', mixed_sql)
        self.assertNotIn("COALESCE(EXCLUDED", mixed_sql)
        payload_rows = json.loads(mixed_payload)
        self.assertEqual(payload_rows[0], {"id": 603, "media_type": "movie"})
        self.assertEqual(payload_rows[1]["tvdb_id"], 2344)


def _load_real_aiohttp():
    """Import the real aiohttp even if an earlier test installed a stub.

    Several older test modules put a bare ``types.ModuleType("aiohttp")`` in
    ``sys.modules``. Under full discovery that stub shadows the installed
    package, so temporarily hide it while loading the real module and restore
    the shared stub afterwards for the other tests.
    """
    saved = sys.modules.pop("aiohttp", None)
    try:
        import aiohttp as candidate  # type: ignore
        if getattr(candidate, "__version__", None) and getattr(candidate, "__file__", None):
            return candidate
        return None
    except ImportError:
        return None
    finally:
        sys.modules.pop("aiohttp", None)
        if saved is not None:
            sys.modules["aiohttp"] = saved


_real_aiohttp = _load_real_aiohttp()
AIOHTTP_AVAILABLE = _real_aiohttp is not None


@unittest.skipUnless(AIOHTTP_AVAILABLE, "aiohttp is required for HTTP client tests")
class HttpProviderClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Re-import http_client against the real aiohttp module, then put the
        # shared stub (if any) back so unrelated tests keep their environment.
        saved = sys.modules.get("aiohttp")
        sys.modules["aiohttp"] = _real_aiohttp
        sys.modules.pop("http_client", None)
        try:
            import http_client as http_client
        finally:
            if saved is None:
                sys.modules.pop("aiohttp", None)
            else:
                sys.modules["aiohttp"] = saved
        cls.http = http_client

    def test_parse_retry_after_seconds_and_http_date(self):
        now = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(self.http.parse_retry_after("15", now=now), 15.0)
        self.assertEqual(self.http.parse_retry_after("Wed, 19 Dec 2026 12:00:30 GMT", now=now), 30.0)
        self.assertEqual(self.http.parse_retry_after("Wed, 19 Dec 2026 11:00:00 GMT", now=now), 0.0)
        self.assertIsNone(self.http.parse_retry_after("nonsense", now=now))
        self.assertIsNone(self.http.parse_retry_after("-1", now=now))
        self.assertIsNone(self.http.parse_retry_after(None, now=now))

    def test_retries_429_then_succeeds_and_does_not_retry_404(self):
        http = self.http
        state = {"retry": 0, "notfound": 0, "big": 0, "retry503": 0}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                route = self.path.split("?", 1)[0]
                if route == "/retry":
                    state["retry"] += 1
                    if state["retry"] == 1:
                        self.send_response(429)
                        self.send_header("Retry-After", "0")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif route == "/retry503":
                    state["retry503"] = state.get("retry503", 0) + 1
                    if state["retry503"] == 1:
                        self.send_response(503)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif route == "/notfound":
                    state["notfound"] += 1
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif route == "/big":
                    state["big"] += 1
                    body = b"x" * 1024
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif route == "/headers":
                    body = b"ok"
                    self.send_response(200)
                    self.send_header("ETag", '"v1"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            async def run():
                async with http.ProviderHttpClient("test", timeout=2, max_attempts=3, backoff_base=0.01) as client:
                    ok = await client.get_json(base + "/retry")
                    self.assertEqual(ok, {"ok": True})
                    self.assertEqual(state["retry"], 2)
                    self.assertEqual(client.stats.retries, 1)
                    ok503 = await client.get_json(base + "/retry503?api_key=secret")
                    self.assertEqual(ok503, {"ok": True})
                    self.assertEqual(state["retry503"], 2)
                    self.assertEqual(client.stats.retries, 2)
                    response = await client.get(base + "/notfound")
                    self.assertEqual(response.status, 404)
                    with self.assertRaises(http.ProviderHttpError) as ctx:
                        await client.get_json(base + "/notfound?api_key=secret")
                    self.assertNotIn("secret", ctx.exception.url)
                    self.assertIn("api_key=***", ctx.exception.url)
                    self.assertEqual(state["notfound"], 2)  # exactly two requests, no retry
                    with self.assertRaises(http.ResponseTooLarge):
                        await client.request("GET", base + "/big", max_bytes=100)
                    response = await client.get(base + "/headers")
                    etag = next((value for key, value in response.headers.items() if key.lower() == "etag"), None)
                    self.assertEqual(etag, '"v1"')
            import asyncio
            asyncio.run(run())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
