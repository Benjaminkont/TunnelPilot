import asyncio
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from backend.core import Core
from backend.runtime import Failure, call


class Services(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.children = {}
        self.start("core")
        self.start("monitor")
        self.start("api")
        self.client = httpx.Client(trust_env=False, timeout=2)
        self.addCleanup(self.client.close)
        self.wait(lambda: self.get("/status").json()["monitor_recent"])

    def start(self, role):
        child = subprocess.Popen(
            [sys.executable, "-m", "backend", role, "--runtime", str(self.root)]
        )
        self.children[role] = child
        self.addCleanup(self.stop, role)

    def stop(self, role):
        child = self.children.pop(role, None)
        if child is not None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

    def wait(self, check):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            for role, child in self.children.items():
                self.assertIsNone(child.poll(), role)
            try:
                if check():
                    return
            except (OSError, KeyError, httpx.TransportError, sqlite3.OperationalError):
                pass
            time.sleep(0.08)
        self.fail("service did not reach expected state")

    def get(self, path, body=None, **headers):
        cfg = json.loads((self.root / "api.json").read_text())
        self.base = cfg["url"] + "/api/v1"
        self.headers = {"Authorization": "Bearer " + cfg["token"]}
        return self.client.request(
            "POST" if body is not None else "GET",
            self.base + path,
            headers=self.headers | headers,
            json=body,
        )

    def test_browser_session(self):
        ticket = self.get("/ticket", {}).json()
        first = self.client.post(self.base + "/session", json=ticket)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(
            self.client.post(self.base + "/session", json=ticket).status_code, 403
        )
        session = first.json()["session"]
        self.assertEqual(
            self.get("/status", Authorization="Session " + session).status_code, 200
        )
        with connect(
            self.base.replace("http:", "ws:") + "/events",
            subprotocols=["tunnelpilot", session],
            proxy=None,
        ) as ws:
            self.assertEqual(
                json.loads(ws.recv(timeout=2))["events"][0]["kind"], "core_started"
            )

    def test_access(self):
        self.assertEqual(self.get("/status", Authorization="").status_code, 403)
        self.assertEqual(
            self.get("/status", Origin="https://example.test").status_code, 403
        )
        self.assertEqual(self.get("/status", Host="example.test").status_code, 403)
        self.assertEqual(
            self.get("/changes/apply", {}, Authorization="").status_code, 403
        )
        self.assertEqual(
            self.get(
                "/changes/preview",
                {"version": 0, "pools": {"ai": 1, "general": 1, "standby": 0}},
            ).status_code,
            422,
        )
        with (
            self.assertRaises(InvalidStatus),
            connect(self.base.replace("http:", "ws:") + "/events", proxy=None),
        ):
            self.fail("unauthenticated websocket")
        for file in ("api.json", "core.sock", "monitor.sqlite"):
            self.assertEqual((self.root / file).stat().st_mode & 0o077, 0)

    def test_apply_and_recovery(self):
        preview = {"version": 0, "pools": {"ai": 2, "general": 2, "standby": 2}}

        def draft():
            return self.get("/changes/preview", preview).json()["preview_id"]

        first, second = draft(), draft()
        self.assertEqual(self.get("/status").json()["version"], 0)
        payload = {"preview_id": first, "request_id": "once"}
        job = self.get("/changes/apply", payload).json()
        self.assertEqual(job["version"], 1)
        self.assertEqual(self.get("/changes/apply", payload).json(), job)
        self.assertEqual(
            self.get("/changes/apply", payload | {"preview_id": second}).status_code,
            409,
        )
        self.assertEqual(
            self.get(
                "/changes/apply", {"preview_id": second, "request_id": "late"}
            ).json()["error"],
            "stale_version",
        )
        self.stop("core")
        self.assertEqual(self.get("/status").status_code, 503)
        self.start("core")
        self.wait(lambda: self.get("/status").json()["monitor_recent"])
        self.assertEqual(self.get("/jobs/once").json(), job)
        self.assertEqual(self.get("/changes/apply", payload).json(), job)
        self.assertEqual(
            self.get(
                "/changes/preview",
                {"version": 1, "pools": {"ai": 4, "general": 1, "standby": 3}},
            ).json()["peak"],
            9,
        )

    def test_isolation(self):
        def route():
            self.assertEqual(
                asyncio.run(call(self.root, "route", host="chatgpt.com"))["pool"], "ai"
            )

        with closing(sqlite3.connect(self.root / "monitor.sqlite")) as db:
            db.execute("BEGIN EXCLUSIVE")
            route()
            self.wait(lambda: not self.get("/status").json()["monitor_recent"])
            route()
            db.rollback()
            self.wait(lambda: self.get("/status").json()["monitor_recent"])
        self.stop("api")
        route()
        self.stop("monitor")
        route()
        self.start("api")
        self.wait(
            lambda: (
                self.get("/routes/preview", {"host": "example.test"}).json()["pool"]
                == "general"
            )
        )
        self.start("monitor")

        def caught_up():
            with closing(sqlite3.connect(self.root / "monitor.sqlite")) as db:
                return db.execute("SELECT count(*) FROM events").fetchone()[0] >= 6

        self.wait(caught_up)

    def test_websocket_resume(self):
        url = self.base.replace("http:", "ws:") + "/events"
        with connect(url, additional_headers=self.headers, proxy=None) as ws:
            batch = json.loads(ws.recv(timeout=2))
            self.assertTrue(batch["reset"])
        self.get("/routes/preview", {"host": "example.test"})
        with connect(
            url + f"?epoch={batch['epoch']}&after={batch['after']}",
            additional_headers=self.headers,
            proxy=None,
        ) as ws:
            replay = json.loads(ws.recv(timeout=2))
            self.assertFalse(replay["reset"])
            self.assertEqual(replay["events"][0]["pool"], "general")
            self.assertNotIn("example.test", str(replay))


class Contract(unittest.TestCase):
    def test_instance_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(Path(tmp))
            first = core.slots["ai-1"]["generation"]
            for version, count in enumerate([2, 1, 2]):
                draft = core.dispatch(
                    "preview",
                    {
                        "version": version,
                        "pools": {"ai": count, "general": 1, "standby": 1},
                    },
                )
                core.dispatch(
                    "apply",
                    {"preview_id": draft["preview_id"], "request_id": str(version)},
                )
                self.assertEqual(core.slots["ai-1"]["generation"], first)
                if version == 0:
                    removed = core.slots["ai-2"]["generation"]
            self.assertNotEqual(core.slots["ai-2"]["generation"], removed)

    def test_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(Path(tmp))
            for _ in range(270):
                core.emit("sample")
            batch = core.dispatch("events", {"epoch": core.epoch, "after": 1})
            self.assertTrue(batch["reset"])
            self.assertEqual(len(batch["events"]), 64)

    def test_failed_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(Path(tmp))
            draft = core.dispatch(
                "preview",
                {"version": 0, "pools": {"ai": 2, "general": 1, "standby": 1}},
            )
            with (
                patch("backend.core.save", side_effect=OSError),
                self.assertRaises(Failure),
            ):
                core.dispatch(
                    "apply", {"preview_id": draft["preview_id"], "request_id": "x"}
                )
            self.assertEqual(core.state["version"], 0)
