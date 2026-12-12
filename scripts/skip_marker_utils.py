"""Shared, dependency-free parsing/validation for TheIntroDB skip segments.

The database stores one canonical interval per segment plus a JSONB `variants`
array. This module is intentionally pure so daily_updater.py, introdb_worker.py
and pg_crawler.py all normalize data the same way.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

SEGMENTS = ("intro", "recap", "credits", "preview")
SEGMENT_FIELDS = {
    "intro": ("intro_start", "intro_end"),
    "recap": ("recap_start", "recap_end"),
    "credits": ("credits_start", "credits_end"),
    "preview": ("preview_start", "preview_end"),
}
SEGMENT_LIMITS = {
    "intro": (5.0, 180.0),
    "recap": (5.0, 480.0),
    "credits": (5.0, 900.0),
    "preview": (5.0, 600.0),
}
OPEN_ENDED = {"credits", "preview"}


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if value == value and value not in (float("inf"), float("-inf")) else None


def validate_segment(
    segment: str,
    start: Optional[float],
    end: Optional[float],
    duration_ms: Optional[int] = None,
) -> Optional[str]:
    if start is None or start < 0:
        return "missing or invalid start"
    if start == 0 and end == 0:
        return "zero-length sentinel"
    if end is not None:
        if end <= start:
            return "end must be after start"
    elif segment not in OPEN_ENDED:
        return "missing end"

    duration_sec = duration_ms / 1000.0 if duration_ms and duration_ms > 0 else None
    effective_end = end
    if effective_end is None and duration_sec is not None and segment in OPEN_ENDED:
        effective_end = duration_sec
    length = None if effective_end is None else effective_end - start
    low, high = SEGMENT_LIMITS[segment]
    if length is not None and (length < low or length > high):
        return f"implausible {segment} length"

    if duration_sec is not None:
        if segment in OPEN_ENDED and start < duration_sec * 0.5:
            return f"{segment} starts in the first half"
        if segment in ("intro", "recap") and start > duration_sec * 0.75:
            return f"{segment} starts too late"
        if segment == "intro" and effective_end is not None and effective_end > duration_sec * 0.5:
            return "intro ends after the middle"
        if effective_end is not None and effective_end > duration_sec + 2:
            return f"{segment} ends after media"
    return None


def _parse_items(segment: str, items: Any) -> List[Dict[str, Any]]:
    if not isinstance(items, list) or not items:
        return []
    parsed: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if "start_ms" not in item:
            continue
        raw_start = item.get("start_ms")
        raw_end = item.get("end_ms")
        if raw_start is None:
            start = 0.0
        else:
            start = _number(raw_start)
            if start is None or start < 0:
                continue
            start /= 1000.0
        if raw_end is None:
            end: Optional[float] = None
        else:
            end = _number(raw_end)
            if end is None or end < 0:
                continue
            end /= 1000.0
        confidence: Optional[float] = None
        raw_confidence = item.get("confidence")
        if isinstance(raw_confidence, (int, float)) and not isinstance(raw_confidence, bool):
            value = float(raw_confidence)
            if math.isfinite(value):
                confidence = value
        if confidence is None:
            raw_submissions = item.get("submission_count")
            if isinstance(raw_submissions, (int, float)) and not isinstance(raw_submissions, bool) and raw_submissions > 0:
                confidence = min(1.0, float(raw_submissions) / 3.0)
        parsed.append({"segment": segment, "start": start, "end": end, "confidence": confidence})
    return parsed


def build_introdb_markers(
    payload: Any,
    duration_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Returns markers, variants, no_* flags and a provider status."""
    markers = {field: None for fields in SEGMENT_FIELDS.values() for field in fields}
    variants: List[Dict[str, Any]] = []
    flags = {
        "no_intro": False,
        "no_recap": False,
        "no_credits": False,
        "no_preview": False,
    }
    saw_data = False

    if not isinstance(payload, dict):
        return {
            "status": "not_found",
            "markers": markers,
            "variants": variants,
            "flags": flags,
        }

    raw_group_duration = payload.get("group_duration_ms")
    group_duration_ms = (
        int(raw_group_duration)
        if isinstance(raw_group_duration, (int, float)) and not isinstance(raw_group_duration, bool) and raw_group_duration > 0
        else None
    )
    effective_duration_ms = duration_ms if duration_ms and duration_ms > 0 else group_duration_ms

    for segment in SEGMENTS:
        items = _parse_items(segment, payload.get(segment))
        if not items:
            continue
        saw_data = True
        for item in items:
            start = item["start"]
            end = item["end"]
            rejected = validate_segment(segment, start, end, effective_duration_ms)
            if start == 0 and end == 0:
                flags[f"no_{segment}"] = True
            variants.append({
                "segment": segment,
                "start": start,
                "end": end,
                "source": "theintrodb",
                "durationMs": effective_duration_ms,
                "confidence": item.get("confidence"),
                "rejected": rejected,
                "selected": False,
            })

    for segment in SEGMENTS:
        candidates = [
            variant for variant in variants
            if variant["segment"] == segment and not variant["rejected"]
        ]
        if not candidates:
            continue
        # Intro/recap: first plausible interval. Credits/preview: the latest
        # plausible interval, which is normally the real end-credit block.
        chosen = max(candidates, key=lambda item: item["start"]) if segment in OPEN_ENDED else min(candidates, key=lambda item: item["start"])
        chosen["selected"] = True
        start_field, end_field = SEGMENT_FIELDS[segment]
        markers[start_field] = chosen["start"]
        markers[end_field] = chosen["end"]

    has_marker = any(
        markers[start_field] is not None
        and (markers[end_field] is not None or segment in OPEN_ENDED)
        for segment in SEGMENTS
        for start_field, end_field in [SEGMENT_FIELDS[segment]]
    )
    return {
        "status": "done" if saw_data else "not_found",
        "markers": markers if has_marker else None,
        "variants": variants,
        "flags": flags,
        "group_duration_ms": group_duration_ms,
    }


def markers_for_sql(result: Dict[str, Any]) -> Tuple[Optional[float], ...]:
    """Flattens parse result into the eight SQL marker fields."""
    markers = result.get("markers") or {}
    return tuple(markers.get(field) for fields in SEGMENT_FIELDS.values() for field in fields)
