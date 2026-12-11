"""Tests for Alloha-based validation of existing KP ids."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


validator = _load("validate_kp_alloha_test", "scripts/validate_kp_alloha.py")


def card(**overrides):
    value = {
        "name": "Пятнадцать дней меж двух столиц",
        "original_name": "Two Capitals",
        "year": 2026,
        "ids": {"kp": 15202686, "kp_alternative": [], "imdb": "tt38734657", "tmdb": 203483},
        "category": {"slug": "serial"},
    }
    value.update(overrides)
    return value


class ValidationTests(unittest.TestCase):
    def test_accepts_matching_tmdb_and_kp(self):
        row = {
            "id": 203483, "media_type": "tv", "title_ru": "15 дней",
            "title_en": None, "original_title": "15 Days", "year": 2026,
            "imdb_id": "tt38734657", "kp_id": 15202686,
        }
        self.assertEqual(validator.validate_card(row, card())[0], True)

    def test_accepts_kp_in_alternative_list(self):
        row = {
            "id": -10213063, "media_type": "tv", "title_ru": "Изгой",
            "title_en": None, "original_title": "Изгой", "year": 2025,
            "imdb_id": None, "kp_id": 10213063,
        }
        value = card(
            name="Изгой", original_name="Изгой", year=2025,
            ids={"kp": 4934466, "kp_alternative": [10213063], "imdb": None, "tmdb": None},
        )
        self.assertEqual(validator.validate_card(row, value), (True, "title_year"))

    def test_rejects_wrong_tmdb_and_imdb(self):
        row = {
            "id": 203483, "media_type": "tv", "title_ru": "Другое",
            "title_en": None, "original_title": "Other", "year": 2026,
            "imdb_id": "tt0000001", "kp_id": 15202686,
        }
        ok, reason = validator.validate_card(row, card())
        self.assertFalse(ok)
        self.assertIn("imdb_mismatch", reason)

        row["imdb_id"] = "tt38734657"
        value = card(ids={"kp": 15202686, "kp_alternative": [], "imdb": "tt38734657", "tmdb": 999})
        ok, reason = validator.validate_card(row, value)
        self.assertFalse(ok)
        self.assertIn("tmdb_mismatch", reason)

    def test_rejects_a_card_without_the_requested_kp_id(self):
        row = {
            "id": 203483, "media_type": "tv", "title_ru": "15 дней",
            "title_en": None, "original_title": "15 Days", "year": 2026,
            "imdb_id": "tt38734657", "kp_id": 15202686,
        }
        value = card(ids={"kp": 999, "kp_alternative": [], "imdb": "tt38734657", "tmdb": 203483})
        self.assertEqual(validator.validate_card(row, value), (False, "kp_id_not_in_card"))


if __name__ == "__main__":
    unittest.main()
