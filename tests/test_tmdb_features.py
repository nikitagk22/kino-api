import json
import sys
import types
import unittest

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))

import catalog_sync_worker as sync
import tmdb_collections_sync as collections
import tmdb_links_pages as links
from metadata_enrichment import build_metadata_changes, tmdb_extras_from_payload


class MetadataExtrasTests(unittest.TestCase):
    def payload(self, **extra):
        data = {
            "id": 603,
            "title": "Матрица",
            "original_title": "The Matrix",
            "original_language": "en",
            "belongs_to_collection": {
                "id": 10,
                "name": "The Matrix Collection",
                "poster_path": "/collection-poster.jpg",
                "backdrop_path": "/collection-backdrop.jpg",
            },
            "production_companies": [
                {"id": 79, "name": "Village Roadshow Pictures", "logo_path": "/studio.png", "origin_country": "US"},
                {"id": 79, "name": "Duplicate", "logo_path": None},
            ],
            "networks": [
                {"id": 49, "name": "HBO", "logo_path": "/hbo.png", "origin_country": "US"},
            ],
            "spoken_languages": [
                {"iso_639_1": "EN", "name": "English", "english_name": "English"},
                {"iso_639_1": "en", "name": "Duplicate"},
                {"iso_639_1": "bad", "name": "Bad"},
            ],
            "keywords": {"keywords": [{"id": 1, "name": "cyberpunk"}, {"id": 1, "name": "dup"}]},
            "created_by": [{"id": 123, "name": "Creator", "profile_path": "/creator.jpg"}],
            "translations": {"translations": []},
            "credits": {"cast": [], "crew": []},
        }
        data.update(extra)
        return data

    def test_extracts_compact_tmdb_metadata_blocks(self):
        extras = tmdb_extras_from_payload(self.payload(), "movie")
        self.assertEqual(extras["tmdb_collection"]["id"], 10)
        self.assertEqual(extras["tmdb_collection"]["name"], "The Matrix Collection")
        self.assertTrue(extras["tmdb_collection"]["poster"].endswith("/collection-poster.jpg"))
        self.assertEqual(extras["production_companies"], [
            {
                "id": 79,
                "name": "Village Roadshow Pictures",
                "logo": extras["production_companies"][0]["logo"],
                "originCountry": "US",
            },
        ])
        self.assertEqual(extras["networks"][0]["name"], "HBO")
        self.assertEqual(extras["spoken_languages"], [{"code": "en", "name": "English"}])
        self.assertEqual(extras["original_language"], "en")
        self.assertEqual(extras["keywords"], [{"id": 1, "name": "cyberpunk"}])
        self.assertEqual(extras["creators"][0]["name"], "Creator")

    def test_tv_does_not_expose_movie_collection(self):
        extras = tmdb_extras_from_payload(self.payload(), "tv")
        self.assertNotIn("tmdb_collection", extras)
        self.assertIn("networks", extras)

    def test_build_metadata_changes_adds_extras_and_compares_json_values(self):
        first = build_metadata_changes({}, self.payload(), "movie")
        self.assertIn("tmdb_collection", first.changes)
        self.assertIn("production_companies", first.changes)
        self.assertIn("keywords", first.changes)
        current = {}
        for key, value in first.changes.items():
            if isinstance(value, (dict, list)):
                current[key] = json.dumps(value, ensure_ascii=False)
            else:
                current[key] = value
        second = build_metadata_changes(current, self.payload(), "movie")
        self.assertEqual(second.changes, {})


class TmdbCollectionSyncTests(unittest.TestCase):
    def test_alias_round_trip(self):
        self.assertEqual(collections.collection_alias(10), "tmdb-collection-10")
        self.assertEqual(collections.parse_collection_id("tmdb-collection-10"), 10)
        self.assertIsNone(collections.parse_collection_id("tmdb-collection-abc"))
        self.assertIsNone(collections.parse_collection_id("top250-movies"))

    def test_build_collection_payload_keeps_order_and_deduplicates_parts(self):
        payload = {
            "id": 10,
            "name": "The Matrix Collection",
            "overview": "Franchise",
            "poster_path": "/cp.jpg",
            "backdrop_path": "/cb.jpg",
            "parts": [
                {
                    "id": 603,
                    "title": "Матрица",
                    "original_title": "The Matrix",
                    "release_date": "1999-03-31",
                    "vote_average": 8.2,
                    "poster_path": "/m1.jpg",
                    "overview": "Neo",
                },
                {
                    "id": 603,
                    "title": "Дубль",
                    "release_date": "1999-01-01",
                },
                {
                    "id": 604,
                    "title": "The Matrix Reloaded",
                    "original_title": "The Matrix Reloaded",
                    "release_date": "2003-05-15",
                    "vote_average": 0,
                },
            ],
        }
        built = collections.build_collection_payload(payload, "https://img.test/orig")
        self.assertIsNotNone(built)
        self.assertEqual([card["id"]["tmdb"] for card in built["data"]], [603, 604])
        self.assertEqual(built["data"][0]["title"], {"ru": "Матрица", "original": "The Matrix"})
        self.assertEqual(built["data"][0]["poster"], "https://img.test/orig/m1.jpg")
        self.assertEqual(built["data"][0]["ratings"]["tmdb"], 8.2)
        self.assertIsNone(built["data"][1]["ratings"]["tmdb"])
        self.assertEqual(built["meta"]["collection"], "tmdb-collection-10")
        self.assertEqual(built["meta"]["name"], "The Matrix Collection")
        self.assertEqual(built["meta"]["total"], 2)


class TmdbLinksBackfillTests(unittest.TestCase):
    def test_extracts_details_blocks_and_ignores_duplicates(self):
        data = {
            "similar": {"results": [{"id": 2}, {"id": 1}, {"id": 2}, {"id": 0}]},
            "recommendations": {"results": [{"id": 3}]},
        }
        self.assertEqual(links.ids_from_details(data, "similar"), [2, 1])
        self.assertEqual(links.ids_from_details(data, "recommendations"), [3])
        self.assertEqual(links.ids_from_details({}, "similar"), [])

    def test_cache_patterns_cover_both_link_caches(self):
        self.assertEqual(
            links.link_cache_patterns("movie", 603),
            ("similar:v2:movie:603:%", "recommendations:v2:movie:603:%"),
        )


class OptionalSyncCompatibilityTests(unittest.TestCase):
    def meta(self, optional=False):
        columns = [
            {"name": "id", "data_type": "integer", "identity": False, "generated": False},
            {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
            {"name": "title_ru", "data_type": "text", "identity": False, "generated": False},
        ]
        if optional:
            columns.append({
                "name": "tmdb_collection", "data_type": "jsonb",
                "identity": False, "generated": False,
            })
        return {
            "titles": {
                "columns": columns,
                "primary_key": ["id", "media_type"],
                "dependencies": set(),
            }
        }

    def test_optional_migration_and_columns_are_hidden_from_manifest(self):
        old = self.meta(False)
        new = self.meta(True)
        migrations = ["127_drop_users_is_admin.sql", "128_tmdb_collections_metadata.sql"]
        old_snapshot = sync.schema_snapshot(old, ["127_drop_users_is_admin.sql"])
        new_snapshot = sync.schema_snapshot(new, migrations)
        self.assertNotIn("128_tmdb_collections_metadata.sql", new_snapshot["migrations"])
        self.assertEqual(new_snapshot["tables"], old_snapshot["tables"])
        self.assertEqual(sync.schema_digest(new), sync.schema_digest(old))
        # New target validates with an old target's manifest and vice versa.
        sync.validate_manifest_schema({"schema": new_snapshot}, new, ["127_drop_users_is_admin.sql"], ["titles"])
        sync.validate_manifest_schema({"schema": old_snapshot}, new, ["127_drop_users_is_admin.sql"], ["titles"])

    def test_old_and_new_payloads_are_both_accepted(self):
        old = self.meta(False)
        new = self.meta(True)
        old_row = {"id": 603, "media_type": "movie", "title_ru": "Матрица"}
        new_row = {**old_row, "tmdb_collection": {"id": 10, "name": "The Matrix Collection"}}
        sync.validate_payload(
            {"version": 1, "tables": {"titles": {"upserts": [old_row], "deletes": []}}},
            new, ["titles"],
        )
        sync.validate_payload(
            {"version": 1, "tables": {"titles": {"upserts": [new_row], "deletes": []}}},
            old, ["titles"],
        )
        sync.validate_payload(
            {"version": 1, "tables": {"titles": {"upserts": [new_row], "deletes": []}}},
            new, ["titles"],
        )

    def test_upsert_skips_optional_columns_only_when_no_row_has_them(self):
        meta = self.meta(True)["titles"]
        old_row = {"id": 603, "media_type": "movie", "title_ru": "Матрица"}
        new_row = {**old_row, "tmdb_collection": {"id": 10}}
        old_sql, _ = sync.build_upsert(meta, "titles", [old_row], frozenset(), "source_wins")
        new_sql, _ = sync.build_upsert(meta, "titles", [new_row], frozenset(), "source_wins")
        self.assertNotIn('"tmdb_collection"', old_sql)
        self.assertIn('"tmdb_collection"', new_sql)
        mixed_sql, _ = sync.build_upsert(meta, "titles", [old_row, new_row], frozenset(), "source_wins")
        self.assertIn('"tmdb_collection"', mixed_sql)
        self.assertIn(
            "CASE WHEN j.data ? 'tmdb_collection' THEN r.\"tmdb_collection\" ELSE existing.\"tmdb_collection\" END",
            mixed_sql,
        )
        self.assertIn('"tmdb_collection" = EXCLUDED."tmdb_collection"', mixed_sql)
        self.assertNotIn("COALESCE(EXCLUDED", mixed_sql)


if __name__ == "__main__":
    unittest.main()
