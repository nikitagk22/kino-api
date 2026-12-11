"""Tests for sharing title.akas between the resolver and dataset worker."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import time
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


worker = _load("imdb_dataset_worker_shared_test", "scripts/imdb_dataset_worker.py")
resolver = _load("resolve_imdb_ids_shared_test", "scripts/resolve_imdb_ids.py")


class SharedAkasTests(unittest.TestCase):
    def test_worker_reuses_a_fresh_shared_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "title.akas.tsv.gz"
            path.write_bytes(b"x" * 100)
            spec = worker.DatasetSpec(path.name, (), 50, 1)
            info = worker.cached_download(spec, Path(directory), 26)
            self.assertIsNotNone(info)
            self.assertTrue(info.reused)
            self.assertEqual(info.bytes, 100)
            self.assertEqual(info.path, path)

    def test_worker_ignores_a_stale_or_truncated_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "title.akas.tsv.gz"
            path.write_bytes(b"x" * 100)
            spec = worker.DatasetSpec(path.name, (), 50, 1)
            stale = time.time() - 27 * 3600
            os.utime(path, (stale, stale))
            self.assertIsNone(worker.cached_download(spec, Path(directory), 26))
            self.assertIsNone(worker.cached_download(
                worker.DatasetSpec(path.name, (), 500, 1), Path(directory), 26,
            ))

    def test_cleanup_keeps_akas_but_removes_other_datasets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = {}
            for key, name in (
                ("ratings", "title.ratings.tsv.gz"),
                ("episodes", "title.episode.tsv.gz"),
                ("akas", "title.akas.tsv.gz"),
            ):
                path = root / name
                path.write_bytes(b"x")
                downloads[key] = worker.DownloadInfo(name, path, 1, "", 0.0)
            worker.cleanup_downloads(downloads, keep_files=False, keep_akas=True)
            self.assertFalse((root / "title.ratings.tsv.gz").exists())
            self.assertFalse((root / "title.episode.tsv.gz").exists())
            self.assertTrue((root / "title.akas.tsv.gz").exists())

    def test_cleanup_can_remove_akas_when_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "title.akas.tsv.gz"
            path.write_bytes(b"x")
            downloads = {"akas": worker.DownloadInfo(path.name, path, 1, "", 0.0)}
            worker.cleanup_downloads(downloads, keep_files=False, keep_akas=False)
            self.assertFalse(path.exists())

    def test_resolver_uses_the_same_freshness_rule(self):
        self.assertIs(resolver.dataset_is_fresh, worker.dataset_is_fresh)


if __name__ == "__main__":
    unittest.main()
