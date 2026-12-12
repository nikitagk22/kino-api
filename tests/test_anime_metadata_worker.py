"""Tests for the dedicated anime id + rating worker."""

from __future__ import annotations

import argparse
import asyncio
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


worker = _load("anime_metadata_worker_test", "scripts/anime_metadata_worker.py")


def namespace(**overrides):
    value = {
        "id_batch": 200,
        "rating_batch": 500,
        "dry_run": False,
        "ids": "",
    }
    value.update(overrides)
    return argparse.Namespace(**value)


class ArgumentTests(unittest.TestCase):
    def test_id_batch_is_official_only(self):
        args = worker.id_args(namespace())
        self.assertEqual(args.limit, 200)
        self.assertTrue(args.official_only)
        self.assertTrue(args.apply)
        self.assertFalse(args.thorough)
        self.assertEqual(args.kodik_json, "")

    def test_dry_run_disables_writes(self):
        args = worker.id_args(namespace(dry_run=True))
        self.assertFalse(args.apply)
        rating = worker.rating_args(namespace(dry_run=True))
        self.assertTrue(rating.dry_run)

    def test_rating_batch_uses_its_own_limit(self):
        rating = worker.rating_args(namespace(rating_batch=777))
        self.assertEqual(rating.limit, 777)
        self.assertFalse(rating.dry_run)


class CycleTests(unittest.TestCase):
    def test_cycle_runs_id_audit_then_ratings(self):
        calls = []

        async def fake_id(args):
            calls.append(("id", args.limit, args.official_only, args.apply))
            return 0

        async def fake_rating(args):
            calls.append(("rating", args.limit, args.dry_run))
            return 0

        original_id = worker.anime_id_audit.run
        original_rating = worker.anime_ratings_refresh.run
        worker.anime_id_audit.run = fake_id
        worker.anime_ratings_refresh.run = fake_rating
        try:
            asyncio.run(worker.cycle(namespace()))
        finally:
            worker.anime_id_audit.run = original_id
            worker.anime_ratings_refresh.run = original_rating

        self.assertEqual(calls, [
            ("id", 200, True, True),
            ("rating", 500, False),
        ])


class SourceGuardTests(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "scripts/anime_metadata_worker.py").read_text(encoding="utf-8")

    def test_worker_uses_an_advisory_lock(self):
        self.assertIn("pg_try_advisory_lock(hashtext($1))", self.source)
        self.assertIn("pg_advisory_unlock(hashtext($1))", self.source)
        self.assertIn("anime-metadata-worker", self.source)

    def test_worker_never_passes_kodik(self):
        self.assertIn('kodik_json=""', self.source)
        self.assertIn("official_only=True", self.source)


if __name__ == "__main__":
    unittest.main()
