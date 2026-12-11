"""Anime id matching must score title/year/kind, not take the first search hit."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_aiohttp = sys.modules.get("aiohttp")
if _aiohttp is None:
    _aiohttp = types.ModuleType("aiohttp")
    sys.modules["aiohttp"] = _aiohttp
if not hasattr(_aiohttp, "ClientSession"):
    _aiohttp.ClientSession = type("ClientSession", (), {})
if not hasattr(_aiohttp, "ClientTimeout"):
    _aiohttp.ClientTimeout = lambda **kwargs: None
if not hasattr(_aiohttp, "ClientError"):
    _aiohttp.ClientError = type("ClientError", (Exception,), {})
_asyncpg = sys.modules.get("asyncpg")
if _asyncpg is None:
    _asyncpg = types.ModuleType("asyncpg")
    sys.modules["asyncpg"] = _asyncpg
if not hasattr(_asyncpg, "Pool"):
    _asyncpg.Pool = type("Pool", (), {})


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


daily = _load("daily_updater_anime_matching_test", "scripts/daily_updater.py")


def item(**overrides):
    value = {
        "id": 71883,
        "media_type": "movie",
        "title_ru": "Красная черта",
        "title_en": "Redline",
        "original_title": "レッドライン",
        "year": 2009,
        "myanimelist_id": None,
        "shikimori_id": None,
    }
    value.update(overrides)
    return value


def candidate(anime_id: int, titles, year, kind, item_row=None):
    return {
        "id": anime_id,
        "titles": titles,
        "year": year,
        "kind": kind,
        "item": item_row or item(),
    }


class KindTests(unittest.TestCase):
    def test_exact_kind_ranks_above_variant(self):
        self.assertEqual(daily.anime_kind_rank("tv", "tv"), 2)
        self.assertEqual(daily.anime_kind_rank("tv", "ona"), 1)
        self.assertEqual(daily.anime_kind_rank("tv", "movie"), 0)
        self.assertEqual(daily.anime_kind_rank("movie", "movie"), 2)
        self.assertEqual(daily.anime_kind_rank("movie", "tv_special"), 1)
        self.assertEqual(daily.anime_kind_rank("movie", "tv"), 0)


class ScoringTests(unittest.TestCase):
    def test_movie_beats_pilot_with_same_title(self):
        row = item()
        result = daily.best_anime_candidate([
            candidate(11483, ["Redline Pilot"], 2009, "special", item_row=row),
            candidate(6675, ["Redline"], 2009, "movie", item_row=row),
        ])
        self.assertEqual(result, 6675)

    def test_tv_ona_is_allowed_and_exact_title_wins(self):
        row = item(
            id=95710, media_type="tv",
            title_ru="Меланхолия Харухи Судзумии-тян",
            title_en="The Melancholy of Haruhi-chan Suzumiya",
            original_title="涼宮ハルヒちゃんの憂鬱",
            year=2009,
        )
        result = daily.best_anime_candidate([
            candidate(4382, ["Suzumiya Haruhi no Yuuutsu (2009)"], 2009, "tv", item_row=row),
            candidate(5118, ["Suzumiya Haruhi-chan no Yuuutsu", "Меланхолия Харухи Судзумии-тян"], 2009, "ona", item_row=row),
        ])
        self.assertEqual(result, 5118)

    def test_missing_candidate_year_is_rejected(self):
        row = item(year=2015, title_en="Momokuri", title_ru="Момокури")
        result = daily.best_anime_candidate([
            candidate(53035, ["Onegai! Momojiri Zoku"], None, "tv", item_row=row),
            candidate(30014, ["Momokuri"], 2015, "ona", item_row=row),
        ])
        self.assertEqual(result, 30014)

    def test_wrong_title_is_rejected(self):
        row = item()
        result = daily.best_anime_candidate([
            candidate(2970, ["Night Wizard"], 2007, "tv", item_row=row),
        ])
        self.assertIsNone(result)

    def test_ambiguous_candidates_are_not_guessed(self):
        row = item(year=2026, title_en="Same Title")
        result = daily.best_anime_candidate([
            candidate(1, ["Same Title"], 2026, "tv", item_row=row),
            candidate(2, ["Same Title"], 2026, "tv", item_row=row),
        ])
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
