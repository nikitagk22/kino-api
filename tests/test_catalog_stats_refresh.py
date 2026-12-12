"""Tests for the catalog stats refresh worker."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.modules.setdefault("asyncpg", types.ModuleType("asyncpg"))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stats = _load("catalog_stats_refresh_test", "scripts/catalog_stats_refresh.py")


class FakePool:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, sql: str) -> dict[str, int]:
        return {"movies": 100, "shows": 20, "seasons": 30, "episodes": 40, "people": 50, "markers": 60}

    async def execute(self, sql: str, *values: Any) -> None:
        self.executed.append((sql, values))


class CatalogStatsTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_writes_exact_counts(self):
        pool = FakePool()
        values = await stats.refresh(pool)
        self.assertEqual(values, {"movies": 100, "shows": 20, "seasons": 30, "episodes": 40, "people": 50, "markers": 60})
        self.assertEqual(pool.executed[0][1], (100, 20, 30, 40, 50, 60))

    def test_sql_uses_the_same_tables_as_the_api(self):
        sql = " ".join(stats.STATS_SQL.split())
        for table in ("titles", "seasons", "episodes", "cast_crew", "skip_timestamps"):
            self.assertIn(table, sql)
        upsert = " ".join(stats.UPSERT_SQL.split())
        self.assertIn("ON CONFLICT (id) DO UPDATE", upsert)
        self.assertIn("updated_at=NOW()", upsert)


if __name__ == "__main__":
    unittest.main()
