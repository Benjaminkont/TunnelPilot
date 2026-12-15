import asyncio
from time import monotonic

from .health import HOST


async def relay(link, reader, writer):
    task = asyncio.current_task()
    link.flows.add(task)
    remote = None

    async def copy(src, dst):
        while data := await src.read(65536):
            dst.write(data)
            await dst.drain()
            link.progress = monotonic()
            link.total += len(data)
        if dst.can_write_eof():
            dst.write_eof()
            await dst.drain()

    try:
        async with asyncio.timeout(2):
            peer, remote = await asyncio.open_connection(HOST, link.port)
        async with asyncio.TaskGroup() as g:
            g.create_task(copy(reader, remote))
            g.create_task(copy(peer, writer))
    except* (OSError, EOFError, RuntimeError):
        pass
    finally:
        if remote:
            remote.close()
        writer.close()
        link.flows.discard(task)
