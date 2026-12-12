"""Validation for poster and image URLs written by the daily parsers.

Rules:
* only absolute http(s) URLs with a host and a path are accepted;
* placeholders such as ``no-poster.png`` are rejected;
* empty, whitespace-only and malformed values return ``None``;
* TMDB file paths are accepted only in the ``/name.ext`` form.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Mapping, Optional
from urllib.parse import urlparse

import os
IMAGE_PLACEHOLDER_RE = re.compile(
    r"(no[-_]?poster|placeholder|not[-_]?available|/null(?:\.|/|$)|/undefined(?:\.|/|$))",
    re.IGNORECASE,
)
TMDB_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+\.(?:jpg|jpeg|png|webp)$", re.IGNORECASE)
TMDB_IMAGE_BASE = os.environ["TMDB_IMAGE_BASE"]


def valid_image_url(value: Any) -> Optional[str]:
    """Return a normalized URL, or ``None`` when it must not be stored."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > 2048 or any(char.isspace() for char in text):
        return None
    if IMAGE_PLACEHOLDER_RE.search(text):
        return None
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if not parsed.path or parsed.path == "/":
        return None
    return text


def valid_tmdb_path(value: Any) -> Optional[str]:
    """Return a valid TMDB file path such as ``/abc.jpg``."""
    if value is None:
        return None
    text = str(value).strip()
    if not TMDB_PATH_RE.match(text) or IMAGE_PLACEHOLDER_RE.search(text):
        return None
    return text


def tmdb_image_url(value: Any) -> Optional[str]:
    path = valid_tmdb_path(value)
    return f"{TMDB_IMAGE_BASE}{path}" if path else None


def clean_image_map(values: Mapping[str, Any]) -> Dict[str, str]:
    """Keep only valid, non-placeholder URLs from an image map."""
    cleaned: Dict[str, str] = {}
    for key, value in values.items():
        url = valid_image_url(value)
        if url:
            cleaned[str(key)] = url
    return cleaned
