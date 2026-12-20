"""TLS and session tests for the IntroDB worker."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _TCPConnector:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _ClientSession:
    def __init__(self, connector=None, timeout=None, **kwargs):
        self.connector = connector
        self.timeout = timeout
        self.closed = False

    async def close(self):
        self.closed = True


class _ClientTimeout:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _ClientResponse:
    pass


class _ClientError(Exception):
    pass


def _load_worker():
    saved = {name: sys.modules.get(name) for name in ("aiohttp", "asyncpg")}
    aiohttp = types.ModuleType("aiohttp")
    aiohttp.TCPConnector = _TCPConnector
    aiohttp.ClientSession = _ClientSession
    aiohttp.ClientTimeout = _ClientTimeout
    aiohttp.ClientResponse = _ClientResponse
    aiohttp.ClientError = _ClientError
    asyncpg = types.ModuleType("asyncpg")
    asyncpg.Pool = type("Pool", (), {})
    asyncpg.Record = type("Record", (), {})
    sys.modules["aiohttp"] = aiohttp
    sys.modules["asyncpg"] = asyncpg
    try:
        spec = importlib.util.spec_from_file_location(
            "introdb_worker_tls_test", ROOT / "scripts" / "introdb_worker.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        for name, value in saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


class IntroDbTlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_keeps_default_tls_verification(self) -> None:
        worker_module = _load_worker()
        worker = worker_module.IntroDbWorker.__new__(worker_module.IntroDbWorker)
        worker.session = None
        await worker.init_session()
        session = worker.session
        self.assertIsNotNone(session)
        connector = session.connector
        self.assertIsInstance(connector, _TCPConnector)
        # Never disable certificate verification when sending API keys.
        self.assertNotIn("ssl", connector.kwargs)
        self.assertNotEqual(connector.kwargs.get("ssl"), False)
        await worker.close_session()


if __name__ == "__main__":
    unittest.main()
