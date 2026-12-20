import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from imdb_dataset import (
    catch_up_due,
    dataset_is_fresh,
    episode_number_mask,
    interval_due,
    is_imdb_id,
    next_run_at,
    next_weekday_run_at,
    parse_akas_row,
    parse_episode_row,
    parse_imdb_id,
    parse_rating_row,
    parse_run_time,
    sanitize_alias,
    season_is_covered,
    split_header,
    validate_header,
)


class ImdbIdTests(unittest.TestCase):
    def test_accepts_realistic_ids(self):
        for value in ("tt0944947", "tt1480055", "tt123456789"):
            self.assertTrue(is_imdb_id(value))
            self.assertEqual(parse_imdb_id(value), value)

    def test_rejects_malformed_ids(self):
        for value in (None, "", "tt", "ttabc", "tt1234", "tt1234567890123", " 12345", "nm1234567"):
            self.assertFalse(is_imdb_id(value))
            self.assertIsNone(parse_imdb_id(value))

    def test_strips_surrounding_whitespace(self):
        self.assertEqual(parse_imdb_id(" tt0944947 "), "tt0944947")


class RatingsParserTests(unittest.TestCase):
    def test_parses_a_normal_row(self):
        self.assertEqual(parse_rating_row("tt1480055\t8.9\t83473\n"), ("tt1480055", 8.9, 83473))

    def test_rejects_null_missing_and_out_of_range_ratings(self):
        for line in (
            r"tt1480055\N\N",
            "tt1480055\tN/A\t10",
            "tt1480055\t0\t10",
            "tt1480055\t-1\t10",
            "tt1480055\t10.1\t10",
            "tt1480055\tnan\t10",
            "tt1480055\tinf\t10",
            "tt1480055\t8.9\t-5",
            "tt1480055\t8.9\tmany",
            "tt1480055\t8.9",
            "bad\t8.9\t10",
        ):
            self.assertIsNone(parse_rating_row(line), line)

    def test_allows_zero_votes_but_not_negative(self):
        self.assertEqual(parse_rating_row("tt1480055\t8.9\t0"), ("tt1480055", 8.9, 0))
        self.assertIsNone(parse_rating_row("tt1480055\t8.9\t-1"))

    def test_handles_commas_in_vote_counts(self):
        self.assertEqual(
            parse_rating_row("tt1480055\t8.9\t83,473"),
            ("tt1480055", 8.9, 83473),
        )


class EpisodeParserTests(unittest.TestCase):
    def test_parses_a_normal_row(self):
        self.assertEqual(
            parse_episode_row("tt1480055\ttt0944947\t1\t1"),
            ("tt1480055", "tt0944947", 1, 1),
        )

    def test_honours_the_parent_filter(self):
        allowed = {"tt0944947"}
        self.assertEqual(
            parse_episode_row("tt1480055\ttt0944947\t1\t1", allowed),
            ("tt1480055", "tt0944947", 1, 1),
        )
        self.assertIsNone(parse_episode_row("tt1480055\ttt0000001\t1\t1", allowed))

    def test_rejects_specials_unaired_and_malformed_rows(self):
        for line in (
            r"tt1480055\ttt0944947\N\N",
            r"tt1480055\ttt0944947\N1",
            "tt1480055\ttt0944947\t1\t\\N",
            "tt1480055\ttt0944947\t0\t1",
            "tt1480055\ttt0944947\t1\t0",
            "tt1480055\ttt0944947\t-1\t1",
            "tt1480055\ttt0944947\t1\t-1",
            "tt1480055\ttt0944947\t1",
            "tt1480055\tnope\t1\t1",
            "nope\ttt0944947\t1\t1",
            "tt1480055\ttt0944947\t1\t999999999",
        ):
            self.assertIsNone(parse_episode_row(line), line)


class AliasTests(unittest.TestCase):
    def test_sanitizes_whitespace(self):
        self.assertEqual(sanitize_alias("  Red\u00a0  Roses \n"), "Red Roses")
        self.assertEqual(sanitize_alias("Game\tof  Thrones"), "Game of Thrones")

    def test_rejects_empty_null_and_control_values(self):
        for value in (None, "", "   ", r"\N", "N/A", "A\x00B", "A\x1fB", "x" * 401):
            self.assertIsNone(sanitize_alias(value), repr(value))

    def test_parses_an_english_alias(self):
        line = "tt0853076\t1\tRed Roses\tUS\ten\timdbDisplay\t\\N\t0"
        self.assertEqual(
            parse_akas_row(line),
            ("tt0853076", "Red Roses", "US", "en"),
        )

    def test_parses_the_original_title_without_a_region(self):
        line = "tt0853076\t2\tRote Rosen\t\\N\tde\toriginal\t\\N\t1"
        self.assertEqual(
            parse_akas_row(line),
            ("tt0853076", "Rote Rosen", None, "de"),
        )

    def test_keeps_russian_and_us_aliases(self):
        self.assertEqual(
            parse_akas_row("tt0853076\t1\tКрасные розы\tRU\tde\t\\N\t\\N\t0")[:2],
            ("tt0853076", "Красные розы"),
        )
        self.assertEqual(
            parse_akas_row("tt0853076\t1\tRed Roses\tUS\tde\t\\N\t\\N\t0")[:2],
            ("tt0853076", "Red Roses"),
        )
        self.assertIsNone(parse_akas_row("tt1\t1\tКрасные розы\tRU\tde\t\\N\t\\N\t0"))

    def test_filters_low_value_aliases(self):
        line = "tt0853076\t1\tRotas Rosen\tDE\tde\t\\N\t\\N\t0"
        self.assertIsNone(parse_akas_row(line))

    def test_honours_the_allowed_id_filter(self):
        line = "tt0853076\t1\tRed Roses\tUS\ten\timdbDisplay\t\\N\t0"
        self.assertEqual(parse_akas_row(line, {"tt0853076"})[1], "Red Roses")
        self.assertIsNone(parse_akas_row(line, {"tt0000001"}))

    def test_rejects_empty_or_malformed_alias_rows(self):
        for line in (
            "tt0853076\t1\t\tUS\ten\t\\N\t\\N\t0",
            r"tt0853076\t1\t\N\tUS\ten\t\N\t\N\t0",
            "tt0853076\t1\tRed Roses\tUS\ten",
            "nope\t1\tRed Roses\tUS\ten\timdbDisplay\t\\N\t0",
        ):
            self.assertIsNone(parse_akas_row(line), line)


class HeaderTests(unittest.TestCase):
    def test_header_round_trip(self):
        self.assertEqual(split_header("a\tb\tc\r\n"), ("a", "b", "c"))

    def test_accepts_extra_trailing_columns(self):
        validate_header(("a", "b", "c", "d"), ("a", "b"), "test")

    def test_rejects_a_changed_schema(self):
        with self.assertRaises(ValueError):
            validate_header(("a", "x", "c"), ("a", "b", "c"), "test")


class DatasetFreshnessTests(unittest.TestCase):
    def test_reuses_only_a_complete_recent_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "title.akas.tsv.gz"
            path.write_bytes(b"x" * 100)
            now = time.time()
            self.assertTrue(dataset_is_fresh(path, 50, 12, now=now))
            os.utime(path, (now - 13 * 3600, now - 13 * 3600))
            self.assertFalse(dataset_is_fresh(path, 50, 12, now=now))
            self.assertFalse(dataset_is_fresh(path, 200, 12, now=now))
            self.assertFalse(dataset_is_fresh(path.with_name("missing"), 50, 12, now=now))


class CoverageMaskTests(unittest.TestCase):
    def test_builds_a_mask_and_ignores_invalid_numbers(self):
        mask = episode_number_mask([1, 2, 3, 0, -1, None, "4"])
        self.assertEqual(mask, 0b11110)

    def test_accepts_a_fully_covered_season_with_extra_imdb_episodes(self):
        tmdb = episode_number_mask([1, 2, 3])
        imdb = episode_number_mask([1, 2, 3, 4, 99])
        self.assertTrue(season_is_covered(tmdb, imdb))

    def test_rejects_a_season_with_a_missing_imdb_episode(self):
        tmdb = episode_number_mask([1, 2, 3])
        imdb = episode_number_mask([1, 3, 4])
        self.assertFalse(season_is_covered(tmdb, imdb))

    def test_rejects_empty_or_zero_masks(self):
        self.assertFalse(season_is_covered(0, 0))
        self.assertFalse(season_is_covered(episode_number_mask([1]), 0))
        self.assertFalse(season_is_covered(0, episode_number_mask([1])))


class IntervalTests(unittest.TestCase):
    def test_first_run_is_due(self):
        self.assertTrue(interval_due(None, datetime.now(timezone.utc), 7))

    def test_not_due_before_interval(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        self.assertFalse(interval_due(now - timedelta(days=6), now, 7))

    def test_due_at_and_after_interval(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        self.assertTrue(interval_due(now - timedelta(days=7), now, 7))
        self.assertTrue(interval_due(now - timedelta(days=8), now, 7))

    def test_zero_interval_always_runs(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        self.assertTrue(interval_due(now, now, 0))


class ScheduleTests(unittest.TestCase):
    def test_parses_a_clock_value(self):
        self.assertEqual(parse_run_time("04:30"), (4, 30))
        self.assertEqual(parse_run_time(" 00:00 "), (0, 0))

    def test_rejects_bad_clock_values(self):
        for value in ("", "4", "24:00", "12:60", "aa:bb", None):
            with self.assertRaises(ValueError):
                parse_run_time(value)

    def test_next_run_today_or_tomorrow(self):
        before = datetime(2026, 11, 22, 0, 0, tzinfo=timezone.utc)  # 03:00 Minsk
        self.assertEqual(
            next_run_at(before, "04:30", "Europe/Minsk"),
            datetime(2026, 11, 22, 1, 30, tzinfo=timezone.utc),
        )
        after = datetime(2026, 11, 22, 2, 0, tzinfo=timezone.utc)  # 05:00 Minsk
        self.assertEqual(
            next_run_at(after, "04:30", "Europe/Minsk"),
            datetime(2026, 11, 23, 1, 30, tzinfo=timezone.utc),
        )

    def test_unknown_timezone_is_rejected(self):
        with self.assertRaises(ValueError):
            next_run_at(datetime.now(timezone.utc), "04:30", "Nowhere/Invalid")

    def test_next_weekly_run_is_monday_morning(self):
        tuesday = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)  # 15:00 Minsk
        self.assertEqual(
            next_weekday_run_at(tuesday, "07:00", "Europe/Minsk", 0),
            datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc),
        )

    def test_weekly_run_can_be_today_before_the_clock(self):
        monday_early = datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)  # 06:00 Minsk
        self.assertEqual(
            next_weekday_run_at(monday_early, "07:00", "Europe/Minsk", 0),
            datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc),
        )

    def test_weekly_run_moves_to_next_week_after_the_clock(self):
        monday_late = datetime(2026, 11, 30, 5, 0, tzinfo=timezone.utc)  # 08:00 Minsk
        self.assertEqual(
            next_weekday_run_at(monday_late, "07:00", "Europe/Minsk", 0),
            datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc),
        )

    def test_catch_up_only_inside_the_window(self):
        now = datetime(2026, 11, 22, 1, 45, tzinfo=timezone.utc)  # 04:45 Minsk
        self.assertTrue(catch_up_due(now, "04:30", "Europe/Minsk", 180))
        self.assertFalse(catch_up_due(now, "04:30", "Europe/Minsk", 5))
        early = datetime(2026, 11, 22, 0, 0, tzinfo=timezone.utc)  # 03:00 Minsk
        self.assertFalse(catch_up_due(early, "04:30", "Europe/Minsk", 180))


class TitleRatingsToggleTests(unittest.TestCase):
    @staticmethod
    def _load_worker():
        import importlib.util
        import sys
        import types

        saved = {name: sys.modules.get(name) for name in ("aiohttp", "asyncpg")}
        for name in ("aiohttp", "asyncpg"):
            if name not in sys.modules:
                sys.modules[name] = types.ModuleType(name)
        try:
            spec = importlib.util.spec_from_file_location(
                "imdb_dataset_worker_toggle_test",
                Path(__file__).resolve().parents[1] / "scripts" / "imdb_dataset_worker.py",
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module
        finally:
            for name, value in saved.items():
                if value is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = value

    def test_env_false_disables_title_ratings_when_cli_flag_is_absent(self):
        worker = self._load_worker()

        class Args:
            title_ratings = False

        self.assertFalse(worker.title_ratings_enabled(Args(), False))
        self.assertTrue(worker.title_ratings_enabled(Args(), True))

    def test_explicit_cli_flag_still_enables_title_ratings(self):
        worker = self._load_worker()

        class Args:
            title_ratings = True

        self.assertTrue(worker.title_ratings_enabled(Args(), False))
        self.assertEqual(worker.build_parser().parse_args([]).title_ratings, False)
        self.assertTrue(worker.build_parser().parse_args(["--title-ratings"]).title_ratings)


if __name__ == "__main__":
    unittest.main()
