#!/usr/bin/env python3
"""Keep the durable Kinopoisk collection pages current.

The API stores every successful collection response in ``kp_collections`` and
serves that stored copy when Kinopoisk is unavailable. This worker walks all
pages of the five documented collections through the API, so the stored copy
stays fresh even when nobody requests a page.

Usage:
    python3 scripts/kp_collections_sync.py
    python3 scripts/kp_collections_sync.py --aliases top250-movies --max-pages 1
    python3 scripts/kp_collections_sync.py --daemon
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from imdb_dataset import next_run_at  # noqa: E402

ALIASES = ("top250-movies", "top250-tv", "popular-movies", "popular-tv", "popular")
DEFAULT_BASE_URL = os.environ["API_BASE_URL"]


def collection_url(base_url: str, alias: str, page: int, refresh: bool = False) -> str:
    suffix = "&refresh=true" if refresh else ""
    return f"{base_url.rstrip('/')}/api/v1/collections/{alias}?page={page}{suffix}"


def page_info(payload: Any) -> Tuple[Optional[int], int, bool]:
    """Return (totalPages, item count, stale) for an API collection response."""
    if not isinstance(payload, dict):
        return None, 0, True
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), list) else []
    total_pages = meta.get("totalPages")
    if not isinstance(total_pages, int) or total_pages < 1:
        total_pages = None
    return total_pages, len(data), bool(meta.get("stale"))


def pages_to_fetch(total_pages: int, max_pages: int) -> List[int]:
    if max_pages < 1:
        return []
    return list(range(1, min(max(total_pages, 1), max_pages) + 1))


def api_key_from_env() -> str:
    raw = os.environ.get("API_KEYS", "")
    for value in raw.split(","):
        value = value.strip()
        if value:
            return value
    return ""


async def fetch_page(
    session: aiohttp.ClientSession,
    args: argparse.Namespace,
    api_key: str,
    alias: str,
    page: int,
) -> Tuple[int, Any, Optional[str]]:
    url = collection_url(args.base_url, alias, page, refresh=True)
    try:
        async with session.get(
            url,
            headers={"X-API-Key": api_key, "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=args.timeout),
        ) as response:
            text = await response.text()
            payload = json.loads(text) if text else None
            return response.status, payload, None
    except Exception as error:  # noqa: BLE001 - report the page, keep going
        return 0, None, repr(error)


async def fetch_page_with_retries(
    session: aiohttp.ClientSession,
    args: argparse.Namespace,
    api_key: str,
    alias: str,
    page: int,
) -> Tuple[int, Any, Optional[str]]:
    status, payload, error = 0, None, None
    for attempt in range(max(0, args.retries) + 1):
        status, payload, error = await fetch_page(session, args, api_key, alias, page)
        if status == 200 and payload is not None:
            return status, payload, None
        if attempt < args.retries:
            await asyncio.sleep(min(8.0, 2.0 ** attempt))
    return status, payload, error or f"HTTP {status}"


async def sync_alias(
    session: aiohttp.ClientSession,
    args: argparse.Namespace,
    api_key: str,
    alias: str,
) -> Dict[str, Any]:
    report: Dict[str, Any] = {
        "alias": alias,
        "pages": 0,
        "items": 0,
        "errors": 0,
        "reason": None,
    }
    status, payload, error = await fetch_page_with_retries(session, args, api_key, alias, 1)
    if status != 200 or payload is None:
        report.update(errors=1, reason=error or f"HTTP {status}")
        return report
    total_pages, count, stale = page_info(payload)
    if stale:
        report.update(errors=1, reason="upstream unavailable: stale response")
        return report
    if total_pages is None:
        total_pages = 1
    pages = pages_to_fetch(total_pages, args.max_pages)
    report.update(pages=1, items=count)
    for page in pages[1:]:
        await asyncio.sleep(1.0 / max(0.1, args.rps))
        status, payload, error = await fetch_page_with_retries(session, args, api_key, alias, page)
        if status != 200 or payload is None:
            report.update(errors=report["errors"] + 1, reason=error or f"HTTP {status}")
            break
        _, count, stale = page_info(payload)
        if stale:
            report.update(errors=report["errors"] + 1, reason="upstream unavailable: stale response")
            break
        report["pages"] += 1
        report["items"] += count
    return report


async def run(args: argparse.Namespace) -> int:
    api_key = args.api_key or api_key_from_env()
    if not api_key:
        print("collections sync: API_KEYS is empty; cannot call the API", file=sys.stderr, flush=True)
        return 1
    aliases = [value.strip() for value in args.aliases.split(",") if value.strip()]
    unknown = [value for value in aliases if value not in ALIASES]
    if unknown:
        print(f"collections sync: unknown aliases {', '.join(unknown)}", file=sys.stderr, flush=True)
        return 1
    if args.dry_run:
        for alias in aliases:
            print(collection_url(args.base_url, alias, 1), flush=True)
        return 0

    reports: List[Dict[str, Any]] = []
    async with aiohttp.ClientSession() as session:
        for alias in aliases:
            report = await sync_alias(session, args, api_key, alias)
            reports.append(report)
            detail = f" ({report['reason']})" if report.get("reason") else ""
            print(
                f"collection={report['alias']} pages={report['pages']} "
                f"items={report['items']} errors={report['errors']}{detail}",
                flush=True,
            )
    errors = sum(report["errors"] for report in reports)
    print(
        f"result: collections={len(reports)} pages={sum(r['pages'] for r in reports)} "
        f"items={sum(r['items'] for r in reports)} errors={errors}",
        flush=True,
    )
    return 1 if errors else 0


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), args.run_at, args.timezone)
        print(
            f"next collections sync: {next_at.isoformat()} "
            f"({args.run_at} {args.timezone})",
            flush=True,
        )
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"collections sync failed: {error!r}", flush=True)


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh durable Kinopoisk collection pages")
    parser.add_argument(
        "--base-url",
        default=os.environ["API_BASE_URL"],
        help="API base URL (default: %(default)s)",
    )
    parser.add_argument("--api-key", default="", help="API key; defaults to the first API_KEYS value")
    parser.add_argument(
        "--aliases",
        default=",".join(ALIASES),
        help="comma-separated collection aliases (default: all five)",
    )
    parser.add_argument("--max-pages", type=positive_int, default=50)
    parser.add_argument("--rps", type=positive_float, default=float(os.environ["KP_COLLECTIONS_RPS"]))
    parser.add_argument("--timeout", type=positive_float, default=float(os.environ["KP_COLLECTIONS_TIMEOUT"]))
    parser.add_argument("--retries", type=int, default=int(os.environ["KP_COLLECTIONS_RETRIES"]))
    parser.add_argument("--run-at", default=os.environ["KP_COLLECTIONS_RUN_AT"])
    parser.add_argument("--timezone", default=os.environ["KP_COLLECTIONS_TIMEZONE"])
    parser.add_argument("--daemon", action="store_true", help="run daily at --run-at")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    sys.exit(asyncio.run(daemon(args) if args.daemon else run(args)))


if __name__ == "__main__":
    main()
