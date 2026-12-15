import asyncio as aio
import unittest
from time import monotonic

from backend.engine import Engine
from backend.pool import Allocator, Link, repairable
from backend.runtime import Failure
from tests.fixtures.lab import LOCAL, OK, backend, connect, target


class Transport:
    def __init__(self):
        self.servers = {}
        self.port = 0
        self.stalled = set()
        self.reject = None

    async def start(self, link):
        if link.role == self.reject:
            raise OSError("injected")

        async def accept(r, w):
            try:
                if link in self.stalled:
                    await r.read()
                    return
                if getattr(self, "delay", None):
                    await aio.sleep(self.delay.get(link.id, 0))
                await backend(self.port, link.id)(r, w)
            except (EOFError, OSError):
                pass
            finally:
                w.close()

        server = await aio.start_server(accept, LOCAL, 0)
        link.port = server.sockets[0].getsockname()[1]
        self.servers[link] = server

    async def close(self, link):
        server = self.servers.pop(link, None)
        if server:
            server.close()
            await server.wait_closed()


def healthy(role, name):
    l = Link(name, role)
    for n in range(2):
        l.sample(n, 40, n)
    return l


class Policy(unittest.TestCase):
    def test_fairness_and_borrow(self):
        a = Allocator(lambda *args, **kwargs: None)
        a.links = [
            healthy(p, str(i)) for i, p in enumerate(["ai", "ai", "general", "standby"])
        ]
        first, second, third, reserve = a.links
        first.failures = third.failures = 3
        a.balance()
        self.assertEqual(reserve.role, "general")
        second.failures = 3
        self.assertIs(a.choose("ai"), reserve)
        third.failures = 0
        a.balance()
        self.assertIs(a.choose("ai"), third)
        self.assertIs(a.choose("general"), reserve)

    def test_score_and_degraded(self):
        a = Allocator(lambda *args, **kwargs: None)
        x, y = healthy("ai", "x"), healthy("ai", "y")
        a.links = [x, y]
        x.rates = [10000000, 0]
        self.assertIs(a.choose("ai"), y)
        for n in range(2, 5):
            y.sample(n, 1600, n)
        self.assertIs(a.choose("ai"), x)
        x.failures = 3
        self.assertIs(a.choose("ai"), y)
        x.failed_since = monotonic() - 31
        x.created = x.failed_since
        x.flows[1] = {}
        self.assertFalse(repairable(x, monotonic()))
        x.progress = x.created
        self.assertTrue(repairable(x, monotonic()))

    def test_slow_swap_and_no_failback(self):
        a = Allocator(lambda *args, **kwargs: None)
        x, y = healthy("ai", "x"), healthy("standby", "y")
        a.links = [x, y]
        for n in range(2, 5):
            x.sample(n, 2000, n)
        a.balance()
        x.sample(5, 12, 5)
        a.balance()
        self.assertEqual((x.role, y.role), ("standby", "ai"))


class Routing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.t = Transport()
        self.events = []
        self.engine = Engine(lambda kind, **kw: self.events.append((kind, kw)), self.t)

        async def echo(r, w):
            try:
                await target(r, w)
            finally:
                w.close()

        self.target = await aio.start_server(echo, LOCAL, 0)
        self.t.port = self.target.sockets[0].getsockname()[1]
        self.addAsyncCleanup(self.cleanup)
        await self.engine.bootstrap({"ai": 1, "general": 1, "standby": 1})
        self.port = await self.engine.bind()

    async def cleanup(self):
        await self.engine.close()
        self.target.close()
        await self.target.wait_closed()
        self.assertFalse(self.t.servers)

    async def connection(self, host="chatgpt.com", port=None):
        r, w = await aio.open_connection(LOCAL, port or self.port)
        w.write(b"\x05\x01\x00" + connect(host))
        self.addCleanup(w.close)
        self.assertEqual(await aio.wait_for(r.readexactly(12), 4), b"\x05\x00" + OK)
        return r, w

    async def marker(self, pair):
        r, w = pair
        w.write(b"GET / HTTP/1.0\r\n\r\n")
        val = (await aio.wait_for(r.read(), 3)).split(b"\r\n\r\n")[1]
        w.close()
        return val.decode()

    async def test_handover(self):
        e = self.engine
        first, _, backup = e.links
        self.assertEqual(await self.marker(await self.connection()), first.id)
        self.t.stalled.add(first)
        started = monotonic()
        async with aio.timeout(5):
            while backup.role != "ai":
                await aio.sleep(0.03)
            self.assertEqual(await self.marker(await self.connection()), backup.id)
        print("fault_to_verified_payload_seconds", round(monotonic() - started, 3))
        self.assertTrue(any(k == "takeover" for k, _ in self.events))

    async def test_ingress_resize(self):
        port = await self.engine.bind(process="Codex")
        self.assertTrue(
            (await self.marker(await self.connection("example.test", port))).startswith(
                "ai-"
            )
        )
        pair = await self.connection()
        await self.engine.resize({"ai": 2, "general": 1, "standby": 1}, lambda: None)
        pair2 = await self.connection()
        await self.engine.resize({"ai": 1, "general": 1, "standby": 1}, lambda: None)
        self.assertEqual(sum(l.draining for l in self.engine.links), 1)
        self.assertNotEqual(await self.marker(pair), await self.marker(pair2))

    async def test_failed_stage(self):
        original = list(self.engine.links)
        self.t.reject = "standby"
        with self.assertRaises(Failure):
            await self.engine.resize({"ai": 3, "general": 1, "standby": 2}, self.fail)
        self.assertEqual(list(self.t.servers), original)
        self.assertEqual(self.engine.links, original)
        self.assertTrue(
            (await self.marker(await self.connection("other.test"))).startswith(
                "general-"
            )
        )


class Transaction(unittest.IsolatedAsyncioTestCase):
    async def test_commit_replay_and_failure(self):
        import tempfile
        from pathlib import Path

        from backend.core import Core
        from backend.pool import DEFAULT_WEIGHTS

        with tempfile.TemporaryDirectory() as tmp:
            core = Core(Path(tmp))
            transport = Transport()
            engine = Engine(core.emit, transport)
            self.addAsyncCleanup(engine.close)
            await engine.bootstrap(core.state["pools"])
            core.attach(engine)
            settings = {
                "weights": DEFAULT_WEIGHTS,
                "rules": [{"kind": "domain", "value": "example.test", "pool": "ai"}],
            }
            for version in [0, 1]:
                req = {
                    "version": version,
                    "pools": {"ai": version + 2, "general": 1, "standby": 1},
                    "settings": settings,
                }
                draft = core.dispatch("preview", req)
                if version:
                    transport.reject = "ai"
                submit = {
                    "request_id": f"test{version}",
                    "preview_id": draft["preview_id"],
                }
                self.assertEqual(core.dispatch("apply", submit)["state"], "staging")
                await core.active
                self.assertEqual(
                    core.dispatch("apply", submit)["state"],
                    "rolled_back" if version else "applied",
                )
                self.assertEqual(core.state["version"], 1)
                self.assertEqual(len(engine.links), 4)
                self.assertEqual(
                    core.dispatch("route", {"host": "example.test"})["pool"], "ai"
                )
            restored = Core(Path(tmp))
            self.assertEqual(restored.config(), core.config())
            self.assertEqual(restored.state["history"][0]["version"], 0)


class PartialStartup(unittest.IsolatedAsyncioTestCase):
    async def test_startup_keeps_ready_paths(self):
        transport = Transport()
        transport.reject = "ai"
        e = Engine(lambda *a, **k: None, transport)
        self.addAsyncCleanup(e.close)
        await e.bootstrap(dict(ai=1, general=1, standby=1))
        self.assertEqual(e.choose("ai").role, "ai")
        self.assertEqual(len(transport.servers), 2)
        failed = next(l for l in e.links if not l.port)
        transport.reject = None
        await e.rebuild(failed)
        self.assertEqual(len(transport.servers), 3)
        self.assertTrue(all(l.state == "healthy" for l in e.links))
