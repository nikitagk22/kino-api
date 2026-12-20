"""Shared runtime helpers for Python background workers.

The helpers here keep scheduling, local run dates, graceful shutdown and
configuration parsing consistent across the worker scripts.  They are
dependency-free so they can be unit tested without asyncpg/aiohttp.
"""

from __future__ import annotations

import os
from typing import Any


def positive_limit(value: Any, default: int) -> int:
    """Parse a positive limit; zero/negative/invalid values mean the default.

    ``config/kino.example.yml`` used to pass ``limit: 0`` for several workers
    which the scripts then clamped to ``max(1, 0) == 1``.  Treating non-positive
    limits as "use the built-in default" keeps the documented defaults intact.
    """

    fallback = max(1, int(default))
    try:
        parsed = int(str(value).strip()) if value is not None else fallback
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def env_limit(name: str, default: int) -> int:
    return positive_limit(os.environ.get(name), default)


def optional_env_limit(name: str, default: int) -> int:
    """Limit where zero is a meaningful "unlimited" value (audit rotation)."""

    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return max(0, int(default))
    try:
        return max(0, int(str(raw).strip()))
    except (TypeError, ValueError):
        return max(0, int(default))
