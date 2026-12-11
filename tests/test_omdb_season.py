import unittest

from omdb_season import parse_omdb_season

TITLES = ("Game of Thrones", "A Song of Ice and Fire", "Игра престолов")


class OmdbSeasonParserTests(unittest.TestCase):
    def test_parses_positive_episode_ratings_and_skips_missing(self):
        payload = {
            "Response": "True",
            "Season": "1",
            "Title": "Game of Thrones",
            "Episodes": [
                {"Episode": "0", "imdbRating": "N/A"},
                {"Episode": "1", "imdbRating": "8.9"},
                {"Episode": "2", "imdbRating": "8.6"},
                {"Episode": "3", "imdbRating": "0"},
            ],
        }
        status, ratings, reason = parse_omdb_season(
            payload, season_number=1, title_candidates=TITLES,
        )
        self.assertEqual(status, "ok")
        self.assertEqual(ratings, {1: 8.9, 2: 8.6})
        self.assertIsNone(reason)

    def test_rejects_a_different_season(self):
        payload = {
            "Response": "True",
            "Season": "2",
            "Title": "Game of Thrones",
            "Episodes": [{"Episode": "1", "imdbRating": "8.9"}],
        }
        status, ratings, reason = parse_omdb_season(
            payload, season_number=1, title_candidates=TITLES,
        )
        self.assertEqual(status, "rejected")
        self.assertEqual(reason, "season_mismatch")
        self.assertEqual(ratings, {})

    def test_rejects_a_different_series_title(self):
        payload = {
            "Response": "True",
            "Season": "1",
            "Title": "Some Other Show",
            "Episodes": [{"Episode": "1", "imdbRating": "8.9"}],
        }
        status, ratings, reason = parse_omdb_season(
            payload, season_number=1, title_candidates=TITLES,
        )
        self.assertEqual(status, "rejected")
        self.assertEqual(reason, "title_mismatch")
        self.assertEqual(ratings, {})

    def test_handles_an_omdb_not_found_response(self):
        status, ratings, reason = parse_omdb_season(
            {"Response": "False", "Error": "Series or season not found!"},
            season_number=1,
            title_candidates=TITLES,
        )
        self.assertEqual(status, "not_found")
        self.assertEqual(reason, "response_false")
        self.assertEqual(ratings, {})

    def test_handles_an_empty_episode_list(self):
        status, ratings, reason = parse_omdb_season(
            {"Response": "True", "Season": "1", "Title": "Game of Thrones", "Episodes": []},
            season_number=1,
            title_candidates=TITLES,
        )
        self.assertEqual(status, "not_found")
        self.assertEqual(reason, "no_ratings")
        self.assertEqual(ratings, {})

    def test_handles_all_missing_ratings(self):
        status, ratings, reason = parse_omdb_season(
            {
                "Response": "True",
                "Season": "1",
                "Title": "Game of Thrones",
                "Episodes": [{"Episode": "1", "imdbRating": "N/A"}],
            },
            season_number=1,
            title_candidates=TITLES,
        )
        self.assertEqual(status, "not_found")
        self.assertEqual(reason, "no_ratings")
        self.assertEqual(ratings, {})

    def test_skips_invalid_episode_numbers_and_out_of_range_ratings(self):
        payload = {
            "Response": "True",
            "Season": "1",
            "Title": "Game of Thrones",
            "Episodes": [
                {"Episode": "bad", "imdbRating": "8.0"},
                {"Episode": "1", "imdbRating": "11"},
                {"Episode": "2", "imdbRating": "-1"},
                {"Episode": "3", "imdbRating": "7.5"},
            ],
        }
        status, ratings, reason = parse_omdb_season(
            payload, season_number=1, title_candidates=TITLES,
        )
        self.assertEqual(status, "ok")
        self.assertEqual(ratings, {3: 7.5})
        self.assertIsNone(reason)

    def test_accepts_a_localized_title_candidate(self):
        payload = {
            "Response": "True",
            "Season": "1",
            "Title": "Game of Thrones",
            "Episodes": [{"Episode": "1", "imdbRating": "8.9"}],
        }
        status, ratings, reason = parse_omdb_season(
            payload, season_number=1, title_candidates=("Игра престолов", "Game of Thrones"),
        )
        self.assertEqual(status, "ok")
        self.assertEqual(ratings, {1: 8.9})
        self.assertIsNone(reason)

    def test_rejects_malformed_payloads(self):
        for payload in (None, [], "not-json"):
            status, ratings, reason = parse_omdb_season(
                payload, season_number=1, title_candidates=TITLES,
            )
            self.assertEqual(status, "rejected")
            self.assertEqual(reason, "invalid_payload")
            self.assertEqual(ratings, {})

    def test_rejects_a_payload_without_a_season_number(self):
        status, ratings, reason = parse_omdb_season(
            {"Title": "Game of Thrones", "Episodes": []},
            season_number=1,
            title_candidates=TITLES,
        )
        self.assertEqual(status, "rejected")
        self.assertEqual(reason, "missing_season")
        self.assertEqual(ratings, {})

    def test_accepts_a_verified_imdb_title_alias(self):
        payload = {
            "Response": "True",
            "Season": "1",
            "Title": "Red Roses",
            "Episodes": [{"Episode": "1", "imdbRating": "7.1"}],
        }
        status, ratings, reason = parse_omdb_season(
            payload,
            season_number=1,
            title_candidates=("Rote Rosen", "Красные розы", "Red Roses"),
        )
        self.assertEqual(status, "ok")
        self.assertEqual(ratings, {1: 7.1})
        self.assertIsNone(reason)

    def test_handles_missing_episodes_as_not_found(self):
        status, ratings, reason = parse_omdb_season(
            {"Season": "1", "Title": "Game of Thrones"},
            season_number=1,
            title_candidates=TITLES,
        )
        self.assertEqual(status, "not_found")
        self.assertEqual(reason, "missing_episodes")
        self.assertEqual(ratings, {})


if __name__ == "__main__":
    unittest.main()
