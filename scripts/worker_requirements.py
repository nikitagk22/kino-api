"""Single source of truth for worker configuration requirements.

Both the supervisor gate (``kino_config.worker_state``) and standalone worker
entry points (for example ``daily_updater.validate_configuration``) read the
same job contract from here so optional providers cannot drift between them.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

PROVIDER_KEY_ENV: dict[str, tuple[str, ...]] = {
    "tmdb": ("TMDB_API_KEY",),
    "kinopoisk": ("KP_API_KEY", "KP_API_KEYS"),
    "omdb": ("OMDB_API_KEY",),
    "alloha": ("APBUGALL_TOKEN",),
    "introdb": ("INTRODB_API_KEYS",),
}


def is_real_value(value: Any) -> bool:
    text = str(value).strip() if value is not None else ""
    if not text:
        return False
    lowered = text.lower()
    if "replace-with" in lowered or "change-me" in lowered or lowered.startswith("your_"):
        return False
    return True


def missing_provider_requirement(
    provider: str,
    value_for: Callable[[str], Any],
) -> str | None:
    key_names = PROVIDER_KEY_ENV.get(provider, ())
    if not key_names:
        return None
    if any(is_real_value(value_for(key)) for key in key_names):
        return None
    return f"{provider} key ({' / '.join(key_names)})"


def missing_required_env(job: Mapping[str, Any], value_for: Callable[[str], Any]) -> list[str]:
    missing: list[str] = []
    for name in job.get("required_env") or ():
        name = str(name)
        if not is_real_value(value_for(name)):
            missing.append(f"env {name}")
    return missing
