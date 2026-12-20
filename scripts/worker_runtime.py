"""Shared runtime helpers for Python background workers.

The helpers here keep scheduling, local run dates, graceful shutdown and
configuration parsing consistent across the worker scripts.  They are
dependency-free so they can be unit tested without asyncpg/aiohttp.
"""

from __future__ import annotations

import asyncio
import os
import signal
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable, Iterable, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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


def parse_run_times(value: str) -> list[tuple[int, int]]:
    """Parse ``"06:00,18:00"`` into a list of ``(hour, minute)``."""

    times: list[tuple[int, int]] = []
    for part in str(value).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            hour, minute = (int(item) for item in part.split(":", 1))
        except ValueError as error:
            raise ValueError(f"invalid run time {part!r}; expected HH:MM") from error
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"invalid run time {part!r}; expected HH:MM")
        times.append((hour, minute))
    if not times:
        raise ValueError("schedule must contain at least one HH:MM value")
    return times


def _zone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"unknown timezone {timezone_name!r}") from error


def local_now(timezone_name: str, now: datetime | None = None) -> datetime:
    current = datetime.now(timezone.utc) if now is None else now
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(_zone(timezone_name))


def local_run_date(timezone_name: str, now: datetime | None = None) -> date:
    """Return the calendar date in the schedule's local timezone."""

    return local_now(timezone_name, now).date()


def _normalize_times(times: str | Iterable[Any]) -> list[tuple[int, int]]:
    if isinstance(times, str):
        return parse_run_times(times)
    result: list[tuple[int, int]] = []
    for item in times:
        if isinstance(item, str):
            result.extend(parse_run_times(item))
        else:
            hour, minute = int(item[0]), int(item[1])
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError(f"invalid run time {(hour, minute)!r}")
            result.append((hour, minute))
    if not result:
        raise ValueError("schedule must contain at least one HH:MM value")
    return result


def latest_scheduled_slot(
    now: datetime,
    times: str | Iterable[Any],
    timezone_name: str,
    *,
    weekday: int | None = None,
) -> datetime | None:
    """Return the latest scheduled local slot today, if it has already passed."""

    local = local_now(timezone_name, now)
    if weekday is not None and local.weekday() != int(weekday):
        return None
    slots = []
    for hour, minute in _normalize_times(times):
        candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= local:
            slots.append(candidate)
    return max(slots) if slots else None


def scheduled_slot_today(
    now: datetime,
    run_at: str,
    timezone_name: str,
    *,
    weekday: int | None = None,
) -> datetime | None:
    """Return today's scheduled local datetime even if it is still ahead."""

    local = local_now(timezone_name, now)
    if weekday is not None and local.weekday() != int(weekday):
        return None
    hour, minute = parse_run_times(run_at)[0]
    return local.replace(hour=hour, minute=minute, second=0, microsecond=0)


def catch_up_due(
    now: datetime,
    times: str | Iterable[Any],
    timezone_name: str,
    last_success_at: datetime | date | None = None,
    *,
    weekday: int | None = None,
) -> bool:
    """True when today's schedule passed and there was no successful run since.

    ``last_success_at`` accepts a timezone-aware datetime (preferred) or a
    plain local date for older callers.  ``None`` means there is no known
    successful run, so a daemon restarted after its scheduled time runs once
    immediately instead of skipping until tomorrow.
    """

    slot = latest_scheduled_slot(now, times, timezone_name, weekday=weekday)
    if slot is None:
        return False
    if last_success_at is None:
        return True
    if isinstance(last_success_at, datetime):
        last = last_success_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        return last.astimezone(slot.tzinfo) < slot
    return last_success_at != slot.date()


def install_stop_handlers() -> asyncio.Event:
    """Create an asyncio event set by SIGTERM/SIGINT."""

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _set_stop(*_args: Any) -> None:
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _set_stop)
        except (NotImplementedError, RuntimeError):
            try:
                signal.signal(sig, lambda *_a, **_k: loop.call_soon_threadsafe(stop.set))
            except ValueError:
                pass
    return stop


async def sleep_or_stop(seconds: float, stop_event: asyncio.Event) -> bool:
    """Sleep up to ``seconds``; return True if shutdown was requested."""

    if stop_event.is_set():
        return True
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=max(0.0, float(seconds)))
        return True
    except asyncio.TimeoutError:
        return stop_event.is_set()


async def await_with_stop(coro: Awaitable[Any], stop_event: asyncio.Event) -> Any:
    """Await ``coro``; cancel it when ``stop_event`` is set.

    Returns the coroutine result, or ``None`` when the task was cancelled due
    to shutdown.
    """

    task = asyncio.create_task(coro)
    stop_waiter = asyncio.create_task(stop_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {task, stop_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if task in done:
            return task.result()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return None
    finally:
        if not stop_waiter.done():
            stop_waiter.cancel()
            try:
                await stop_waiter
            except asyncio.CancelledError:
                pass


async def fetch_last_successful_run_at(conn: Any, job_name: str) -> datetime | None:
    """Latest successful finish time recorded for a job."""

    return await conn.fetchval(
        """SELECT finished_at FROM scheduled_job_runs
           WHERE job_name = $1 AND status = 'succeeded'
           ORDER BY finished_at DESC NULLS LAST
           LIMIT 1""",
        job_name,
    )


async def mark_stale_running_failed(
    conn: Any,
    job_name: str,
    error_message: str = "interrupted; stale running state cleared at startup",
) -> Any:
    """Fail leftover ``running`` rows for a job after a crash/restart."""

    return await conn.execute(
        """UPDATE scheduled_job_runs
           SET status = 'failed',
               finished_at = COALESCE(finished_at, NOW()),
               error_message = COALESCE(error_message, $2)
           WHERE job_name = $1 AND status = 'running'""",
        job_name,
        error_message,
    )


async def run_scheduled_daemon(
    run_once: Callable[[], Awaitable[Any]],
    *,
    run_at: str,
    timezone_name: str,
    label: str,
    weekday: int | None = None,
    emit: Callable[[str], None] | None = None,
    next_at_fn: Callable[[datetime], datetime] | None = None,
    catch_up: bool = True,
) -> int:
    """Run a scheduled worker until SIGTERM/SIGINT with startup catch-up.

    If today's scheduled time already passed (and the weekday matches for
    weekly jobs), the job runs once immediately because there is no separate
    successful-run log for these workers.  Their queues are idempotent.
    """

    def log(message: str) -> None:
        if emit is not None:
            emit(message)
        else:
            print(message, flush=True)

    stop = install_stop_handlers()
    times = parse_run_times(run_at)

    async def invoke() -> bool:
        try:
            await await_with_stop(run_once(), stop)
        except asyncio.CancelledError:
            return False
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            log(f"{label} failed: {error!r}")
        return not stop.is_set()

    if catch_up and catch_up_due(
        datetime.now(timezone.utc), times, timezone_name, None, weekday=weekday
    ):
        log(f"{label}: catch-up run is due")
        if not await invoke():
            return 0

    while not stop.is_set():
        now = datetime.now(timezone.utc)
        if next_at_fn is not None:
            target = next_at_fn(now)
        elif weekday is not None:
            from imdb_dataset import next_weekday_run_at

            target = next_weekday_run_at(now, run_at, timezone_name, weekday)
        else:
            from imdb_dataset import next_run_at

            target = next_run_at(now, run_at, timezone_name)
        log(f"next {label}: {target.isoformat()} ({run_at} {timezone_name})")
        if await sleep_or_stop(
            max(1.0, (target - datetime.now(timezone.utc)).total_seconds()), stop
        ):
            break
        if stop.is_set():
            break
        if not await invoke():
            break
    return 0
