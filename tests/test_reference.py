"""Regression checks for the pre-pool implementation."""
import unittest
from types import SimpleNamespace

from reference.dual.health import handshake
from reference.dual.policy import Health, choose, rebuild_order
from tests.fixtures.lab import listen, backend, target


def success(seq, h, ms, now):
    h.result(seq, ms, "ok", now)
    h.fast(ms < 800, now)


def failed(h):
    h.fail = h.hard = 3
    h.last_ok = -100


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_handshake(self):
        async with listen(target) as t, listen(backend(t, "mock")) as p:
            latency, stage = await handshake(p)
            self.assertEqual(stage, "ok")
            self.assertIsNotNone(latency)

    def test_repair_protects_active_flow(self):
        links = [SimpleNamespace(health=Health(), flows={1}, progress=9)
                 for _ in range(2)]
        for link in links:
            failed(link.health)
        self.assertIsNone(rebuild_order(links, 0, 10, None))
        self.assertEqual(rebuild_order(links, 0, 41, None), 1)
        self.assertEqual(rebuild_order(links, 0, 41, 1), 0)

    def test_stale_and_recovery(self):
        a, b = Health(), Health()
        failed(a)
        success(1, b, 100, 10)
        success(2, b, 110, 11)
        b.result(1, None, "socks", 11)
        self.assertEqual(b.ms, 110)
        self.assertEqual(choose(a, b, 11), "fast_timeout")
        self.assertIsNone(choose(a, b, 20))
        success(9, a, 40, 20)
        self.assertEqual(a.fail, 0)

    def test_slow_both(self):
        a, b = Health(), Health()
        for i in range(3):
            success(i, a, 2400, i)
            success(i, b, 1300, i)
        self.assertEqual(choose(a, b, 2), "sustained_latency")
        success(4, b, 2050, 3)
        self.assertIsNone(choose(a, b, 3))
