import unittest

import metadata_enrichment
from metadata_enrichment import build_metadata_changes


def translations(ru=None, en=None):
    items = []
    if ru is not None:
        items.append({"iso_639_1": "ru", "iso_3166_1": "RU", "data": ru})
    if en is not None:
        items.append({"iso_639_1": "en", "iso_3166_1": "US", "data": en})
    return {"translations": items}


def base_payload(**overrides):
    payload = {
        "id": 93405,
        "original_language": "ko",
        "original_name": "오징어 게임",
        "name": "Игра в кальмара",
        "overview": "Описание на русском",
        "tagline": "",
        "status": "Returning Series",
        "vote_average": 8.4,
        "vote_count": 12000,
        "popularity": 250.5,
        "first_air_date": "2021-09-17",
        "episode_run_time": [50, 60],
        "genres": [{"name": "Драма"}, {"name": "Триллер"}],
        "production_countries": [{"name": "Южная Корея"}],
        "poster_path": "/poster.jpg",
        "backdrop_path": "/backdrop.jpg",
        "images": {
            "posters": [{"file_path": "/p1.jpg"}, {"file_path": "/p2.jpg"}],
            "backdrops": [{"file_path": "/b1.jpg"}],
        },
        "videos": {
            "results": [
                {
                    "site": "YouTube",
                    "type": "Trailer",
                    "key": "ru-trailer",
                    "official": True,
                    "iso_639_1": "ru",
                },
                {
                    "site": "YouTube",
                    "type": "Trailer",
                    "key": "en-trailer",
                    "official": True,
                    "iso_639_1": "en",
                },
            ]
        },
        "external_ids": {"imdb_id": "tt10919420"},
        "credits": {"cast": [], "crew": []},
        "seasons": [],
        "translations": translations(
            ru={"name": "Игра в кальмара", "overview": "Русское описание", "tagline": "Игра началась"},
            en={"name": "Squid Game", "overview": "English overview", "tagline": "The game begins"},
        ),
    }
    payload.update(overrides)
    return payload


def base_current(**overrides):
    current = {
        "title_ru": "Игра в кальмара",
        "title_en": "Игра в кальмара",
        "original_title": "Ojingeo geim",
        "overview_ru": "Старое описание",
        "overview_en": "",
        "tagline_ru": "",
        "tagline_en": "",
        "year": 2021,
        "release_date": "2021-09-17",
        "runtime": 55,
        "genres_ru": "Драма, Триллер",
        "countries_ru": "Южная Корея",
        "country_codes": None,
        "age_rating": "",
        "rating_tmdb": 8.4,
        "votes_tmdb": 12000,
        "popularity": 250.5,
        "status": "Returning Series",
        "budget": 0,
        "revenue": 0,
        "tmdb_poster_path": "https://image.tmdb.org/t/p/original/poster.jpg",
        "tmdb_backdrop_path": "https://image.tmdb.org/t/p/original/backdrop.jpg",
        "tmdb_posters": '["https://image.tmdb.org/t/p/original/p1.jpg"]',
        "tmdb_backdrops": '["https://image.tmdb.org/t/p/original/b1.jpg"]',
        "trailer_key_ru": "",
        "trailer_key_en": "",
        "imdb_id": "",
    }
    current.update(overrides)
    return current


class MetadataEnrichmentTests(unittest.TestCase):
    def test_default_cast_limit_is_40(self):
        self.assertEqual(metadata_enrichment.CAST_LIMIT_DEFAULT, 40)
        payload = {
            "credits": {
                "cast": [
                    {"id": index, "name": f"Actor {index}", "order": index}
                    for index in range(1, 61)
                ],
                "crew": [],
            },
        }
        self.assertEqual(len(metadata_enrichment.people_from_payload(payload, "movie")), 40)
    def test_uses_explicit_translations_and_fills_titles(self):
        result = build_metadata_changes(base_current(), base_payload(), "tv")
        self.assertEqual(result.changes["title_en"], "Squid Game")
        self.assertEqual(result.changes["overview_ru"], "Русское описание")
        self.assertEqual(result.changes["overview_en"], "English overview")
        self.assertEqual(result.changes["tagline_en"], "The game begins")
        self.assertEqual(result.changes["imdb_id"], "tt10919420")
        self.assertFalse(result.fallback)

    def test_does_not_overwrite_russian_title_with_original_fallback(self):
        current = base_current(title_ru="Красные розы", title_en="", original_title="Rote Rosen")
        payload = base_payload(
            original_language="de",
            original_name="Rote Rosen",
            name="Rote Rosen",
            translations=translations(en={}),
            overview="German overview",
            first_air_date="2006-11-06",
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("title_ru", result.changes)
        self.assertEqual(result.changes["title_en"], "Rote Rosen")
        self.assertTrue(result.fallback)

    def test_keeps_russian_fields_when_ru_translation_is_english(self):
        current = base_current(
            title_ru="Элена знает",
            title_en="Элена знает",
            overview_ru="Русское описание",
            tagline_ru="Русский слоган",
        )
        payload = base_payload(
            translations=translations(
                ru={
                    "name": "Elena Knows",
                    "overview": "English overview",
                    "tagline": "English tagline",
                },
                en={"name": "Elena Knows"},
            ),
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("title_ru", result.changes)
        self.assertNotIn("overview_ru", result.changes)
        self.assertNotIn("tagline_ru", result.changes)

    def test_does_not_fill_empty_russian_fields_from_english_translation(self):
        current = base_current(title_ru="", overview_ru="", tagline_ru="")
        payload = base_payload(
            translations=translations(
                ru={"name": "Elena Knows", "overview": "English overview", "tagline": "English tagline"},
                en={"name": "Elena Knows"},
            ),
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("title_ru", result.changes)
        self.assertNotIn("overview_ru", result.changes)
        self.assertNotIn("tagline_ru", result.changes)

    def test_does_not_replace_good_english_title_with_ascii_original(self):
        current = base_current(
            title_ru="Красные розы",
            title_en="Red Roses",
            original_title="Rote Rosen",
        )
        payload = base_payload(
            original_language="de",
            original_name="Rote Rosen",
            name="Rote Rosen",
            translations=translations(en={}),
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("title_en", result.changes)

    def test_uses_original_title_when_russian_field_is_empty(self):
        current = base_current(title_ru="", original_title="Rote Rosen")
        payload = base_payload(
            original_language="de",
            original_name="Rote Rosen",
            name="Rote Rosen",
            translations=translations(en={}),
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("title_ru", result.changes)
        self.assertFalse(result.fallback)

    def test_fills_russian_title_when_tmdb_main_title_is_cyrillic(self):
        current = base_current(title_ru="", original_title="Some Show")
        payload = base_payload(
            original_language="en",
            original_name="Some Show",
            name="Русское название",
            translations=translations(en={}),
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertEqual(result.changes["title_ru"], "Русское название")

    def test_skips_zero_and_empty_values(self):
        current = base_current(
            runtime=120,
            rating_tmdb=8.1,
            votes_tmdb=1000,
            budget=5000000,
            revenue=10000000,
            popularity=10.0,
        )
        payload = base_payload(
            runtime=0,
            vote_average=0,
            vote_count=0,
            budget=0,
            revenue=0,
            popularity=0,
            poster_path=None,
            backdrop_path=None,
            images={"posters": [], "backdrops": []},
            first_air_date="0000-00-00",
        )
        result = build_metadata_changes(current, payload, "movie")
        for column in (
            "runtime",
            "rating_tmdb",
            "votes_tmdb",
            "budget",
            "revenue",
            "popularity",
            "tmdb_poster_path",
            "tmdb_backdrop_path",
            "tmdb_posters",
            "tmdb_backdrops",
            "release_date",
            "year",
        ):
            self.assertNotIn(column, result.changes)

    def test_does_not_add_tv_budget_or_revenue(self):
        current = base_current(budget=0, revenue=0)
        payload = base_payload(budget=100, revenue=200)
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("budget", result.changes)
        self.assertNotIn("revenue", result.changes)

    def test_keeps_existing_imdb_id_on_mismatch(self):
        current = base_current(imdb_id="tt7654321")
        result = build_metadata_changes(current, base_payload(), "tv")
        self.assertNotIn("imdb_id", result.changes)
        self.assertTrue(any(note.startswith("imdb_mismatch:") for note in result.notes))

    def test_builds_seasons_and_skips_specials(self):
        payload = base_payload(
            seasons=[
                {"season_number": 0, "name": "Спешлы", "episode_count": 2},
                {
                    "season_number": 1,
                    "name": "Сезон 1",
                    "overview": "Первый сезон",
                    "episode_count": 9,
                    "air_date": "2021-09-17",
                    "poster_path": "/s1.jpg",
                },
                {"season_number": "bad", "name": "bad"},
            ]
        )
        result = build_metadata_changes(base_current(), payload, "tv")
        self.assertEqual(len(result.seasons), 1)
        season = result.seasons[0]
        self.assertEqual(season["season_number"], 1)
        self.assertEqual(season["name_ru"], "Сезон 1")
        self.assertEqual(season["episode_count"], 9)
        self.assertEqual(season["air_date"], "2021-09-17")
        self.assertTrue(season["poster_path"].endswith("/s1.jpg"))

    def test_collects_top_cast_and_directors(self):
        cast = [
            {
                "id": 1000 + index,
                "name": f"Актер {index}" if index % 2 == 0 else f"Actor {index}",
                "original_name": f"Actor {index}",
                "character": f"Персонаж {index}" if index % 2 == 0 else f"Character {index}",
                "profile_path": f"/person{index}.jpg",
                "order": index,
            }
            for index in range(25)
        ]
        crew = [
            {"id": 9001, "name": "Режиссер", "original_name": "Director", "job": "Director"},
            {"id": 9002, "name": "Writer", "original_name": "Writer", "job": "Writer"},
        ]
        payload = base_payload(credits={"cast": cast, "crew": crew})
        result = build_metadata_changes(base_current(), payload, "tv", cast_limit=20)
        self.assertEqual(len(result.people), 21)
        directors = [person for person in result.people if person["profession"] == "director"]
        self.assertEqual([person["id"] for person in directors], [9001])
        first = result.people[0]
        self.assertEqual(first["name_ru"], "Актер 0")
        self.assertEqual(first["name_en"], "Actor 0")
        self.assertEqual(first["character_ru"], "Персонаж 0")
        self.assertIsNone(first["character_en"])
        self.assertEqual(result.people[1]["character_en"], "Character 1")
        self.assertIsNone(result.people[1]["character_ru"])

    def test_extracts_age_ratings(self):
        movie_payload = base_payload(
            release_dates={
                "results": [
                    {"iso_3166_1": "US", "release_dates": [{"certification": "R"}]},
                    {"iso_3166_1": "RU", "release_dates": [{"certification": "18+"}]},
                ]
            }
        )
        movie = build_metadata_changes(base_current(), movie_payload, "movie")
        self.assertEqual(movie.changes["age_rating"], "18+")

        tv_payload = base_payload(
            content_ratings={
                "results": [
                    {"iso_3166_1": "US", "rating": "TV-MA"},
                    {"iso_3166_1": "RU", "rating": "18+"},
                ]
            }
        )
        tv = build_metadata_changes(base_current(), tv_payload, "tv")
        self.assertEqual(tv.changes["age_rating"], "18+")

    def test_writes_iso_country_codes_from_tmdb(self):
        current = base_current(countries_ru="Южная Корея", country_codes=None)
        payload = base_payload(
            production_countries=[
                {"iso_3166_1": "kr", "name": "South Korea"},
                {"iso_3166_1": "KR", "name": "South Korea"},
            ]
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertEqual(result.changes["country_codes"], ["KR"])

    def test_keeps_existing_country_codes_when_tmdb_has_none(self):
        current = base_current(country_codes=["KR"])
        payload = base_payload(production_countries=[])
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("country_codes", result.changes)

    def test_uses_origin_country_when_production_countries_are_empty(self):
        current = base_current(country_codes=None)
        payload = base_payload(production_countries=[], origin_country=["KR"])
        result = build_metadata_changes(current, payload, "tv")
        self.assertEqual(result.changes["country_codes"], ["KR"])

    def test_keeps_russian_genres_when_tmdb_falls_back_to_english(self):
        current = base_current(genres_ru="Драма, Триллер", countries_ru="Южная Корея")
        payload = base_payload(
            genres=[{"name": "Drama"}, {"name": "Thriller"}],
            production_countries=[{"name": "South Korea"}],
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("genres_ru", result.changes)
        self.assertNotIn("countries_ru", result.changes)

    def test_ignores_unknown_status(self):
        payload = base_payload(status="Some New Status")
        result = build_metadata_changes(base_current(), payload, "tv")
        self.assertNotIn("status", result.changes)

    def test_averages_tv_runtime_and_rejects_bad_dates(self):
        payload = base_payload(episode_run_time=[40, 50], first_air_date="not-a-date")
        result = build_metadata_changes(base_current(), payload, "tv")
        self.assertEqual(result.changes["runtime"], 45)
        self.assertNotIn("release_date", result.changes)
        self.assertNotIn("year", result.changes)

    def test_updates_trailer_when_tmdb_has_a_new_one(self):
        current = base_current(trailer_key_ru="old-ru", trailer_key_en="old-en")
        result = build_metadata_changes(current, base_payload(), "tv")
        self.assertEqual(result.changes["trailer_key_ru"], "ru-trailer")
        self.assertEqual(result.changes["trailer_key_en"], "en-trailer")

    def test_keeps_trailer_when_tmdb_has_none(self):
        current = base_current(trailer_key_ru="keep-me", trailer_key_en="keep-en")
        payload = base_payload(videos={"results": []})
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("trailer_key_ru", result.changes)
        self.assertNotIn("trailer_key_en", result.changes)

    def test_updates_images_non_empty_only(self):
        result = build_metadata_changes(
            base_current(tmdb_posters="[]", tmdb_backdrops="[]"),
            base_payload(),
            "tv",
        )
        self.assertEqual(
            result.changes["tmdb_posters"],
            [
                "https://image.tmdb.org/t/p/original/p1.jpg",
                "https://image.tmdb.org/t/p/original/p2.jpg",
            ],
        )
        self.assertEqual(
            result.changes["tmdb_backdrops"],
            ["https://image.tmdb.org/t/p/original/b1.jpg"],
        )

    def test_does_not_put_russian_main_overview_into_english(self):
        current = base_current(overview_en="")
        payload = base_payload(
            original_language="en",
            original_name="The Show",
            name="Шоу",
            overview="Русское описание",
            translations=translations(
                ru={"name": "Шоу", "overview": "Русское описание"},
                en={},
            ),
        )
        result = build_metadata_changes(current, payload, "tv")
        self.assertNotIn("overview_en", result.changes)

    def test_tv_aggregate_credits_are_preferred_and_roles_fill_character(self):
        aggregate_cast = [
            {
                "id": 1000 + index,
                "name": f"Актер {index}",
                "original_name": f"Actor {index}",
                "roles": [{"character": f"Роль {index}", "episode_count": 10 - index}],
                "order": index,
                "profile_path": f"/person{index}.jpg",
            }
            for index in range(25)
        ]
        payload = base_payload(
            credits={"cast": [{"id": 1, "name": "Только последний сезон"}], "crew": []},
            aggregate_credits={
                "cast": aggregate_cast,
                "crew": [
                    {"id": 9001, "name": "Режиссер", "original_name": "Director",
                     "jobs": [{"job": "Director"}]},
                    {"id": 9002, "name": "Сценарист", "original_name": "Writer",
                     "jobs": [{"job": "Writer"}]},
                ],
            },
        )
        result = build_metadata_changes(base_current(), payload, "tv", cast_limit=10)
        self.assertEqual(len(result.people), 11)
        self.assertEqual(result.people[0]["id"], 1000)
        self.assertEqual(result.people[0]["character_ru"], "Роль 0")
        self.assertEqual(result.people[0]["order_index"], 0)
        self.assertEqual(
            [person["id"] for person in result.people if person["profession"] == "director"],
            [9001],
        )

    def test_tmdb_release_dates_are_compact_and_do_not_touch_kp_fields(self):
        payload = base_payload(
            release_dates={"results": [
                {"iso_3166_1": "US", "release_dates": [
                    {"release_date": "1999-09-10T00:00:00.000Z", "type": 1},
                    {"release_date": "1999-10-15T00:00:00.000Z", "type": 3},
                    {"release_date": "2000-06-01T00:00:00.000Z", "type": 4},
                    {"release_date": "2000-05-23T00:00:00.000Z", "type": 5},
                    {"release_date": "2001-01-01T00:00:00.000Z", "type": 6},
                ]},
                {"iso_3166_1": "RU", "release_dates": [
                    {"release_date": "1999-11-25T00:00:00.000Z", "type": 2},
                    {"release_date": "2000-05-01T00:00:00.000Z", "type": 4},
                    {"release_date": "2000-05-20T00:00:00.000Z", "type": 5},
                ]},
            ]},
        )
        result = build_metadata_changes(base_current(), payload, "movie")
        summary = result.changes["tmdb_release_dates"]
        self.assertEqual(summary["world"], "1999-09-10")
        self.assertEqual(summary["theatrical"], "1999-10-15")
        self.assertEqual(summary["russia"], "1999-11-25")
        self.assertEqual(summary["digital"], "2000-05-01")
        self.assertEqual(summary["digitalRu"], "2000-05-01")
        self.assertEqual(summary["physical"], "2000-05-20")
        self.assertEqual(summary["physicalRu"], "2000-05-20")
        self.assertEqual(summary["tv"], "2001-01-01")
        self.assertNotIn("dvd", summary)
        self.assertNotIn("bluray", summary)
        self.assertFalse(any(key.startswith("kp_") for key in result.changes))

    def test_tv_does_not_write_tmdb_release_dates(self):
        payload = base_payload(
            release_dates={"results": [{"iso_3166_1": "RU", "release_dates": [
                {"release_date": "2021-09-17T00:00:00.000Z", "type": 1},
            ]}]},
        )
        result = build_metadata_changes(base_current(), payload, "tv")
        self.assertNotIn("tmdb_release_dates", result.changes)

    def test_extracts_tmdb_similar_and_recommendation_links(self):
        payload = base_payload(
            similar={"results": [{"id": 11}, {"id": 12}, {"id": 11}, {"id": 0}]},
            recommendations={"results": [{"id": 21}, {"id": 22}]},
        )
        result = build_metadata_changes(base_current(), payload, "tv")
        self.assertEqual(result.links["similar"], [11, 12])
        self.assertEqual(result.links["recommendations"], [21, 22])
        self.assertTrue(result.changed)

    def test_marks_links_checked_even_when_tmdb_returns_empty_lists(self):
        payload = base_payload(similar={"results": []}, recommendations={"results": []})
        result = build_metadata_changes(base_current(), payload, "tv")
        self.assertEqual(result.links, {"similar": [], "recommendations": []})


if __name__ == "__main__":
    unittest.main()
