#!/usr/bin/env python3
"""Supervisor одного фонового воркера.

Скрипт запускается как entrypoint контейнера:

    python scripts/worker_gate.py kp-audit-worker

Он читает ``config/kino.yml``, применяет расписание/опции к окружению и
запускает обычный daemon-скрипт воркера. При изменении конфига supervisor
перезапускает дочерний процесс, поэтому включение/выключение и расписание
применяются без пересоздания контейнера.

Если конфига нет, supervisor просто запускает воркер с текущими ENV — это
режим обратной совместимости.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from kino_config import (
    KinoConfigError,
    current_config,
    load_into_env,
    reload_if_changed,
    validate_config,
    worker_state,
)
from worker_jobs import JOBS

APP_DIR = Path(__file__).resolve().parents[1]
POLL_SECONDS = 10
DEFAULT_GRACE_SECONDS = 30


def log(message: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"{stamp} [worker-gate] {message}", file=sys.stderr, flush=True)


def build_command(job: Mapping[str, Any], extra_args: list[str] | None = None) -> list[str]:
    """Собрать команду дочернего процесса."""

    if extra_args:
        args = list(extra_args)
    else:
        args = list(job.get("args") or ("--daemon",))
    command = job.get("command")
    if command:
        return [*command, *args]
    script = APP_DIR / str(job["script"])
    return [sys.executable, str(script), *args]


def build_child_env(job: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, str]:
    child = os.environ.copy()
    child.update({str(key): str(value) for key, value in state.get("env", {}).items()})
    # Supervisor уже применил конфиг к своему окружению.  Дочерний процесс не
    # должен читать файл повторно: иначе он может увидеть другую версию между
    # проверками supervisor-а.
    child["KINO_CONFIG_DISABLE"] = "1"
    child.setdefault("PYTHONUNBUFFERED", "1")
    return child


def describe(job: Mapping[str, Any], state: Mapping[str, Any]) -> str:
    if state.get("configured_enabled") is False:
        return "disabled in config"
    if not state.get("requires_ok", True) or not state.get("source_ok", True):
        return state.get("reason") or "required provider or source disabled"
    return "enabled"


class Supervisor:
    def __init__(self, job: Mapping[str, Any], passthrough: list[str] | None = None) -> None:
        self.job = job
        self.name = str(job["name"])
        self.passthrough = passthrough or []
        self.child: subprocess.Popen[bytes] | None = None
        self.child_fingerprint: str | None = None
        self.next_start_at = 0.0
        self.stopping = False
        self.config = current_config()

    def state(self) -> dict[str, Any]:
        return worker_state(self.config, self.job)

    def start(self) -> None:
        if self.child is not None:
            return
        state = self.state()
        if not state["enabled"]:
            return
        command = build_command(self.job)
        env = build_child_env(self.job, state)
        try:
            self.child = subprocess.Popen(command, cwd=APP_DIR, env=env)
        except OSError as error:
            log(f"{self.name}: cannot start {command[0]}: {error}")
            self.next_start_at = time.monotonic() + 60
            return
        self.child_fingerprint = str(state["fingerprint"])
        log(f"{self.name}: started pid={self.child.pid}")

    def stop(self, reason: str) -> None:
        child = self.child
        if child is None:
            return
        self.child = None
        self.child_fingerprint = None
        if child.poll() is not None:
            return
        log(f"{self.name}: stopping pid={child.pid} ({reason})")
        child.terminate()
        try:
            child.wait(timeout=DEFAULT_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            log(f"{self.name}: pid={child.pid} did not stop, killing")
            child.kill()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def restart(self, reason: str) -> None:
        self.stop(reason)
        self.next_start_at = 0.0
        self.start()

    def tick(self) -> None:
        try:
            if self.config is None:
                # Файл мог появиться после старта контейнера.  Это редкий сценарий,
                # но он позволяет включить конфиг без пересоздания сервиса.
                self.config = load_into_env()
                if self.config is not None:
                    log(f"{self.name}: config loaded from {self.config.path}")
            elif reload_if_changed():
                self.config = current_config()
                log(f"{self.name}: config reloaded from {self.config.path if self.config else '-'}")
        except KinoConfigError as error:
            # Опечатка в YAML не должна останавливать уже работающий воркер.
            log(f"{self.name}: config reload failed: {error}; keeping previous config")

        try:
            state = self.state()
        except KinoConfigError as error:
            log(f"{self.name}: invalid worker config: {error}; keeping previous state")
            return
        if not state["enabled"]:
            self.stop(describe(self.job, state))
            return

        if self.child is not None and self.child.poll() is not None:
            exit_code = self.child.returncode
            self.child = None
            self.child_fingerprint = None
            log(f"{self.name}: exited with code {exit_code}; retrying in {POLL_SECONDS * 3}s")
            self.next_start_at = time.monotonic() + POLL_SECONDS * 3
            return

        if self.child is not None and self.child_fingerprint != state["fingerprint"]:
            self.restart("configuration changed")
            return

        if self.child is None and time.monotonic() >= self.next_start_at:
            self.start()

    def run_forever(self) -> int:
        state = self.state()
        log(f"{self.name}: {describe(self.job, state)}")
        while not self.stopping:
            self.tick()
            for _ in range(POLL_SECONDS * 10):
                if self.stopping:
                    break
                time.sleep(0.1)
        self.stop("supervisor stopped")
        return 0

    def run_once(self) -> int:
        state = self.state()
        if not state["enabled"]:
            log(f"{self.name}: {describe(self.job, state)}; nothing to run")
            return 0
        command = build_command(self.job, self.passthrough)
        env = build_child_env(self.job, state)
        log(f"{self.name}: run once: {' '.join(command)}")
        try:
            return subprocess.call(command, cwd=APP_DIR, env=env)
        except OSError as error:
            log(f"{self.name}: cannot start {command[0]}: {error}")
            return 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print("usage: worker_gate.py JOB [args...]", file=sys.stderr)
        print("jobs: " + ", ".join(sorted(JOBS)), file=sys.stderr)
        return 2
    name = args[0]
    if name not in JOBS:
        log(f"unknown job: {name}")
        return 2

    try:
        config = load_into_env()
    except KinoConfigError as error:
        log(f"config error: {error}")
        return 1
    if config is not None:
        errors, warnings = validate_config(config, JOBS)
        for warning in warnings:
            log(f"config warning: {warning}")
        if errors:
            for error in errors:
                log(f"config error: {error}")
            return 1

    supervisor = Supervisor(JOBS[name], args[1:])

    def handle_signal(signum: int, _frame: Any) -> None:
        supervisor.stopping = True
        child = supervisor.child
        if child is not None and child.poll() is None:
            child.terminate()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    if supervisor.passthrough:
        return supervisor.run_once()
    return supervisor.run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
