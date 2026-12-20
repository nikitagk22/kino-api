from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

from scripts import worker_gate
from scripts.worker_jobs import JOBS


class WorkerGateTests(unittest.TestCase):
    def test_build_command_uses_manifest(self) -> None:
        job = JOBS["kp-audit-worker"]
        command = worker_gate.build_command(job)
        self.assertEqual(command[0], sys.executable)
        self.assertTrue(command[1].endswith("scripts/kp_audit_worker.py"))
        self.assertEqual(command[2:], ["--daemon"])

    def test_build_command_passthrough(self) -> None:
        command = worker_gate.build_command(JOBS["kp-audit-worker"], ["--once", "--limit", "5"])
        self.assertEqual(command[2:], ["--once", "--limit", "5"])

    def test_build_child_env_disables_double_config_load(self) -> None:
        job = JOBS["kp-audit-worker"]
        state = {"env": {"KP_AUDIT_LIMIT": "5"}}
        with patch.dict(os.environ, {"KP_AUDIT_LIMIT": "100"}, clear=False):
            env = worker_gate.build_child_env(job, state)
        self.assertEqual(env["KP_AUDIT_LIMIT"], "5")
        self.assertEqual(env["KINO_CONFIG_DISABLE"], "1")

    def test_imdb_dataset_command_respects_env_title_ratings_option(self) -> None:
        job = JOBS["imdb-dataset-worker"]
        command = worker_gate.build_command(job)
        self.assertEqual(command[2:], ["--daemon"])
        self.assertNotIn("--title-ratings", command)
        self.assertEqual(
            job["options"].get("title_ratings"),
            "IMDB_DATASET_TITLE_RATINGS_ENABLED",
        )

    def test_manifest_names_are_consistent(self) -> None:
        for name, job in JOBS.items():
            self.assertEqual(job["name"], name)
            self.assertIn("requires", job)


if __name__ == "__main__":
    unittest.main()
