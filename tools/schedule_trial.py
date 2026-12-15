"""Compare scheduling on a deterministic pair of delayed loopback backends."""

import asyncio
import json
import resource
import time
from math import ceil
from statistics import median

from backend.engine import Engine
from tests.fixtures.lab import LOCAL, OK, connect, target
from tests.test_engine import Transport


async def trial():
    transport = Transport()
    engine = Engine(lambda *_a, **_kw: None, transport)

    async def echo(r, w):
        try:
            await target(r, w)
        finally:
            w.close()

    async with await asyncio.start_server(echo, LOCAL, 0) as server:
        transport.port = server.sockets[0].getsockname()[1]
        try:
            transport.delay = {"ai-1": 0.015, "ai-2": 0.17}
            await engine.bootstrap({"ai": 2, "general": 1, "standby": 1})
            port = await engine.bind()

            async def probe():
                start = time.monotonic()
                r, w = await asyncio.open_connection(LOCAL, port)
                try:
                    w.write(b"\x05\x01\x00" + connect("chatgpt.com"))
                    assert await r.readexactly(12) == b"\x05\x00" + OK
                    w.write(b"GET / HTTP/1.0\r\n\r\n")
                    end = await r.read()
                    return end.split(b"\r\n\r\n")[1].decode(), (
                        time.monotonic() - start
                    ) * 1000
                finally:
                    w.close()
                    await w.wait_closed()

            for engine.strategy in ("round_robin", "score"):
                start = resource.getrusage(resource.RUSAGE_SELF)
                values = [await asyncio.wait_for(probe(), 3) for _ in range(24)]
                times = sorted(t for _, t in values)
                usage = resource.getrusage(resource.RUSAGE_SELF)
                print(
                    json.dumps(
                        {
                            "strategy": engine.strategy,
                            "n": len(times),
                            "fast": sum(k == "ai-1" for k, _ in values),
                            "median": round(median(times), 1),
                            "p95": round(times[ceil(0.95 * len(times)) - 1], 1),
                            "cpu_s": round(
                                usage.ru_utime
                                + usage.ru_stime
                                - start.ru_utime
                                - start.ru_stime,
                                3,
                            ),
                            "max_rss": usage.ru_maxrss,
                        }
                    )
                )
        finally:
            await engine.close()


if __name__ == "__main__":
    asyncio.run(trial())
