"""Tests for shared Python worker runtime helpers."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import signal
import subprocess
import sys
import types
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))

from worker_runtime import (
    await_with_stop,
    catch_up_due,
    env_limit,
    install_stop_handlers,
    latest_scheduled_slot,
    local_run_date,
    mark_stale_running_failed,
    optional_env_limit,
    positive_limit,
    run_scheduled_daemon,
    scheduled_slot_today,
    sleep_or_stop,
)


class LimitParsingTests(unittest.TestCase):
    def test_non_positive_limit_falls_back_to_default(self) -> None:
        self.assertEqual(positive_limit(0, 200000), 200000)
        self.assertEqual(positive_limit(-5, 200000), 200000)
        self.assertEqual(positive_limit("0", 1500), 1500)
        self.assertEqual(positive_limit("7", 1500), 7)
        self.assertEqual(positive_limit("bad", 500), 500)

    def test_env_limit_ignores_zero_override(self) -> None:
        with patch.dict(os.environ, {"PEOPLE_LIMIT": "0"}, clear=False):
            self.assertEqual(env_limit("PEOPLE_LIMIT", 200000), 200000)
        with patch.dict(os.environ, {"PEOPLE_LIMIT": "42"}, clear=False):
            self.assertEqual(env_limit("PEOPLE_LIMIT", 200000), 42)

    def test_optional_env_limit_keeps_zero_meaning_unlimited(self) -> None:
        with patch.dict(os.environ, {"IMDB_GRAPHQL_AUDIT_LIMIT": "0"}, clear=False):
            self.assertEqual(optional_env_limit("IMDB_GRAPHQL_AUDIT_LIMIT", 100), 0)
        with patch.dict(os.environ, {"IMDB_GRAPHQL_AUDIT_LIMIT": "15"}, clear=False):
            self.assertEqual(optional_env_limit("IMDB_GRAPHQL_AUDIT_LIMIT", 100), 15)


class LocalDateAndCatchUpTests(unittest.TestCase):
    def test_local_run_date_uses_schedule_timezone(self) -> None:
        now = datetime(2026, 12, 20, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(local_run_date("Europe/Minsk", now), date(2026, 12, 21))
        self.assertEqual(local_run_date("UTC", now), date(2026, 12, 20))

    def test_slot_and_catch_up_use_local_time(self) -> None:
        # 02:00 Minsk on Dec 21 == 23:00 UTC on Dec 20.
        now = datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc)
        slot = latest_scheduled_slot(now, "02:30", "Europe/Minsk")
        self.assertIsNone(slot)
        self.assertFalse(catch_up_due(now, "02:30", "Europe/Minsk", None))
        after = datetime(2026, 12, 20, 23, 45, tzinfo=timezone.utc)
        self.assertEqual(
            scheduled_slot_today(after, "02:30", "Europe/Minsk").date(),
            date(2026, 12, 21),
        )
        self.assertTrue(catch_up_due(after, "02:30", "Europe/Minsk", None))
        self.assertFalse(catch_up_due(
            after, "02:30", "Europe/Minsk",
            datetime(2026, 12, 21, 0, 5, tzinfo=timezone.utc),
        ))
        self.assertTrue(catch_up_due(
            after, "02:30", "Europe/Minsk",
            datetime(2026, 12, 20, 0, 5, tzinfo=timezone.utc),
        ))

    def test_multi_slot_catch_up_compares_latest_slot(self) -> None:
        now = datetime(2026, 12, 20, 19, 0, tzinfo=timezone.utc)  # 22:00 Minsk
        self.assertTrue(catch_up_due(
            now, "06:00,18:00", "Europe/Minsk",
            datetime(2026, 12, 20, 5, 5, tzinfo=timezone.utc),  # morning run
        ))
        self.assertFalse(catch_up_due(
            now, "06:00,18:00", "Europe/Minsk",
            datetime(2026, 12, 20, 16, 5, tzinfo=timezone.utc),  # evening run
        ))

    def test_weekly_catch_up_only_on_matching_weekday(self) -> None:
        # 2026-12-20 is Sunday (weekday 6).
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(catch_up_due(now, "09:00", "UTC", None, weekday=6))
        self.assertFalse(catch_up_due(now, "09:00", "UTC", None, weekday=0))


class ScheduledDaemonTests(unittest.TestCase):
    def test_catch_up_runs_immediately_after_missed_schedule(self) -> None:
        import worker_runtime
        from datetime import timedelta

        fixed_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)  # 15:00 Minsk

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz is None else fixed_now.astimezone(tz)

        calls = []

        async def scenario():
            stop = asyncio.Event()

            async def run_once():
                calls.append("run")
                stop.set()

            with patch.object(worker_runtime, "datetime", FixedDateTime), \
                 patch.object(worker_runtime, "install_stop_handlers", lambda: stop):
                code = await run_scheduled_daemon(
                    run_once,
                    run_at="09:00",
                    timezone_name="Europe/Minsk",
                    label="test worker",
                    emit=lambda _msg: None,
                )
            return code

        code = asyncio.run(scenario())
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["run"])

    def test_future_schedule_waits_without_catch_up(self) -> None:
        import worker_runtime
        from datetime import timedelta

        fixed_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)  # 15:00 Minsk

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz is None else fixed_now.astimezone(tz)

        calls = []

        async def scenario():
            stop = asyncio.Event()

            async def run_once():
                calls.append("run")

            async def fake_sleep(_seconds, stop_event):
                stop_event.set()
                return True

            with patch.object(worker_runtime, "datetime", FixedDateTime), \
                 patch.object(worker_runtime, "install_stop_handlers", lambda: stop), \
                 patch.object(worker_runtime, "sleep_or_stop", fake_sleep):
                code = await run_scheduled_daemon(
                    run_once,
                    run_at="18:00",
                    timezone_name="Europe/Minsk",
                    label="test worker",
                    emit=lambda _msg: None,
                )
            return code

        code = asyncio.run(scenario())
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])


class _Tx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakePool:
    def __init__(self):
        self.calls = []
        self.conn = self

    def acquire(self):
        return _Acquire(self)

    def transaction(self):
        return _Tx()

    async def execute(self, sql, *args):
        self.calls.append((sql, args))
        return "INSERT 0 1"

    async def fetchval(self, *args, **kwargs):
        return 0

    async def close(self):
        return None


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    module.__package__ = ""
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class RunDateParameterTests(unittest.TestCase):
    def _assert_local_run_date(self, module, invoke) -> None:
        pool = FakePool()
        with patch.object(module, "local_run_date", lambda _tz: date(2026, 12, 21)):
            asyncio.run(invoke(pool))
        sql, args = pool.calls[-1]
        self.assertNotIn("CURRENT_DATE", sql)
        self.assertIn(date(2026, 12, 21), args)

    def test_metadata_worker_passes_local_run_date(self) -> None:
        worker = _load("metadata_runtime_date_test", "scripts/metadata_worker.py")
        self._assert_local_run_date(worker, lambda pool: worker.record_job_run(pool, "running"))

    def test_id_mappings_passes_local_run_date(self) -> None:
        worker = _load("id_mappings_runtime_date_test", "scripts/id_mappings_sync.py")
        started = datetime(2026, 12, 20, 22, 30, tzinfo=timezone.utc)
        self._assert_local_run_date(
            worker,
            lambda pool: worker.record_job_run(pool, "succeeded", started, {"dry_run": False}),
        )

    def test_daily_updater_auxiliary_run_uses_local_date(self) -> None:
        worker = _load("daily_runtime_date_test", "scripts/daily_updater.py")
        pool = FakePool()

        async def fake_connect(*args, **kwargs):
            return pool

        # local_run_date is imported from worker_runtime; patch module attribute.
        with patch.object(worker, "local_run_date", lambda _tz: date(2026, 12, 21)), \
             patch.object(worker.asyncpg, "connect", fake_connect, create=True):
            asyncio.run(worker.record_job_run("skipdb-api-sync", "succeeded"))
        sql, args = pool.calls[-1]
        self.assertNotIn("CURRENT_DATE", sql)
        self.assertEqual(args[1], date(2026, 12, 21))


class GracefulShutdownTests(unittest.TestCase):
    def test_sigterm_sets_stop_event_and_sleep_returns_early(self) -> None:
        scripts = ROOT / "scripts"
        env = os.environ.copy()
        env["PYTHONPATH"] = str(scripts) + os.pathsep + env.get("PYTHONPATH", "")
        code = (
            "import asyncio, sys\n"
            "from worker_runtime import install_stop_handlers, sleep_or_stop\n"
            "async def main():\n"
            "    stop = install_stop_handlers()\n"
            "    print('ready', flush=True)\n"
            "    stopped = await sleep_or_stop(30, stop)\n"
            "    print('stopped' if stopped else 'timeout', flush=True)\n"
            "    return 0 if stopped else 1\n"
            "sys.exit(asyncio.run(main()))\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            line = proc.stdout.readline().strip()
            self.assertEqual(line, "ready")
            proc.send_signal(signal.SIGTERM)
            out, err = proc.communicate(timeout=6)
            self.assertEqual(proc.returncode, 0, err)
            self.assertIn("stopped", out)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def test_await_with_stop_cancels_running_task(self) -> None:
        async def scenario():
            stop = asyncio.Event()
            cancelled = False

            async def work():
                nonlocal cancelled
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    cancelled = True
                    raise

            task = asyncio.create_task(await_with_stop(work(), stop))
            await asyncio.sleep(0)
            stop.set()
            result = await asyncio.wait_for(task, timeout=2)
            return result, cancelled

        result, cancelled = asyncio.run(scenario())
        self.assertIsNone(result)
        self.assertTrue(cancelled)

    def test_mark_stale_running_failed_updates_only_running_rows(self) -> None:
        class Conn:
            def __init__(self):
                self.calls = []

            async def execute(self, sql, *args):
                self.calls.append((sql, args))
                return "UPDATE 2"

        conn = Conn()
        asyncio.run(mark_stale_running_failed(conn, "metadata-enrichment"))
        sql, args = conn.calls[0]
        self.assertIn("status = 'failed'", sql)
        self.assertIn("status = 'running'", sql)
        self.assertEqual(args[0], "metadata-enrichment")

    def test_worker_cancellation_records_failed_job_run(self) -> None:
        worker = _load("kp_audit_cancel_test", "scripts/kp_audit_worker.py")
        calls = []

        class Connection:
            async def fetch(self, *args, **kwargs):
                return [{"id": 1, "media_type": "movie", "kp_id": 1}]

        class Pool:
            def acquire(self):
                class _Acquire:
                    async def __aenter__(self):
                        return Connection()

                    async def __aexit__(self, exc_type, exc, tb):
                        return False

                return _Acquire()

            async def close(self):
                pass

        pool = Pool()

        async def fake_create_pool(*args, **kwargs):
            return pool

        async def fake_lock(*args, **kwargs):
            return object()

        async def fake_release(*args, **kwargs):
            return None

        async def fake_mark(*args, **kwargs):
            return None

        async def fake_record(_pool, status, error=None):
            calls.append((status, error))

        async def hanging_process(*args, **kwargs):
            await asyncio.sleep(30)

        class FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        class FakeAiohttp:
            ClientSession = FakeSession

        async def scenario():
            with patch.object(worker.asyncpg, "create_pool", fake_create_pool, create=True), \
                 patch.object(worker, "acquire_provider_lock", fake_lock), \
                 patch.object(worker, "release_provider_lock", fake_release), \
                 patch.object(worker, "mark_stale_running_failed", fake_mark), \
                 patch.object(worker, "record_job_run", fake_record), \
                 patch.object(worker, "process_row", hanging_process), \
                 patch.object(worker, "aiohttp", FakeAiohttp):
                task = asyncio.create_task(worker.run_once(1))
                await asyncio.sleep(0.02)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        asyncio.run(scenario())
        self.assertIn("running", [status for status, _ in calls])
        self.assertIn(("failed", "interrupted by shutdown"), calls)


class DailyUpdaterDaemonTests(unittest.TestCase):
    def test_lock_failure_retries_same_day_and_saves_failed_status(self) -> None:
        daily = _load("daily_daemon_lock_test", "scripts/daily_updater.py")
        saves = []
        runs = iter([False, True])
        sleeps = []
        succeeded = {"value": False}

        def fake_scheduler_settings():
            from zoneinfo import ZoneInfo
            return ZoneInfo("UTC"), 0, 0

        def fake_validate():
            return None

        async def fake_clear():
            return None

        async def fake_save(day, status, error=None):
            saves.append((status, error))
            if status == "succeeded":
                succeeded["value"] = True

        async def fake_already(day):
            return succeeded["value"]

        async def fake_run_update():
            return next(runs)

        async def fake_sleep(seconds, stop):
            sleeps.append(seconds)
            if not succeeded["value"]:
                return False
            stop.set()
            return True

        async def scenario():
            stop = asyncio.Event()
            with patch.object(daily, "validate_configuration", fake_validate), \
                 patch.object(daily, "scheduler_settings", fake_scheduler_settings), \
                 patch.object(daily, "clear_stale_running", fake_clear), \
                 patch.object(daily, "already_succeeded_today", fake_already), \
                 patch.object(daily, "save_run_status", fake_save), \
                 patch.object(daily, "run_update", fake_run_update), \
                 patch.object(daily, "sleep_or_stop", fake_sleep), \
                 patch.object(daily, "install_stop_handlers", lambda: stop):
                await daily.daemon()

        asyncio.run(scenario())
        statuses = [status for status, _ in saves]
        self.assertEqual(statuses, ["running", "failed", "running", "succeeded"])
        self.assertIn("advisory lock", saves[1][1])
        self.assertIn(daily.UPDATER_RETRY_MINUTES * 60, sleeps)
        self.assertEqual(len(list(runs)), 0)


if __name__ == "__main__":
    unittest.main()
