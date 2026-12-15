"""Local SOCKS negotiation, no destination request and no credentials."""

import asyncio
from time import monotonic

HOST = "127.0.0.1"


async def handshake(port, deadline=3):
    start = monotonic()
    writer = None
    stage = "local_tcp"
    try:
        async with asyncio.timeout(deadline):
            reader, writer = await asyncio.open_connection(HOST, port)
            stage = "socks"
            writer.write(b"\x05\x01\x00")
            await writer.drain()
            if await reader.readexactly(2) != b"\x05\x00":
                return None, "invalid_socks"
            return (monotonic() - start) * 1000, "ok"
    except (OSError, EOFError, TimeoutError):
        return None, stage
    finally:
        if writer:
            writer.close()
