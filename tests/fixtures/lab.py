"""Loopback SOCKS5 fixture. Never dial the requested destination."""
import asyncio
import ipaddress
from contextlib import asynccontextmanager

LOCAL = "127.0.0.1"
RESERVED = {10808, 10809, 10819, 19447, 19448}
OK = bytes.fromhex("050000017f0000010000")


@asynccontextmanager
async def listen(handler):
    tasks = set()

    async def serve(reader, writer):
        tasks.add(asyncio.current_task())
        try:
            async with asyncio.timeout(6):
                await handler(reader, writer)
        except (OSError, asyncio.IncompleteReadError, TimeoutError):
            pass
        finally:
            writer.close()
            tasks.discard(asyncio.current_task())

    server = await asyncio.start_server(serve, LOCAL, 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        if port in RESERVED:
            raise RuntimeError("reserved port")
        try:
            yield port
        finally:
            server.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def request(reader, writer):
    read = reader.readexactly
    version, size = await read(2)
    if version != 5 or 0 not in await read(size):
        writer.write(b"\x05\xff")
        return None
    writer.write(b"\x05\x00")
    version, command, reserved, kind = await read(4)
    if (version, command, reserved) != (5, 1, 0) or kind not in (1, 3, 4):
        writer.write(b"\x05\x07" + OK[2:])
        return None
    if kind == 3:
        host = (await read((await read(1))[0])).decode("ascii", "replace")
    else:
        host = str(ipaddress.ip_address(await read(4 if kind == 1 else 16)))
    port = int.from_bytes(await read(2), "big")
    return host, port


def connect(host):
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        raw = host.encode("ascii")
        address = bytes([3, len(raw)]) + raw
    else:
        address = bytes([1 if addr.version == 4 else 4]) + addr.packed
    return b"\x05\x01\x00" + address + b"\x00\x50"


async def target(reader, writer):
    # One marker per connection, returned only after a real loopback exchange.
    writer.write(await reader.readline())
    await writer.drain()


def backend(target_port, label, before_reply=None, after_reply=None):
    async def handler(reader, writer):
        dest = await request(reader, writer)
        if dest is None:
            return
        if before_reply:
            await before_reply(label, dest)
        rx, tx = await asyncio.open_connection(LOCAL, target_port)
        try:
            tx.write(label.encode() + b"\n")
            marker = (await rx.readline()).strip()
            if marker != label.encode():
                raise OSError("target mismatch")
            writer.write(OK)
            await reader.readuntil(b"\r\n\r\n")
            if after_reply:
                await after_reply()
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                         + str(len(marker)).encode() + b"\r\n\r\n" + marker)
            await writer.drain()
        finally:
            tx.close()
    return handler
