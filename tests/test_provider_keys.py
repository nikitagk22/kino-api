"""Tests for single/list provider key parsing."""

from __future__ import annotations

import unittest

from provider_keys import first_env_key, kp_api_key, kp_api_keys, split_keys


class ProviderKeyTests(unittest.TestCase):
    def test_split_keys_accepts_commas_semicolons_and_spaces(self) -> None:
        self.assertEqual(split_keys("a, b;c  d", "", None, "a"), ["a", "b", "c", "d"])

    def test_kp_key_prefers_list_and_falls_back_to_single(self) -> None:
        self.assertEqual(kp_api_keys({"KP_API_KEYS": "k1,k2", "KP_API_KEY": "k0"}), ["k1", "k2", "k0"])
        self.assertEqual(kp_api_key({"KP_API_KEYS": "k1,k2", "KP_API_KEY": ""}), "k1")
        self.assertEqual(kp_api_key({"KP_API_KEYS": "", "KP_API_KEY": "single"}), "single")
        self.assertEqual(kp_api_key({}), "")

    def test_first_env_key_scans_names_in_order(self) -> None:
        self.assertEqual(first_env_key("A", "B", env={"A": "", "B": "b1,b2"}), "b1")


if __name__ == "__main__":
    unittest.main()
