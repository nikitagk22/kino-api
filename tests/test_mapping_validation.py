import unittest

from mapping_validation import (
    kp_candidate_confidence,
    kp_owner_action,
    kp_type_matches,
    score_kp_details,
    title_similarity_translit,
    titles_match,
    transliterate_ru,
    validate_kp_details,
)


class MappingValidationTest(unittest.TestCase):
    def test_rejects_movie_card_with_tv_namespace(self):
        details = {
            "type": "TV_SERIES",
            "imdbId": "tt0348914",
            "year": 2004,
            "nameRu": "Дэдвуд",
            "nameOriginal": "Deadwood",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt0348914", 2004, "Дэдвуд", "Deadwood",
        )
        self.assertFalse(ok)
        self.assertIn("kp_type_mismatch", reason)

    def test_rejects_wrong_imdb(self):
        details = {
            "type": "FILM",
            "imdbId": "tt0129686",
            "year": 1998,
            "nameRu": "Мичман Хорнблауэр: Равные шансы",
            "nameOriginal": "Hornblower: The Even Chance",
        }
        ok, reason = validate_kp_details(
            details,
            "movie",
            "tt0082010",
            1981,
            "Американский оборотень в Лондоне",
            "An American Werewolf in London",
        )
        self.assertFalse(ok)
        self.assertIn("imdb_mismatch", reason)

    def test_accepts_wrong_kp_imdb_when_runtime_and_year_match(self):
        details = {
            "type": "FILM",
            "imdbId": "tt2654430",
            "year": 2013,
            "filmLength": 106,
            "nameRu": "Одержимость",
            "nameOriginal": "Whiplash",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt2582802", 2014, "Одержимость", "Whiplash",
            runtime=107,
        )
        self.assertTrue(ok, reason)
        self.assertIn("imdb_mismatch_runtime_match", reason)

    def test_rejects_wrong_kp_imdb_when_runtime_is_different(self):
        details = {
            "type": "FILM",
            "imdbId": "tt2654430",
            "year": 2013,
            "filmLength": 18,
            "nameRu": "Одержимость",
            "nameOriginal": "Whiplash",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt2582802", 2014, "Одержимость", "Whiplash",
            runtime=107,
        )
        self.assertFalse(ok)
        self.assertIn("imdb_mismatch", reason)

    def test_runtime_match_does_not_override_a_title_mismatch(self):
        details = {
            "type": "FILM",
            "imdbId": "tt2654430",
            "year": 2013,
            "filmLength": 106,
            "nameRu": "Совсем другой фильм",
            "nameOriginal": "A Different Film",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt2582802", 2014, "Одержимость", "Whiplash",
            runtime=107,
        )
        self.assertFalse(ok)
        self.assertIn("imdb_mismatch", reason)

    def test_score_prefers_exact_imdb_over_runtime_match(self):
        exact = {
            "type": "FILM", "imdbId": "tt2582802", "year": 2014, "filmLength": 107,
            "nameRu": "Одержимость", "nameOriginal": "Whiplash",
            "ratingKinopoiskVoteCount": 1000,
        }
        mismatched = {**exact, "imdbId": "tt2654430", "year": 2013, "filmLength": 106}
        exact_score = score_kp_details(
            exact, "movie", "tt2582802", 2014, "Одержимость", "Whiplash", runtime=107,
        )
        mismatch_score = score_kp_details(
            mismatched, "movie", "tt2582802", 2014, "Одержимость", "Whiplash", runtime=107,
        )
        self.assertGreater(exact_score, mismatch_score)
        self.assertGreater(mismatch_score, float("-inf"))

    def test_accepts_matching_imdb(self):
        details = {
            "type": "FILM",
            "imdbId": "tt0145487",
            "year": 2002,
            "nameRu": "Человек-паук",
            "nameOriginal": "Spider-Man",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt0145487", 2002, "Человек-паук", "Spider-Man",
        )
        self.assertTrue(ok, reason)

    def test_accepts_imdb_match_despite_premiere_year_difference(self):
        details = {
            "type": "TV_SERIES",
            "imdbId": "tt5622316",
            "year": 2017,
            "nameRu": "Избранные",
            "nameOriginal": "The Chosen",
        }
        ok, reason = validate_kp_details(
            details, "tv", "tt5622316", 2019, "Избранные", "The Chosen",
        )
        self.assertTrue(ok, reason)

    def test_imdb_candidate_still_requires_a_title_match(self):
        details = {
            "type": "FILM",
            "imdbId": "tt0145487",
            "year": 2002,
            "nameRu": "Совсем другой фильм",
            "nameOriginal": "A Completely Different Film",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt0145487", 2002, "Человек-паук", "Spider-Man",
            require_title_year=True,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "title_mismatch")

    def test_imdb_candidate_allows_a_two_year_premiere_window(self):
        details = {
            "type": "TV_SERIES",
            "imdbId": "tt5622316",
            "year": 2017,
            "nameRu": "Избранные",
            "nameOriginal": "The Chosen",
        }
        ok, reason = validate_kp_details(
            details, "tv", "tt5622316", 2019, "Избранные", "The Chosen",
            require_title_year=True,
        )
        self.assertTrue(ok, reason)

    def test_imdb_candidate_rejects_a_large_year_gap(self):
        details = {
            "type": "FILM",
            "imdbId": "tt0145487",
            "year": 1992,
            "nameRu": "Человек-паук",
            "nameOriginal": "Spider-Man",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt0145487", 2002, "Человек-паук", "Spider-Man",
            require_title_year=True,
        )
        self.assertFalse(ok)
        self.assertIn("year_mismatch", reason)

    def test_imdb_candidate_without_title_or_year_is_rejected(self):
        details = {
            "type": "FILM",
            "imdbId": "tt0145487",
            "nameRu": None,
            "nameOriginal": None,
            "year": None,
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt0145487", None, None, None,
            require_title_year=True,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "title_year_unverified")

    def test_ignores_imdb_whitespace(self):
        details = {
            "type": "FILM",
            "imdbId": "tt5697728 ",
            "year": 2019,
            "nameRu": "Тест",
            "nameOriginal": "Test",
        }
        ok, reason = validate_kp_details(
            details, "movie", "tt5697728", 2019, "Тест", "Test",
        )
        self.assertTrue(ok, reason)

    def test_rejects_imdb_mismatch_even_when_title_and_year_match(self):
        details = {
            "type": "TV_SERIES",
            "imdbId": "tt10440412",
            "year": 2019,
            "nameRu": "Избранные",
            "nameOriginal": "Los elegidos",
        }
        ok, reason = validate_kp_details(
            details, "tv", "tt5622316", 2019, "Избранные", "The Chosen",
        )
        self.assertFalse(ok)
        self.assertIn("imdb_mismatch", reason)

    def test_score_prefers_imdb_match_and_higher_votes(self):
        correct = {
            "type": "FILM",
            "imdbId": "tt13097932",
            "year": 2023,
            "nameRu": "Одна жизнь",
            "nameOriginal": "One Life",
            "ratingKinopoisk": 8.5,
            "ratingKinopoiskVoteCount": 293569,
        }
        duplicate = {
            "type": "FILM",
            "imdbId": "tt13097932",
            "year": 2023,
            "nameRu": "Одна жизнь",
            "nameOriginal": None,
            "ratingKinopoisk": 5.6,
            "ratingKinopoiskVoteCount": 4616,
        }
        wrong_imdb = {
            "type": "TV_SERIES",
            "imdbId": "tt10440412",
            "year": 2019,
            "nameRu": "Избранные",
            "nameOriginal": "Los elegidos",
            "ratingKinopoiskVoteCount": 55,
        }
        self.assertGreater(
            score_kp_details(correct, "movie", "tt13097932", 2023, "Одна жизнь", "One Life"),
            score_kp_details(duplicate, "movie", "tt13097932", 2023, "Одна жизнь", "One Life"),
        )
        self.assertEqual(
            score_kp_details(wrong_imdb, "tv", "tt5622316", 2019, "Избранные", "The Chosen"),
            float("-inf"),
        )

    def test_accepts_title_and_year_without_imdb(self):
        details = {
            "type": "TV_SERIES",
            "imdbId": None,
            "year": 2010,
            "nameRu": "Ходячие мертвецы",
            "nameOriginal": "The Walking Dead",
        }
        ok, reason = validate_kp_details(
            details, "tv", None, 2010, "Ходячие мертвецы", "The Walking Dead",
        )
        self.assertTrue(ok, reason)

    def test_type_mapping(self):
        self.assertTrue(kp_type_matches("movie", "FILM"))
        self.assertTrue(kp_type_matches("movie", "TV_MOVIE"))
        self.assertFalse(kp_type_matches("movie", "TV_SERIES"))
        self.assertTrue(kp_type_matches("tv", "TV_SERIES"))
        self.assertTrue(kp_type_matches("tv", "MINI_SERIES"))
        self.assertFalse(kp_type_matches("tv", "FILM"))

    def test_title_similarity(self):
        self.assertTrue(titles_match("Человек-паук", "Человек паук"))
        self.assertTrue(titles_match("Spider-Man", "spider man"))
        self.assertFalse(titles_match("Дэдвуд", "Городские пижоны"))

    def test_transliteration_for_imdb_titles(self):
        self.assertEqual(transliterate_ru("Про это самое"), "Pro eto samoe")
        self.assertEqual(transliterate_ru("Красный 5"), "Krasnyy 5")
        self.assertEqual(transliterate_ru("Точка ноль"), "Tochka nol")
        self.assertEqual(transliterate_ru("Комбинация"), "Kombinatsiya")
        self.assertEqual(transliterate_ru("Already Latin"), "Already Latin")

    def test_transliterated_similarity_matches_correct_pairs(self):
        self.assertGreaterEqual(title_similarity_translit("Про это самое", "Pro eto samoe"), 0.99)
        self.assertGreaterEqual(title_similarity_translit("Красный 5", "Krasnyy 5"), 0.99)
        self.assertGreaterEqual(title_similarity_translit("Комбинация", "Kombinatsiya"), 0.99)
        self.assertLess(title_similarity_translit("Комбинация", "A Completely Different Show"), 0.5)

    def test_transliteration_does_not_change_english_contract(self):
        self.assertEqual(title_similarity_translit("Spider-Man", "spider man"), 1.0)
        self.assertLess(title_similarity_translit("Дэдвуд", "Городские пижоны"), 0.5)

    def test_kp_owner_action_classifies_negative_duplicate(self):
        row = {"id": 5047301, "media_type": "tv", "title_ru": "Красный 5",
               "title_en": "Red 5", "year": 2024}
        owner = {"id": -5047301, "media_type": "tv", "title_ru": "Красный 5",
                 "title_en": "Red 5", "year": 2024}
        self.assertEqual(kp_owner_action(row, owner), "duplicate_kp")

    def test_kp_owner_action_rejects_positive_owner(self):
        row = {"id": 1, "media_type": "tv", "title_ru": "Красный 5", "year": 2024}
        owner = {"id": 2, "media_type": "tv", "title_ru": "Красный 5", "year": 2024}
        self.assertEqual(kp_owner_action(row, owner), "id_taken")

    def test_kp_owner_action_rejects_mismatched_duplicate(self):
        row = {"id": 1, "media_type": "tv", "title_ru": "Красный 5", "year": 2024}
        other_year = {"id": -5, "media_type": "tv", "title_ru": "Красный 5", "year": 2015}
        other_title = {"id": -5, "media_type": "tv", "title_ru": "Другой сериал", "year": 2024}
        other_type = {"id": -5, "media_type": "movie", "title_ru": "Красный 5", "year": 2024}
        for owner in (other_year, other_title, other_type):
            with self.subTest(owner=owner):
                self.assertEqual(kp_owner_action(row, owner), "id_taken")

    def test_kp_owner_action_free_and_same_row(self):
        row = {"id": 1, "media_type": "tv", "title_ru": "Красный 5", "year": 2024}
        self.assertEqual(kp_owner_action(row, None), "free")
        self.assertEqual(kp_owner_action(row, row), "free")

    def test_kp_candidate_confidence_requires_an_anchor(self):
        row = {"imdb_id": None}
        self.assertEqual(kp_candidate_confidence(row, {"year": 2026}), "year")
        self.assertEqual(
            kp_candidate_confidence(row, {"ratingKinopoiskVoteCount": 10}),
            "low_confidence",
        )
        self.assertEqual(kp_candidate_confidence(row, {"year": None}), "low_confidence")
        self.assertEqual(
            kp_candidate_confidence({"imdb_id": "tt1"}, {"imdbId": "tt1"}),
            "imdb",
        )
        self.assertEqual(
            kp_candidate_confidence({"imdb_id": "tt1"}, {"imdbId": "tt2"}),
            "imdb_mismatch",
        )


if __name__ == "__main__":
    unittest.main()
