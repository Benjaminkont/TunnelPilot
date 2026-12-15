"""SOCKS5 CONNECT only; never dial the requested address directly."""

import asyncio
import ipaddress
import time

from .routing.policy import decide

FAIL = bytes.fromhex("050100017f0000010000")
HELLO = bytes.fromhex("050100")


async def address(reader, kind):
    read = reader.readexactly
    if kind == 3:
        n = await read(1)
        if not n[0]:
            raise ValueError
        raw = await read(n[0])
        host = raw.decode("ascii")
        if any(ord(ch) < 33 or ord(ch) > 126 for ch in host):
            raise ValueError
        return host, n + raw
    if kind not in (1, 4):
        raise ValueError
    raw = await read(4 if kind == 1 else 16)
    return str(ipaddress.ip_address(raw)), raw


async def incoming(r, w):
    version, n = await r.readexactly(2)
    if version != 5 or 0 not in await r.readexactly(n):
        w.write(b"\x05\xff")
        return
    w.write(b"\x05\x00")
    head = await r.readexactly(4)
    if head[:3] != b"\x05\x01\x00":
        w.write(b"\x05\x07" + FAIL[2:])
        return
    host, raw = await address(r, head[3])
    port = await r.readexactly(2)
    return host, head + raw + port


async def upstream(port, request):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    try:
        w.write(HELLO + request)
        if await r.readexactly(2) != b"\x05\x00":
            raise OSError("method")
        head = await r.readexactly(4)
        if head[0] != 5 or head[2] != 0:
            raise OSError("reply")
        _, raw = await address(r, head[3])
        return r, w, head + raw + await r.readexactly(2)
    except BaseException:
        w.close()
        raise


async def pump(src, dst, link, flow, key):
    try:
        while buf := await src.read(65536):
            dst.write(buf)
            await dst.drain()
            link.progress = time.monotonic()
            setattr(link, key, getattr(link, key) + len(buf))
            flow[key] += len(buf)
        if dst.can_write_eof():
            dst.write_eof()
            await dst.drain()
    except (OSError, RuntimeError):
        raise


async def serve(engine, r, w, process=None):
    task = asyncio.current_task()
    engine.clients.add(task)
    remote = None
    link = None
    answered = False
    try:
        async with asyncio.timeout(10):
            req = await incoming(r, w)
        if not req:
            return
        host, packet = req
        pool, reason = decide(host, process, engine.rules)
        tried = []
        for _ in range(2):
            link = engine.choose(pool, tried)
            if not link:
                break
            tried.append(link)
            flow = {
                "pool": pool,
                "reason": reason,
                "host": host,
                "process": process,
                "at": time.time(),
                "rx": 0,
                "tx": 0,
            }
            link.flows[task] = flow
            try:
                async with asyncio.timeout(3.5):
                    peer, remote, reply = await upstream(link.port, packet)
                break
            except (OSError, EOFError, TimeoutError, ValueError):
                link.flows.pop(task, None)
                engine.emit("connect_failed", instance=link.id, pool=pool)
        if not remote:
            w.write(FAIL)
            return
        answered = True
        w.write(reply)
        if reply[1]:
            return
        async with asyncio.TaskGroup() as group:
            group.create_task(pump(r, remote, link, flow, "tx"))
            group.create_task(pump(peer, w, link, flow, "rx"))
    except* (ValueError, OSError, EOFError, TimeoutError, RuntimeError):
        if not answered and not w.is_closing():
            w.write(FAIL)
    finally:
        if link:
            link.flows.pop(task, None)
        if remote:
            remote.close()
        w.close()
        engine.clients.discard(task)
