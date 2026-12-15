import asyncio
import unittest
from backend.routing.policy import decide, identify, Evidence, Rule
from tests.fixtures.lab import LOCAL, OK, connect, listen, request, target, backend


class Rules(unittest.TestCase):
    def test_protection(self):
        for name in ["ChatGPT.Com.", "a.openai.com"]:
            for override, pool in [(False, "ai"), (True, "general")]:
                rule = Rule("process", "Chrome", "general", override)
                self.assertEqual(decide(name, "Chrome", [rule])[0], pool)

    def test_domain(self):
        self.assertEqual(decide("notchatgpt.com")[0], "general")
        self.assertEqual(decide("chatgpt.com.example.test")[0], "general")
        rules = [Rule("domain", "a.test", "ai"),
                 Rule("suffix", "*.b.test", "ai"), Rule("keyword", "word", "ai")]
        for host, idx in [("a.test", 0), ("sub.b.test", 1), ("word.test", 2)]:
            self.assertEqual(decide(host, None, rules), ("ai", f"custom:{idx}"))
        self.assertEqual(decide("sub.a.test", None, rules)[0], "general")
        with self.assertRaises(ValueError):
            Rule("suffix", "*.", "general")

    def test_attribution(self):
        a = Evidence("a", "Codex", 1)
        b = Evidence("b", "Browser", 1)
        self.assertEqual(identify("a", [a, b], 1.1, .5), "Codex")
        for rows in [[], [b], [a, Evidence("a", "Browser", 1)],
                     [Evidence("a", "old", 0)], [Evidence("a", "future", 2)]]:
            process = identify("a", rows, 1.1, .5)
            self.assertIsNone(process)
            self.assertEqual(decide("chatgpt.com", process)[0], "ai")
            self.assertEqual(decide("192.0.2.1", process)[0], "general")

    def test_ip(self):
        self.assertEqual(decide("::1", None, [Rule("keyword", "1", "ai")])[0], "general")
        self.assertEqual(decide("192.0.2.1", "Codex")[0], "ai")


class Routing(unittest.IsolatedAsyncioTestCase):
    async def test_end_to_end(self):
        async with (listen(target) as t, listen(backend(t, "ai")) as a,
                    listen(backend(t, "general")) as g):
            async def route(reader, writer):
                host, _ = await request(reader, writer)
                pool, _ = decide(host)
                rx, tx = await asyncio.open_connection(LOCAL, a if pool == "ai" else g)
                try:
                    tx.write(b"\x05\x01\x00" + connect(host))
                    if await rx.readexactly(2) != b"\x05\x00":
                        return
                    writer.write(await rx.readexactly(10))
                    tx.write(await reader.readuntil(b"\r\n\r\n"))
                    writer.write(await rx.read())
                finally:
                    tx.close()

            async with listen(route) as port:
                async def exercise(host):
                    r, w = await asyncio.open_connection(LOCAL, port)
                    try:
                        w.write(b"\x05\x01\x00" + connect(host))
                        self.assertEqual(await r.readexactly(12), b"\x05\x00" + OK)
                        w.write(b"GET / HTTP/1.0\r\n\r\n")
                        return (await r.read()).split(b"\r\n\r\n")[1]
                    finally:
                        w.close()
                        await w.wait_closed()
                results = await asyncio.gather(*(exercise(host) for host in
                    ("chatgpt.com", "example.test", "192.0.2.1", "::1")))
                self.assertEqual(results, [b"ai", b"general", b"general", b"general"])
