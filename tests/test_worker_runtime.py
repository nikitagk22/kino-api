"""Tests for shared Python worker runtime helpers."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from worker_runtime import env_limit, optional_env_limit, positive_limit


class LimitParsingTests(unittest.TestCase):
    def test_non_positive_limit_falls_back_to_default(self) -> None:
        self.assertEqual(positive_limit(0, 200000), 200000)
        self.assertEqual(positive_limit(-5, 200000), 200000)
        self.assertEqual(positive_limit("0", 1500), 1500)
        self.assertEqual(positive_limit("7", 1500), 7)
        self.assertEqual(positive_limit("bad", 500), 500)

    def test_env_limit_ignores_zero_override(self) -> None:
        with patch.dict(os.environ, {"PEOPLE_LIMIT": "0"}, clear=False):
            self.assertEqual(env_limit("PEOPLE_LIMIT", 200000), 200000)
        with patch.dict(os.environ, {"PEOPLE_LIMIT": "42"}, clear=False):
            self.assertEqual(env_limit("PEOPLE_LIMIT", 200000), 42)

    def test_optional_env_limit_keeps_zero_meaning_unlimited(self) -> None:
        with patch.dict(os.environ, {"IMDB_GRAPHQL_AUDIT_LIMIT": "0"}, clear=False):
            self.assertEqual(optional_env_limit("IMDB_GRAPHQL_AUDIT_LIMIT", 100), 0)
        with patch.dict(os.environ, {"IMDB_GRAPHQL_AUDIT_LIMIT": "15"}, clear=False):
            self.assertEqual(optional_env_limit("IMDB_GRAPHQL_AUDIT_LIMIT", 100), 15)


if __name__ == "__main__":
    unittest.main()
