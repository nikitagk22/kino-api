"""Helpers for reading provider API keys from the environment.

Providers may be configured with a single key env var (for example
``KP_API_KEY``) or a comma/space separated list (``KP_API_KEYS``).  The worker
gate accepts either form, so every worker must accept either form as well.
"""

from __future__ import annotations

import os
import re
from typing import Mapping, Optional, Sequence


def split_keys(*values: object) -> list[str]:
    keys: list[str] = []
    for value in values:
        if value is None:
            continue
        for part in re.split(r"[,;\s]+", str(value)):
            part = part.strip()
            if part and part not in keys:
                keys.append(part)
    return keys


def kp_api_keys(env: Optional[Mapping[str, str]] = None) -> list[str]:
    source = os.environ if env is None else env
    return split_keys(source.get("KP_API_KEYS"), source.get("KP_API_KEY"))


def kp_api_key(env: Optional[Mapping[str, str]] = None) -> str:
    keys = kp_api_keys(env)
    return keys[0] if keys else ""


def first_env_key(*names: str, env: Optional[Mapping[str, str]] = None) -> str:
    source = os.environ if env is None else env
    for name in names:
        keys = split_keys(source.get(name))
        if keys:
            return keys[0]
    return ""
