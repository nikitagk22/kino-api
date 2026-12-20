"""Shared api_response_cache invalidation helpers for Python workers.

The API caches title payloads (including ``include=...`` variants), credits,
TV seasons/episodes and person filmography in one PostgreSQL table.  Every
worker that mutates one of those domains must delete the matching keys,
otherwise a stale payload can survive for the whole one-hour TTL.
"""

from __future__ import annotations

from typing import Iterable, Optional


def title_cache_patterns(
    media_type: str,
    tmdb_id: int,
    *,
    credits: bool = False,
    tv: bool = False,
    person_ids: Optional[Iterable[int]] = None,
) -> list[str]:
    """Return the LIKE patterns that cover every cache key for one title."""

    patterns = [
        f"title:{media_type}:{tmdb_id}:%",
        f"similar:v2:{media_type}:{tmdb_id}:%",
        f"recommendations:v2:{media_type}:{tmdb_id}:%",
    ]
    if credits:
        patterns.append(f"credits:{media_type}:{tmdb_id}")
    if tv:
        patterns.extend(
            [
                f"tv:seasons:{tmdb_id}",
                f"tv:episodes:{tmdb_id}:%",
            ]
        )
    if person_ids:
        for person_id in person_ids:
            if person_id is None:
                continue
            try:
                value = int(person_id)
            except (TypeError, ValueError):
                continue
            if value <= 0:
                continue
            patterns.append(f"person:filmography:{value}:%")
    # Keep the order stable and drop duplicates.
    return list(dict.fromkeys(patterns))


async def invalidate_title_caches(
    conn,
    media_type: str,
    tmdb_id: int,
    *,
    credits: bool = False,
    tv: bool = False,
    person_ids: Optional[Iterable[int]] = None,
) -> None:
    """Delete all cache keys derived from one title.

    ``conn`` may be an asyncpg connection or pool; both expose ``execute``.
    """

    patterns = title_cache_patterns(
        media_type,
        tmdb_id,
        credits=credits,
        tv=tv,
        person_ids=person_ids,
    )
    if not patterns:
        return
    await conn.execute(
        "DELETE FROM api_response_cache WHERE cache_key LIKE ANY($1::text[])",
        patterns,
    )


def title_cache_patterns_many(
    titles: Iterable[tuple[str, int]],
    *,
    credits: bool = False,
    tv: bool = False,
) -> list[str]:
    """Merge cache patterns for many ``(media_type, tmdb_id)`` titles."""

    patterns: list[str] = []
    for media_type, tmdb_id in titles:
        patterns.extend(
            title_cache_patterns(
                str(media_type),
                int(tmdb_id),
                credits=credits,
                tv=tv,
            )
        )
    return list(dict.fromkeys(patterns))


async def invalidate_title_caches_many(
    conn,
    titles: Iterable[tuple[str, int]],
    *,
    credits: bool = False,
    tv: bool = False,
) -> None:
    """Delete cache keys for several titles in one SQL statement."""

    patterns = title_cache_patterns_many(titles, credits=credits, tv=tv)
    if not patterns:
        return
    await conn.execute(
        "DELETE FROM api_response_cache WHERE cache_key LIKE ANY($1::text[])",
        patterns,
    )
