"""Test-only env bootstrap.

Production workers require every setting from the process environment.  The
unit tests use the documented example values so they can import modules
without a production `.env`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _path in (_ROOT, _ROOT / "scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

_EXAMPLE = _ROOT / ".env.example"
if _EXAMPLE.exists():
    for raw in _EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())
