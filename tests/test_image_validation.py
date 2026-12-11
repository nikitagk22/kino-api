from __future__ import annotations

import unittest

from image_validation import clean_image_map, tmdb_image_url, valid_image_url, valid_tmdb_path


class ImageUrlTests(unittest.TestCase):
    def test_accepts_absolute_http_urls(self) -> None:
        self.assertEqual(
            valid_image_url("https://image.tmdb.org/t/p/original/a.jpg"),
            "https://image.tmdb.org/t/p/original/a.jpg",
        )
        self.assertEqual(
            valid_image_url("http://cdn.example.test/poster.png?x=1"),
            "http://cdn.example.test/poster.png?x=1",
        )

    def test_rejects_empty_and_malformed_values(self) -> None:
        for value in (None, "", "   ", "not-a-url", "ftp://example.test/a.jpg",
                      "https://", "https://example.test/", "https://example.test/a b.jpg"):
            with self.subTest(value=value):
                self.assertIsNone(valid_image_url(value))

    def test_rejects_placeholders(self) -> None:
        for value in (
            "https://kinopoiskapiunofficial.tech/images/posters/kp/no-poster.png",
            "https://example.test/placeholder.jpg",
            "https://example.test/image-not-available.jpg",
            "https://example.test/null.jpg",
            "https://example.test/undefined.png",
        ):
            with self.subTest(value=value):
                self.assertIsNone(valid_image_url(value))

    def test_tmdb_paths(self) -> None:
        self.assertEqual(valid_tmdb_path("/abc_1.jpg"), "/abc_1.jpg")
        self.assertEqual(valid_tmdb_path("/abc.webp"), "/abc.webp")
        for value in (None, "", "abc.jpg", "/abc", "/no-poster.png", "/abc.gif"):
            with self.subTest(value=value):
                self.assertIsNone(valid_tmdb_path(value))
        self.assertEqual(tmdb_image_url("/abc.jpg"), "https://image.tmdb.org/t/p/original/abc.jpg")
        self.assertIsNone(tmdb_image_url(None))

    def test_clean_image_map_keeps_only_valid_urls(self) -> None:
        cleaned = clean_image_map({
            "poster": "https://example.test/poster.jpg",
            "cover": None,
            "logo": "https://example.test/no-poster.png",
            "preview": "not-a-url",
        })
        self.assertEqual(cleaned, {"poster": "https://example.test/poster.jpg"})


if __name__ == "__main__":
    unittest.main()
