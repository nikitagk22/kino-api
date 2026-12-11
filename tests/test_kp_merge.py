"""Unit tests for the KP duplicate merge logic.

The production script imports asyncpg at module level; stub it so the pure
decision helpers and the SQL guards can be tested without a database.
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


merge = _load("merge_kp_duplicates_test", "scripts/merge_kp_duplicates.py")


def _positive(**overrides: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "id": 5047301, "media_type": "tv", "title_ru": "Красный 5",
        "title_en": "Red 5", "original_title": "Красный 5", "year": 2024,
        "kp_id": None, "kp_status": "pending",
        "mapping_status": "conflict", "mapping_conflict": "duplicate_kp",
    }
    row.update(overrides)
    return row


def _negative(**overrides: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "id": -5047301, "media_type": "tv", "title_ru": "Красный 5",
        "title_en": "Red 5", "original_title": "Красный 5", "year": 2024,
        "kp_id": 5047301, "kp_status": "done",
        "mapping_status": "verified", "mapping_conflict": None,
    }
    row.update(overrides)
    return row


class FakeAcquire:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn

    async def __aenter__(self) -> "FakeConn":
        return self.conn

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False


class FakeTransaction:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn

    async def __aenter__(self) -> "FakeTransaction":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        self.conn.rolled_back = exc_type is not None
        return False


class FakeConn:
    def __init__(self, statuses: List[str] | None = None) -> None:
        self.calls: List[Tuple[str, Tuple[Any, ...]]] = []
        self.statuses = list(statuses or [])
        self.rolled_back = False

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self)

    async def execute(self, query: str, *args: Any) -> str:
        self.calls.append((query, args))
        return self.statuses.pop(0) if self.statuses else "UPDATE 1"


class FakePool:
    def __init__(self, statuses: List[str] | None = None) -> None:
        self.conn = FakeConn(statuses)
        self.acquired = 0

    def acquire(self) -> FakeAcquire:
        self.acquired += 1
        return FakeAcquire(self.conn)


class MergeDecisionTests(unittest.TestCase):
    def test_title_set_normalizes_localized_titles(self) -> None:
        self.assertEqual(
            merge.title_set({"title_ru": "Красный 5", "title_en": "Red 5"}),
            {"красный 5", "red 5"},
        )

    def test_compatible_accepts_same_title_type_and_year(self) -> None:
        self.assertTrue(merge.compatible(_positive(), _negative()))

    def test_compatible_rejects_different_media_type(self) -> None:
        self.assertFalse(merge.compatible(_positive(), _negative(media_type="movie")))

    def test_compatible_rejects_year_gap(self) -> None:
        self.assertFalse(merge.compatible(_positive(), _negative(year=2019)))

    def test_compatible_rejects_unrelated_title(self) -> None:
        self.assertFalse(merge.compatible(
            _positive(),
            _negative(title_ru="Другой сериал", title_en="Other", original_title=None),
        ))

    def test_dry_run_reports_would_merge_without_writes(self) -> None:
        pool = FakePool()
        result = asyncio_run(merge.merge_one(pool, _positive(), _negative(), apply=False))
        self.assertEqual(result, "would_merge")
        self.assertEqual(pool.acquired, 0)
        self.assertEqual(pool.conn.calls, [])

    def test_guards_prevent_unsafe_merges(self) -> None:
        cases = [
            (_positive(mapping_conflict=None), _negative(), "positive_not_duplicate_kp"),
            (_positive(kp_id=1), _negative(), "positive_already_has_kp"),
            (_positive(), _negative(kp_id=None), "negative_lost_kp"),
            (_positive(), _negative(title_ru="Другой", title_en="Other", original_title=None), "title_or_year_mismatch"),
        ]
        for positive, negative, expected in cases:
            with self.subTest(expected=expected):
                pool = FakePool()
                result = asyncio_run(merge.merge_one(pool, positive, negative, apply=True))
                self.assertEqual(result, expected)
                self.assertEqual(pool.conn.calls, [])

    def test_lost_negative_does_not_touch_positive(self) -> None:
        pool = FakePool(statuses=["UPDATE 0"])
        result = asyncio_run(merge.merge_one(pool, _positive(), _negative(), apply=True))
        self.assertEqual(result, "negative_lost_kp")
        self.assertEqual(len(pool.conn.calls), 1)

    def test_lost_positive_rolls_back_negative(self) -> None:
        pool = FakePool(statuses=["UPDATE 1", "UPDATE 0"])
        result = asyncio_run(merge.merge_one(pool, _positive(), _negative(), apply=True))
        self.assertEqual(result, "positive_lost_kp")
        self.assertTrue(pool.conn.rolled_back)
        self.assertEqual(len(pool.conn.calls), 2)
        queries = [query for query, _ in pool.conn.calls]
        self.assertFalse(any("api_response_cache" in query for query in queries))

    def test_apply_moves_kp_id_and_clears_both_caches(self) -> None:
        pool = FakePool()
        result = asyncio_run(merge.merge_one(pool, _positive(), _negative(), apply=True))
        self.assertEqual(result, "merged")
        self.assertEqual(pool.acquired, 1)
        queries = [query for query, _ in pool.conn.calls]
        self.assertEqual(len(queries), 4)
        self.assertIn("SET kp_id = NULL", queries[0])
        self.assertIn("WHERE id = $1 AND media_type = $2 AND kp_id = $4", queries[0])
        self.assertIn("SET kp_id = $4", queries[1])
        self.assertIn("p.kp_id IS NULL", queries[1])
        self.assertIn("FROM titles s", queries[1])
        self.assertTrue(all("api_response_cache" in query for query in queries[2:]))
        patterns = [args[0] for query, args in pool.conn.calls if "api_response_cache" in query]
        self.assertEqual(
            patterns,
            ["title:tv:5047301:%", "title:tv:-5047301:%"],
        )


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":
    unittest.main()
