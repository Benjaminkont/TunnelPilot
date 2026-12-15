import asyncio
import unittest
from tests.fixtures.lab import LOCAL, OK, backend, connect, listen, target


class Lab(unittest.IsolatedAsyncioTestCase):
    async def test_target(self):
        async with listen(target) as t, listen(backend(t, "ai")) as p:
            r, w = await asyncio.open_connection(LOCAL, p)
            try:
                w.write(b"\x05\x01\x00" + connect("example.test"))
                self.assertEqual(await r.readexactly(12), b"\x05\x00" + OK)
                w.write(b"GET / HTTP/1.0\r\n\r\n")
                self.assertEqual((await r.read()).split(b"\r\n\r\n")[1], b"ai")
            finally:
                w.close()
                await w.wait_closed()

    async def test_reject_auth(self):
        async with listen(backend(0, "unused")) as p:
            r, w = await asyncio.open_connection(LOCAL, p)
            w.write(b"\x05\x01\x02")
            self.assertEqual(await r.read(), b"\x05\xff")
            w.close()
            await w.wait_closed()
