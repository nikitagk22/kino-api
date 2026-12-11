"""Tests for the Shikimori/MAL anime id audit."""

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


audit = _load("anime_id_audit_test", "scripts/anime_id_audit.py")


def row(**overrides):
    value = {
        "id": 71883,
        "media_type": "movie",
        "kp_id": 597442,
        "imdb_id": "tt1483797",
        "shikimori_id": 11483,
        "myanimelist_id": 11483,
        "title_ru": "Красная черта",
        "title_en": "Redline",
        "original_title": "レッドライン",
        "year": 2009,
        "mapped_mal_ids": [],
    }
    value.update(overrides)
    return value


def details(anime_id: int, **overrides):
    value = {
        "id": anime_id,
        "name": "Redline",
        "russian": "Красная черта",
        "english": ["Redline"],
        "japanese": ["レッドライン"],
        "synonyms": [],
        "aired_on": "2009-08-14",
        "kind": "movie",
        "score": "8.29",
        "myanimelist_id": anime_id,
    }
    value.update(overrides)
    return value


def candidate(anime_id: int, source: str, title_score: float, **overrides):
    kind = overrides.get("kind", "movie")
    media_type = overrides.pop("media_type", "movie")
    return audit.Candidate(
        id=anime_id,
        source=source,
        details=details(anime_id, **overrides),
        title_score=title_score,
        year_diff=overrides.pop("year_diff", 0),
        kind_ok=audit.kind_matches(media_type, kind),
        kind_rank=audit.kind_rank(media_type, kind),
        part_ok=not audit.part_conflict(
            {"title_ru": overrides.get("local_title_ru", "Redline")},
            details(anime_id, **overrides),
        ),
        spinoff_ok=not audit.spinoff_mismatch(
            {"title_en": overrides.get("local_title_en", "Redline")},
            details(anime_id, **overrides),
        ),
        anchor=overrides.pop("anchor", source in ("kodik", "mal")),
        mal_match=overrides.pop("mal_match", source == "mal"),
    )


class TitleTests(unittest.TestCase):
    def test_normalizes_case_punctuation_and_yo(self):
        self.assertEqual(audit.normalize_title("Красная черта: Пилот"), "красная черта пилот")
        self.assertEqual(audit.normalize_title("Красная черта — Пилот"), "красная черта пилот")
        self.assertEqual(audit.normalize_title("Ёлка"), "елка")

    def test_exact_and_substring_scores(self):
        self.assertEqual(audit.title_similarity("Redline", "Redline"), 1.0)
        self.assertGreaterEqual(audit.title_similarity("Redline", "Redline Pilot"), 0.9)
        self.assertLess(audit.title_similarity("Redline", "Gundam"), 0.5)

    def test_kind_matching(self):
        self.assertTrue(audit.kind_matches("tv", "tv"))
        self.assertTrue(audit.kind_matches("tv", "tv_special"))
        self.assertFalse(audit.kind_matches("tv", "movie"))
        self.assertTrue(audit.kind_matches("movie", "ova"))
        self.assertFalse(audit.kind_matches("movie", "tv"))


class SelectionTests(unittest.TestCase):
    def test_replaces_wrong_current_id_with_validated_kodik_candidate(self):
        current = candidate(11483, "current", 0.7, name="Redline Pilot", russian="Красная черта: Пилотный эпизод")
        correct = candidate(6675, "kodik", 1.0)
        chosen, action = audit.choose_candidate([current, correct])
        self.assertEqual((chosen.id, action), (6675, "replace"))

    def test_keeps_valid_current_id_when_alternative_is_similar(self):
        current = candidate(6675, "current", 0.95)
        other = candidate(11483, "kodik", 0.9)
        chosen, action = audit.choose_candidate([current, other])
        self.assertEqual((chosen.id, action), (6675, "keep"))

    def test_does_not_trust_kodik_title_alone(self):
        current = candidate(37245, "current", 0.45, name="Gundam Build Divers", russian="Гандам: Сконструированные дайверы")
        kodik = candidate(39674, "kodik", 0.45, name="Gundam vs Hello Kitty", russian="Гандам против Китти")
        chosen, action = audit.choose_candidate([current, kodik])
        self.assertEqual(action, "review")
        self.assertEqual(chosen.id, 37245)

    def test_medium_unanchored_candidate_is_not_applied(self):
        current = candidate(148, "current", 0.4, name="Diamond Daydreams", russian="На север за алмазной пылью")
        search = candidate(1500, "search", 0.7, anchor=False)
        chosen, action = audit.choose_candidate([current, search])
        self.assertEqual(action, "review")
        self.assertEqual(chosen.id, 148)

    def test_fills_missing_id_from_anchored_candidate(self):
        current = candidate(53035, "current", 0.4, name="Onegai! Momojiri Zoku", russian="Пожалуйста, Момодзири Дзоку!")
        correct = candidate(30014, "kodik", 1.0, name="Momokuri", russian="Момокури")
        chosen, action = audit.choose_candidate([current, correct])
        self.assertEqual((chosen.id, action), (30014, "replace"))

    def test_exact_kind_beats_special_with_equal_title(self):
        current = candidate(11483, "current", 1.0, kind="special", name="Redline Pilot")
        correct = candidate(6675, "kodik", 1.0, kind="movie", name="Redline")
        chosen, action = audit.choose_candidate([current, correct])
        self.assertEqual((chosen.id, action), (6675, "replace"))

    def test_exact_title_beats_near_match(self):
        current = candidate(4382, "current", 0.93, name="Suzumiya Haruhi no Yuuutsu (2009)")
        correct = candidate(5118, "kodik", 1.0, name="Suzumiya Haruhi-chan no Yuuutsu")
        chosen, action = audit.choose_candidate([current, correct])
        self.assertEqual((chosen.id, action), (5118, "replace"))

    def test_spinoff_marker_is_not_applied(self):
        self.assertTrue(audit.spinoff_mismatch(
            {"title_en": "My-Hime"},
            {"name": "Mai-HiME Specials", "english": ["Mai-Hime Specials"]},
        ))
        current = candidate(98, "current", 0.5, name="Mai-HiME")
        special = candidate(673, "search", 1.0, kind="special", name="Mai-HiME Specials")
        chosen, action = audit.choose_candidate([current, special])
        self.assertEqual(action, "review")
        self.assertEqual(chosen.id, 98)

    def test_search_hit_requires_exact_year_and_kind(self):
        search = candidate(59008, "search", 0.99, year_diff=1, kind="ona", name="Sonic & Friends")
        chosen, action = audit.choose_candidate([search])
        self.assertEqual(action, "review")
        self.assertIsNone(chosen)

    def test_search_hit_without_year_is_not_applied(self):
        current = candidate(58913, "current", 1.0, name="Hikaru ga Shinda Natsu")
        search = candidate(62584, "search", 0.99, year_diff=None, anchor=False, name="Hikaru ga Shinda Natsu")
        chosen, action = audit.choose_candidate([current, search])
        self.assertEqual(action, "review")
        self.assertEqual(chosen.id, 58913)

    def test_part_number_conflict_is_not_valid(self):
        self.assertTrue(audit.part_conflict(
            {"title_en": "The Seven Deadly Sins: Grudge of Edinburgh Part 1"},
            {"name": "Nanatsu no Taizai: Ensa no Edinburgh Part 2"},
        ))
        self.assertFalse(audit.part_conflict(
            {"title_en": "The Seven Deadly Sins: Grudge of Edinburgh Part 1"},
            {"name": "Nanatsu no Taizai: Ensa no Edinburgh Part 1"},
        ))

    def test_official_only_ignores_kodik_and_mapping_candidates(self):
        row_value = row(mapped_mal_ids=[999])
        kodik_record = {"shiki": "888", "kp": "597442", "imdb": "tt1483797"}
        sources = audit.candidate_sources(
            row_value,
            {"597442": [kodik_record]},
            {"tt1483797": [kodik_record]},
            official_only=True,
        )
        labels = set().union(*sources.values())
        self.assertNotIn("kodik", labels)
        self.assertNotIn("mapping", labels)
        self.assertIn("current", labels)
        self.assertIn("mal", labels)

    def test_sql_rotates_and_marks_checked(self):
        sql = " ".join(audit.TARGETS_SQL.split())
        self.assertIn("anime_id_checked_at IS NULL", sql)
        self.assertIn("anime_id_checked_at < NOW()", sql)
        self.assertIn("ORDER BY i.anime_id_checked_at ASC NULLS FIRST", sql)
        update = " ".join(audit.UPDATE_SQL.split())
        self.assertIn("anime_id_checked_at=NOW()", update)
        self.assertIn("shikimori_id=$2", update)
        keep = " ".join(audit.KEEP_SQL.split())
        self.assertIn("myanimelist_id=COALESCE($2, myanimelist_id)", keep)
        self.assertIn("shikimori_status=CASE WHEN shikimori_id IS NOT NULL THEN 'done'", keep)
        self.assertIn("myanimelist_status=CASE WHEN COALESCE($2, myanimelist_id) IS NOT NULL THEN 'done'", keep)


if __name__ == "__main__":
    unittest.main()
