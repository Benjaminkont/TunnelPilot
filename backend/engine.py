"""Local-only TCP forwarding and serialized control of owned SSH children."""

import asyncio as aio
import os
import plistlib
import socket
from pathlib import Path
from time import monotonic

from reference.dual.health import handshake

from .pool import Allocator, Link, repairable
from .runtime import Failure
from .socks import serve


async def stop(proc):
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            await aio.wait_for(proc.wait(), 2)
        except TimeoutError:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass


class SSH:
    def __init__(self, config):
        args = plistlib.loads(Path(config["template"]).read_bytes())["ProgramArguments"]
        self.args = args.copy()
        self.index = args.index("-L") + 1
        local, _, dest, port = args[self.index].split(":")
        if (
            args[0] != "/usr/bin/ssh"
            or local != "127.0.0.1"
            or dest != local
            or args[-1] != config["alias"]
            or "BatchMode=yes" not in args
            or "ExitOnForwardFailure=yes" not in args
            or "ControlPath=none" not in args
        ):
            raise ValueError("unexpected SSH template")
        self.port = int(port)
        self.config = config

    async def start(self, link):
        args = self.args.copy()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            link.port = s.getsockname()[1]
        if link.port in (10808, 10809, 19447, 19448):
            raise OSError("reserved port")
        args[self.index] = f"127.0.0.1:{link.port}:127.0.0.1:{self.port}"
        env = os.environ.copy()
        env["TP_GENERATION"] = link.generation
        if self.config.get("metrics_dir"):
            env["TP_METRICS"] = self.config["metrics_dir"]
        link.proc = await aio.create_subprocess_exec(
            *args,
            stdin=aio.subprocess.DEVNULL,
            stdout=aio.subprocess.DEVNULL,
            stderr=aio.subprocess.DEVNULL,
            env=env,
        )
        for _ in range(60):
            if link.proc.returncode is not None:
                raise OSError("SSH stopped")
            # Verify the listener belongs to this process before sending any traffic.
            cmd = await aio.create_subprocess_exec(
                "/usr/sbin/lsof",
                "-nP",
                "-a",
                "-p",
                str(link.proc.pid),
                f"-iTCP:{link.port}",
                "-sTCP:LISTEN",
                "-Fn",
                stdout=aio.subprocess.PIPE,
                stderr=aio.subprocess.DEVNULL,
            )
            raw, _ = await cmd.communicate()
            if f"n127.0.0.1:{link.port}".encode() in raw.splitlines():
                return
            await aio.sleep(0.25)
        raise OSError("listener timeout")

    async def close(self, link):
        await stop(link.proc)
        if self.config.get("metrics_dir"):
            (Path(self.config["metrics_dir"]) / link.generation).unlink(missing_ok=True)


class Engine(Allocator):
    def __init__(self, emit, transport):
        super().__init__(emit)
        self.transport = transport
        self.clients = set()
        self.tasks = set()
        self.servers = {}
        self.rules = []
        self.serial = 0
        self.lock = aio.Lock()
        self.offline = False
        self.next_repair = 0
        self.attempted = None
        self.network_epoch = 0
        self.staging = set()

    def schedule(self, coroutine):
        task = aio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def bind(self, port=0, process=None):
        if process in self.servers:
            raise Failure(409, "already_bound")
        server = await aio.start_server(
            lambda r, w: serve(self, r, w, process), "127.0.0.1", port, backlog=256
        )
        self.servers[process] = server
        return server.sockets[0].getsockname()[1]

    async def create(self, role, key=None):
        self.serial += 1
        link = Link(key or f"{role}-{self.serial}", role)
        self.staging.add(link)
        try:
            async with aio.timeout(22):
                await self.transport.start(link)
                for seq in (-3, -2):
                    ms, _ = await handshake(link.port)
                    if ms is None:
                        raise OSError("unverified")
                    link.sequence = seq - 1
                    link.sample(seq, ms, monotonic())
            self.emit("ready", instance=link.id, pool=role)
            return link
        except BaseException:
            await self.transport.close(link)
            raise
        finally:
            self.staging.discard(link)

    async def prepare(self, roles):
        tasks = [aio.create_task(self.create(p)) for p in roles]
        try:
            results = await aio.gather(*tasks, return_exceptions=True)
        except aio.CancelledError:
            for task in tasks:
                if task.done() and not task.cancelled() and task.exception() is None:
                    await self.transport.close(task.result())
            raise
        good = [l for l in results if isinstance(l, Link)]
        if len(good) != len(roles):
            await aio.gather(*(self.transport.close(l) for l in good))
            raise Failure(503, "warmup_failed")
        return good

    async def bootstrap(self, counts):
        roles = [p for p, n in counts.items() for _ in range(n)]
        results = await aio.gather(
            *(self.create(role) for role in roles), return_exceptions=True
        )
        for role, result in zip(roles, results, strict=True):
            if isinstance(result, Link):
                self.links.append(result)
            else:
                self.serial += 1
                missing = Link(f"{role}-{self.serial}", role)
                missing.failures = 3
                missing.failed_since = monotonic()
                missing.created -= 12
                self.links.append(missing)
                self.emit("warmup_failed", instance=missing.id, pool=role)
        self.balance()
        self.schedule(self.loop())

    async def probe(self, l, seq, epoch):
        ms = None
        if l.port and (not l.proc or l.proc.returncode is None):
            ms, _ = await handshake(l.port, 2.8)
        if epoch == self.network_epoch:
            l.sample(seq, ms, monotonic())
        return ms

    async def loop(self):
        seq = 0
        while True:
            start = monotonic()
            if self.offline:
                await aio.sleep(0.5)
                continue
            seq += 1
            epoch = self.network_epoch
            probes = {
                l: self.schedule(self.probe(l, seq, epoch))
                for l in self.links
                if not l.rebuilding
            }
            if probes:
                await aio.wait(probes.values(), timeout=0.75)
            if epoch != self.network_epoch:
                continue
            now = monotonic()
            for l, t in probes.items():
                if l not in self.links:
                    continue
                l.missed = 0 if t.done() and t.result() is not None else l.missed + 1
                l.rates_at(now)
                if l.proc and l.proc.returncode is not None:
                    l.failures = 3
                    l.confirmed = False
                if l.missed in (1, 3) or l.failures == 3:
                    self.emit("probe_timeout", instance=l.id, count=l.missed)
            self.balance()
            if not self.lock.locked():
                for l in list(self.links):
                    if l.draining and not l.flows:
                        self.links.remove(l)
                        self.schedule(self.transport.close(l))
                        self.emit("retired", instance=l.id)
                candidates = [l for l in self.links if repairable(l, now)]
                if candidates and now >= self.next_repair:
                    item = min(
                        candidates,
                        key=lambda l: (l.id == self.attempted, len(l.flows), l.created),
                    )
                    self.next_repair = now + 5
                    self.schedule(self.rebuild(item))
            await aio.sleep(max(0.01, 0.85 + start - monotonic()))

    def network(self, name):
        self.network_epoch += 1
        self.offline = name in ("offline", "sleep")
        self.emit("network", reason=name)
        self.next_repair = monotonic() + 4
        for l in self.links:
            l.failed_since = None
            l.failures = l.missed = l.slow = 0
            l.consecutive = 0

    async def listen_network(self, helper):
        while True:
            proc = None
            try:
                proc = await aio.create_subprocess_exec(
                    helper, stdout=aio.subprocess.PIPE
                )
                while line := await proc.stdout.readline():
                    self.network(line.decode().strip())
            except OSError:
                self.emit("network_helper_unavailable")
            finally:
                await stop(proc)
            await aio.sleep(5)

    async def rebuild(self, link, manual=False):
        async with self.lock:
            if (
                link not in self.links
                or link.draining
                or (not manual and not repairable(link, monotonic()))
            ):
                return
            self.attempted = link.id
            link.rebuilding = True
            self.emit("rebuild", instance=link.id)
            try:
                replacement = await self.create(link.role, link.id)
            except (OSError, TimeoutError):
                self.emit("rebuild_failed", instance=link.id)
                self.next_repair = monotonic() + 10
            else:
                replacement.role = link.role
                self.links[self.links.index(link)] = replacement
                if link.flows and (manual or not repairable_after_wait(link)):
                    link.draining = True
                    link.id += "-old-" + link.generation[:5]
                    self.links.append(link)
                else:
                    for task in list(link.flows):
                        task.cancel()
                    await self.transport.close(link)
            finally:
                link.rebuilding = False

    async def resize(self, counts, commit):
        async with self.lock:

            def grouped():
                return {
                    p: [l for l in self.links if l.role == p and not l.draining]
                    for p in counts
                }

            current = grouped()
            added = await self.prepare(
                [p for p, n in counts.items() for _ in range(n - len(current[p]))]
            )
            try:
                current = grouped()
                retiring = []
                for p, n in counts.items():
                    rows = sorted(
                        current[p],
                        key=lambda l: (l.state == "healthy", len(l.flows), l.selected),
                    )
                    retiring += rows[: max(0, len(rows) - n)]
                survivors = [
                    l for l in self.links if l not in retiring and not l.draining
                ] + added
                if any(
                    not any(l.role == p and l.state == "healthy" for l in survivors)
                    for p in counts
                ):
                    raise Failure(503, "pool_unverified")
                commit()
            except BaseException:
                await aio.gather(*(self.transport.close(l) for l in added))
                raise
            self.links.extend(added)
            for l in retiring:
                l.draining = True
                self.emit("draining", instance=l.id, count=len(l.flows))

    async def close(self):
        for s in self.servers.values():
            s.close()
        tasks = list(self.tasks | self.clients)
        for task in tasks:
            task.cancel()
        await aio.gather(*tasks, return_exceptions=True)
        await aio.gather(*(s.wait_closed() for s in self.servers.values()))
        await aio.gather(*(self.transport.close(l) for l in self.links))


def repairable_after_wait(link):
    return link.failures >= 3 and monotonic() - link.progress >= 30
