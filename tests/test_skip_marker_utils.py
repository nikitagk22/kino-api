import unittest

from skip_marker_utils import build_introdb_markers, markers_for_sql, validate_segment


class IntroDbMarkerParserTests(unittest.TestCase):
    def test_keeps_all_credits_and_picks_the_plausible_block(self):
        parsed = build_introdb_markers(
            {
                "credits": [
                    {"start_ms": 291_000, "end_ms": 307_000},
                    {"start_ms": 2_786_722, "end_ms": None},
                ],
                "recap": [{"start_ms": 0, "end_ms": 0}],
            },
            duration_ms=2_820_000,
        )
        self.assertEqual(parsed["markers"]["credits_start"], 2786.722)
        self.assertIsNone(parsed["markers"]["credits_end"])
        self.assertTrue(parsed["flags"]["no_recap"])
        rejected = [item for item in parsed["variants"] if item["start"] == 291.0][0]
        self.assertIn("first half", rejected["rejected"])

    def test_rejects_credits_at_second_zero(self):
        parsed = build_introdb_markers(
            {"credits": [{"start_ms": 0, "end_ms": 64_959}]},
            duration_ms=2_880_000,
        )
        self.assertIsNone(parsed["markers"])

    def test_distinguishes_explicit_null_start_from_missing_start(self):
        explicit = build_introdb_markers(
            {"intro": [{"start_ms": None, "end_ms": 90_000}]},
            duration_ms=1_440_000,
        )
        self.assertEqual(explicit["markers"]["intro_start"], 0)
        self.assertEqual(explicit["markers"]["intro_end"], 90)

        missing = build_introdb_markers(
            {"intro": [{"end_ms": 90_000}]},
            duration_ms=1_440_000,
        )
        self.assertIsNone(missing["markers"])

    def test_zero_length_sentinel_is_a_flag_not_a_marker(self):
        parsed = build_introdb_markers({"recap": [{"start_ms": 0, "end_ms": 0}]})
        self.assertIsNone(parsed["markers"])
        self.assertTrue(parsed["flags"]["no_recap"])

    def test_rejects_an_intro_that_ends_after_the_middle(self):
        self.assertIn("middle", validate_segment("intro", 10, 170, 300_000))
        self.assertIsNone(validate_segment("intro", 10, 140, 300_000))

    def test_uses_group_duration_when_input_is_missing(self):
        parsed = build_introdb_markers({
            "group_duration_ms": 300_000,
            "intro": [{"start_ms": 10_000, "end_ms": 170_000}],
        })
        self.assertEqual(parsed["group_duration_ms"], 300_000)
        self.assertEqual(parsed["variants"][0]["durationMs"], 300_000)

    def test_reads_confidence_and_submission_count(self):
        parsed = build_introdb_markers({
            "intro": [
                {"start_ms": 1_000, "end_ms": 6_000, "confidence": 0.75},
                {"start_ms": 10_000, "end_ms": 20_000, "submission_count": 2},
            ],
        })
        self.assertEqual(parsed["variants"][0]["confidence"], 0.75)
        self.assertAlmostEqual(parsed["variants"][1]["confidence"], 2 / 3, places=6)

    def test_markers_for_sql_uses_the_expected_order(self):
        parsed = build_introdb_markers({
            "intro": [{"start_ms": 10_000, "end_ms": 20_000}],
            "recap": [{"start_ms": 1_000, "end_ms": 6_000}],
            "credits": [{"start_ms": 1_300_000, "end_ms": 1_400_000}],
            "preview": [{"start_ms": 1_410_000, "end_ms": 1_450_000}],
        })
        self.assertEqual(
            markers_for_sql(parsed),
            (10.0, 20.0, 1.0, 6.0, 1300.0, 1400.0, 1410.0, 1450.0),
        )


if __name__ == "__main__":
    unittest.main()
