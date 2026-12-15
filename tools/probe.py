"""Run an isolated Mihomo instance against two local mock routes."""

import asyncio
import json
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from backend.engine import Engine
from backend.pool import Link
from backend.routing.policy import Rule
from tests.fixtures.lab import LOCAL, RESERVED, backend, listen, target

HOST = "same.example.test"
CLIENT = """
import socket, sys
with socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=4) as s:
    s.sendall(b'GET http://same.example.test/ HTTP/1.1\\r\\nHost: same.example.test\\r\\nConnection: close\\r\\n\\r\\n')
    sys.stdout.buffer.write(s.makefile('rb').read().split(b'\\r\\n\\r\\n', 1)[1])
"""


async def connections(path):
    async with asyncio.timeout(1):
        r, w = await asyncio.open_unix_connection(path)
        try:
            w.write(b"GET /connections HTTP/1.0\r\nHost: localhost\r\n\r\n")
            header, body = (await r.read()).split(b"\r\n\r\n", 1)
            if b" 200 " not in header:
                raise RuntimeError("controller unavailable")
            return [c["metadata"] for c in (json.loads(body)["connections"] or [])]
        finally:
            w.close()


async def client(*args):
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 5)
        if proc.returncode:
            raise RuntimeError(f"client exited {proc.returncode}")
        return out.decode().strip()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


@asynccontextmanager
async def via_engine(ai, general, integrated):
    if not integrated:
        yield ai, general
        return
    engine = Engine(lambda *args, **kw: None, None)
    engine.rules = [Rule("process", "curl", "ai")]
    for role, port in [("ai", ai), ("general", general)]:
        link = Link(role, role, port)
        link.sample(1, 10, 1)
        link.sample(2, 10, 2)
        engine.links.append(link)
    try:
        yield await engine.bind(process="curl"), await engine.bind()
    finally:
        engine.links.clear()
        await engine.close()


async def probe(binary, directory, classify, rounds=10, integrated=False):
    control = str(directory / "api.sock")
    observations = []
    after = []
    barrier = asyncio.Barrier(2)

    async def inspect(label, dest):
        if dest != (HOST, 80):
            raise OSError("unexpected request")
        await asyncio.wait_for(barrier.wait(), 2)
        start = perf_counter()
        rows = [m for m in await connections(control) if m.get("host") == HOST]
        observations.append(
            (
                len(rows),
                sum(bool(m.get("process") or m.get("processPath")) for m in rows),
                (perf_counter() - start) * 1000,
            )
        )
        await asyncio.wait_for(barrier.wait(), 2)

    async def inspect_after():
        await asyncio.wait_for(barrier.wait(), 2)
        rows = [m for m in await connections(control) if m.get("host") == HOST]
        after.append(
            [
                len(rows),
                sum(bool(m.get("process") or m.get("processPath")) for m in rows),
            ]
        )
        await asyncio.wait_for(barrier.wait(), 2)

    async with (
        listen(target) as t,
        listen(backend(t, "ai", inspect, inspect_after)) as a,
        listen(backend(t, "general", inspect, inspect_after)) as g,
        via_engine(a, g, integrated) as ingress,
    ):
        with socket.socket() as sock:
            sock.bind((LOCAL, 0))
            port = sock.getsockname()[1]
            if port in RESERVED:
                raise RuntimeError("reserved port")
        config = {
            "port": port,
            "allow-lan": False,
            "bind-address": LOCAL,
            "mode": "rule",
            "find-process-mode": "always",
            "external-controller-unix": control,
            "ipv6": False,
            "tun": {"enable": False},
            "dns": {"enable": False},
            "proxies": [
                {"name": name, "type": "socks5", "server": LOCAL, "port": p}
                for name, p in [("ai", ingress[0]), ("general", ingress[1])]
            ],
            "rules": (["PROCESS-NAME,curl,ai"] if classify else []) + ["MATCH,general"],
        }
        path = directory / "config.yaml"
        path.write_text(json.dumps(config))
        proc = await asyncio.create_subprocess_exec(
            binary,
            "-d",
            str(directory),
            "-f",
            str(path),
            cwd=directory,
            env={"HOME": str(directory), "PATH": "/usr/bin:/bin"},
            stdout=asyncio.subprocess.DEVNULL,
        )
        try:
            for _ in range(100):
                if proc.returncode is not None:
                    raise RuntimeError("isolated core exited during startup")
                if Path(control).exists():
                    await connections(control)
                    break
                await asyncio.sleep(0.03)
            else:
                raise TimeoutError("controller unavailable")
            results = []
            for _ in range(rounds):
                results.append(
                    await asyncio.gather(
                        client(
                            "/usr/bin/curl",
                            "-qfsS",
                            "--max-time",
                            "4",
                            "--noproxy",
                            "",
                            "--proxy",
                            f"http://{LOCAL}:{port}",
                            f"http://{HOST}/",
                        ),
                        client(sys.executable, "-I", "-c", CLIENT, str(port)),
                    )
                )
            if len(observations) != rounds * 2 or len(after) != rounds * 2:
                raise RuntimeError("missing or repeated requests")
            return {
                "classification": classify,
                "curl_python": results,
                "before_connect_reply": observations,
                "after_connect_reply": after,
            }
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 2)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()


async def main():
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    for classify in [False, True]:
        with TemporaryDirectory(prefix="tp-", dir="/tmp") as tmp:
            data = await probe(
                binary, Path(tmp), classify, integrated="--integrated" in sys.argv
            )
            print(json.dumps(data), flush=True)
            expected = ["ai" if classify else "general", "general"]
            if any(pair != expected for pair in data["curl_python"]):
                raise SystemExit("route mismatch")


if __name__ == "__main__":
    asyncio.run(main())
