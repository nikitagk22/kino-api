"""Safety tests for the DB-driven orphan merge candidate query."""

from __future__ import annotations

import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


merge = _load("merge_kp_orphans_test", "scripts/merge_kp_orphans.py")


class OrphanMergeQueryTests(unittest.TestCase):
    def test_query_requires_a_technical_negative_and_empty_positive(self) -> None:
        sql = " ".join(merge.PAIRS_SQL.split())
        self.assertIn("id = -kp_id", sql)
        self.assertIn("kp_id IS NULL AND tmdb_status = 'done'", sql)
        self.assertIn("mapping_conflict NOT LIKE 'kp_invalid:%'", sql)
        self.assertIn("p.year = n.year", sql)
        self.assertNotIn("abs(p.year - n.year)", sql)

    def test_query_is_read_only(self) -> None:
        self.assertFalse(re.search(r"\b(INSERT|UPDATE|DELETE|TRUNCATE|ALTER|DROP)\b", merge.PAIRS_SQL, re.I))

    def test_only_one_positive_is_selected_per_negative(self) -> None:
        sql = " ".join(merge.PAIRS_SQL.split())
        self.assertIn("row_number() OVER", sql)
        self.assertIn("WHERE rn = 1", sql)


if __name__ == "__main__":
    unittest.main()
