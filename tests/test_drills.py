"""Exercise only local transports. No control over production services."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from time import monotonic

from backend.core import Core
from backend.engine import Engine, stop
from backend.runtime import call
from tests.fixtures.lab import LOCAL, OK, connect, target
from tests.test_engine import Transport


class Drills(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.core = Core(self.root)
        self.transport = Transport()
        self.engine = Engine(self.core.emit, self.transport)
        self.core.attach(self.engine)

        async def echo(r, w):
            try:
                await target(r, w)
            finally:
                w.close()

        self.server = await asyncio.start_server(echo, LOCAL, 0)
        self.transport.port = self.server.sockets[0].getsockname()[1]
        self.control = await asyncio.start_unix_server(
            self.core.handle, str(self.root / "core.sock")
        )
        self.addAsyncCleanup(self.cleanup)
        await self.engine.bootstrap(self.core.state["pools"])
        self.core.entry = await self.engine.bind()

    async def cleanup(self):
        await self.engine.close()
        self.control.close()
        self.server.close()
        await self.control.wait_closed()
        await self.server.wait_closed()

    async def payload(self, host="chatgpt.com"):
        r, w = await asyncio.open_connection(LOCAL, self.core.entry)
        try:
            w.write(b"\x05\x01\x00" + connect(host))
            self.assertEqual(await r.readexactly(12), b"\x05\x00" + OK)
            w.write(b"GET / HTTP/1.0\r\n\r\n")
            return (await r.read()).split(b"\r\n\r\n")[1].decode()
        finally:
            w.close()
            await w.wait_closed()

    async def test_unavailable_peers(self):
        for index, unavailable in enumerate([["api"], ["monitor"], ["api", "monitor"]]):
            services = {}
            for role in ("api", "monitor"):
                services[role] = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "backend", role, "--runtime", str(self.root)
                )
                self.addAsyncCleanup(stop, services[role])
            async with asyncio.timeout(10):
                while (
                    not (self.root / "api.json").exists()
                    or not (await call(self.root, "status"))["monitor_recent"]
                ):
                    await asyncio.sleep(0.05)
            for role in unavailable:
                await stop(services[role])
            await asyncio.sleep(0.2 * index)
            old = next(l for l in self.engine.links if l.role == "ai")
            reserve = next(l for l in self.engine.links if l.role == "standby")
            before = monotonic()
            self.transport.stalled.add(old)
            async with asyncio.timeout(5):
                while reserve.role != "ai":
                    await asyncio.sleep(0.02)
                self.assertEqual(await self.payload(), reserve.id)
            print(
                "unavailable",
                unavailable,
                round(monotonic() - before, 3),
                reserve.id,
                reserve.generation[:4],
            )
            self.transport.stalled.clear()
            async with asyncio.timeout(6):
                while old.state != "healthy":
                    await asyncio.sleep(0.05)
            self.assertEqual(old.role, "standby")
            for p in services.values():
                await stop(p)
            self.core.monitor_at = float("-inf")

    async def test_total_failure_and_wake(self):
        self.engine.network("sleep")
        self.assertTrue(self.engine.offline)
        self.engine.network("wake")
        self.transport.stalled.update(self.engine.links)
        for l in self.engine.links:
            l.created -= 20
        async with asyncio.timeout(21):
            while not all(l not in self.transport.stalled for l in self.engine.links):
                await asyncio.sleep(0.1)
        repairs = [e["instance"] for e in self.core.events if e["kind"] == "rebuild"]
        self.assertEqual(len(set(repairs)), 3)
        self.assertTrue(await self.payload())

    async def test_force_requires_generation(self):
        e = self.engine
        old = e.links[0]
        old.draining = True
        req = dict(id=old.id, generation="stale", action="force", confirm=True, count=0)
        from backend.runtime import Failure

        with self.assertRaises(Failure):
            self.core.dispatch("action", req)
