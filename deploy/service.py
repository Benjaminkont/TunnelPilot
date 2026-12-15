"""macOS launchd handoff. Only acts on the explicitly supplied private profile."""

import argparse
import asyncio
import json
import os
import plistlib
import runpy
import shutil
import signal
import subprocess as sp
import sys
import time
from pathlib import Path

from backend.runtime import Failure, call, private_dir, save
from backend.socks import upstream

GUI = f"gui/{os.getuid()}"
AGENTS = Path.home() / "Library/LaunchAgents"
ROLES = ("core", "monitor", "api")


def run(*args, check=True):
    return sp.run(args, capture_output=True, text=True, timeout=12, check=check)


def loaded(label):
    return (
        run("/bin/launchctl", "print", GUI + "/" + label, check=False).returncode == 0
    )


def listeners(port):
    return set(
        run(
            "/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN", check=False
        ).stdout.split()
    )


def owns(label, port):
    result = run("/bin/launchctl", "print", GUI + "/" + label, check=False)
    ids = listeners(port)
    return len(ids) == 1 and any(
        l.strip() == "pid = " + next(iter(ids)) for l in result.stdout.splitlines()
    )


def wait(fn, title, seconds=15):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            if fn():
                return
        except (OSError, Failure, ValueError, TimeoutError):
            pass
        time.sleep(0.2)
    raise TimeoutError(title)


def unload(label):
    if loaded(label):
        run("/bin/launchctl", "bootout", GUI + "/" + label)
        wait(lambda: not loaded(label), "unload")


def start(path):
    run("/bin/launchctl", "bootstrap", GUI, str(path))


async def verify(port, hosts):
    async def probe(host):
        raw = host.encode("ascii")
        packet = bytes([5, 1, 0, 3, len(raw)]) + raw + bytes([1, 187])
        async with asyncio.timeout(7):
            _, w, reply = await upstream(port, packet)
            try:
                if reply[1]:
                    raise OSError("SOCKS target refused")
            finally:
                w.close()
                await w.wait_closed()

    await asyncio.gather(*(probe(h) for h in hosts))


class Service:
    def __init__(self, root):
        self.root = root
        self.cfg = json.loads((root / "deploy.json").read_text())
        self.profile = root / "launch.json"
        self.data = json.loads(self.profile.read_text())
        self.old = Path(self.cfg["previous"])
        self.label = plistlib.loads(
            self.old.read_bytes()
            if self.old.exists()
            else (root / "previous.plist").read_bytes()
        )["Label"]
        self.entry = self.data["handoff"]
        self.base = self.cfg["prefix"]
        if (
            not self.base.startswith("local.tunnelpilot.")
            or "/" in self.base
            or self.old.parent != AGENTS
        ):
            raise ValueError("unexpected deployment names")
        self.capture = Path(self.data["capture"]) if self.data.get("capture") else None

    def note(self, event):
        print(event, flush=True)
        save(self.root / "phase.json", {"event": event, "at": time.time()})

    def status(self):
        return asyncio.run(call(self.root, "status"))

    def healthy(self):
        s = self.status()
        return (
            s["monitor_recent"]
            and all(l["state"] == "healthy" for l in s["instances"])
            and all(loaded(self.base + r) for r in ROLES)
            and owns(self.base + "core", s["entry"])
        )

    def check_route(self):
        if not self.capture:
            return
        mod = runpy.run_path(str(self.capture))
        if (
            not mod["LocalConfig"]().check()["ok"]
            or mod["active_clash"]().get("relay_selected") is not True
        ):
            raise RuntimeError("original route unavailable")

    def recorder(self):
        if not self.capture:
            return None
        for pid in run(
            "/usr/sbin/lsof", "-t", self.cfg["capture_lock"], check=False
        ).stdout.split():
            cmd = run(
                "/bin/ps", "-p", pid, "-o", "command=", check=False
            ).stdout.strip()
            if " " + str(self.capture) + " " in cmd + " " and "--once" not in cmd:
                return int(pid)
        return None

    def agent(self, role):
        label = self.base + role
        path = AGENTS / (label + ".plist")
        spec = dict(
            Label=label,
            ProgramArguments=[
                sys.executable,
                "-m",
                "backend",
                role,
                "--runtime",
                str(self.root),
            ],
            WorkingDirectory=str(Path(__file__).resolve().parents[1]),
            RunAtLoad=True,
            KeepAlive=True,
            ThrottleInterval=4,
            ExitTimeOut=12,
            ProcessType="Background",
            StandardOutPath="/dev/null",
            StandardErrorPath=str(self.root / (role + ".log")),
        )
        return path, plistlib.dumps(spec)

    def stage(self):
        if not self.old.exists() or not owns(self.label, self.entry):
            raise RuntimeError("previous owner missing")
        self.check_route()
        if self.capture and not self.recorder():
            raise RuntimeError("recorder not running")
        if any(loaded(self.base + r) or self.agent(r)[0].exists() for r in ROLES):
            raise RuntimeError("new jobs already present")
        shutil.copy2(self.old, self.root / "previous.plist")
        self.note("staging")
        try:
            for role in ROLES:
                path, content = self.agent(role)
                (self.root / path.name).write_bytes(content)
                start(self.root / path.name)
            wait(self.healthy, "warmup", 42)
            port = self.status()["entry"]
            asyncio.run(verify(port, self.cfg["hosts"]))
            self.note("staged")
        except BaseException:
            self.rollback()
            raise

    def switch(self):
        if json.loads((self.root / "phase.json").read_text())["event"] != "staged":
            raise RuntimeError("stage first")
        if not self.healthy() or not owns(self.label, self.entry):
            raise RuntimeError("not ready")
        if self.old.read_bytes() != (self.root / "previous.plist").read_bytes():
            raise RuntimeError("old job changed")
        self.check_route()
        asyncio.run(verify(self.status()["entry"], self.cfg["hosts"]))
        self.note("switching")
        try:
            before = time.monotonic()
            unload(self.label)
            wait(lambda: not listeners(self.entry), "release", 6)
            result = asyncio.run(call(self.root, "handoff"))
            if result["entry"] != self.entry or not owns(
                self.base + "core", self.entry
            ):
                raise RuntimeError("new owner not verified")
            print("bind_seconds", round(time.monotonic() - before, 3), flush=True)
            self.data["entry"] = self.entry
            save(self.profile, self.data)
            asyncio.run(verify(self.entry, self.cfg["hosts"]))
            wait(self.healthy, "unstable")
            self.check_route()
            if self.cfg.get("inject_failure"):
                raise RuntimeError("injected verification failure")
            for role in ROLES:
                path, content = self.agent(role)
                with path.open("xb") as file:
                    file.write(content)
            if self.old.read_bytes() != (self.root / "previous.plist").read_bytes():
                raise RuntimeError("old job changed")
            self.old.unlink()
            if self.capture:
                pid = self.recorder()
                if pid:
                    os.kill(pid, signal.SIGTERM)
                    wait(lambda: not self.recorder(), "capture shutdown", 16)
            self.note("committed")
        except BaseException:
            self.rollback()
            raise

    def rollback(self):
        if not (self.root / "previous.plist").exists():
            raise RuntimeError("no backup")
        self.note("restoring")
        for role in ("core", "api", "monitor"):
            path, content = self.agent(role)
            if loaded(self.base + role):
                printed = run(
                    "/bin/launchctl", "print", GUI + "/" + self.base + role
                ).stdout
                if str(self.root) not in printed:
                    raise RuntimeError("unrelated service")
                unload(self.base + role)
            if path.exists() and path.read_bytes() == content:
                path.unlink()
        if not self.old.exists():
            shutil.copy2(self.root / "previous.plist", self.old)
        if not loaded(self.label):
            wait(lambda: not listeners(self.entry), "port occupied")
            start(self.old)
        wait(lambda: owns(self.label, self.entry), "restore original listener", 28)
        self.data["entry"] = 0
        save(self.profile, self.data)
        if self.capture and not self.recorder():
            sp.Popen(
                [self.cfg["capture_python"], str(self.capture), "--capture-now"],
                start_new_session=True,
                stdin=sp.DEVNULL,
                stdout=sp.DEVNULL,
                stderr=sp.DEVNULL,
            )
            wait(self.recorder, "restore capture")
        self.check_route()
        asyncio.run(verify(self.entry, self.cfg["hosts"]))
        self.note("restored")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("runtime")
    parser.add_argument("action", choices=["stage", "switch", "rollback"])
    args = parser.parse_args()
    with private_dir(args.runtime, "deploy") as directory:
        service = Service(directory)
        getattr(service, args.action)()
