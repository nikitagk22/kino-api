"""Shared text cleaning for provider descriptions.

Kinopoisk returns HTML entities and occasional tags.  Both the description
worker and the audit worker write the same fields, so they must clean values
identically; otherwise a row processed by the audit would skip the description
worker with raw markup left in the database.
"""

from __future__ import annotations

import html
import re
from typing import Any, Optional

CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
TAG_RE = re.compile(r"<[^>]+>")


def has_cyrillic(value: Optional[str]) -> bool:
    return bool(value and CYRILLIC_RE.search(value))


def clean_text(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value
    # Kinopoisk sometimes returns already escaped entities; unescape twice
    # so titles like &amp;quot; do not leak into the database.
    for _ in range(2):
        text = html.unescape(text)
    text = TAG_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def russian_text(value: Any) -> Optional[str]:
    text = clean_text(value)
    return text if has_cyrillic(text) else None
