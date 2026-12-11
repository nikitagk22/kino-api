"""Source guards for the SkipDB queue policy and provider budget."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SkipDbPolicyTests(unittest.TestCase):
    def test_negative_ttl_is_long_enough_to_drain_pending_rows(self) -> None:
        source = (ROOT / "scripts" / "skip_sync.py").read_text(encoding="utf-8")
        self.assertIn("SKIPDB_NEGATIVE_TTL_DAYS = 14", source)

    def test_pending_rows_are_prioritised_over_negative_rechecks(self) -> None:
        source = (ROOT / "scripts" / "skip_sync.py").read_text(encoding="utf-8")
        self.assertIn("ORDER BY (status='pending') DESC, priority DESC", source)

    def test_skipdb_budget_is_raised_for_the_backlog(self) -> None:
        source = (ROOT / "scripts" / "provider_quota.py").read_text(encoding="utf-8")
        self.assertIn("SKIPDB_API_DAILY_LIMIT = 10_000", source)


if __name__ == "__main__":
    unittest.main()
