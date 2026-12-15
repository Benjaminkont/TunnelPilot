"""M2 control-plane simulator. No tunnel creation or production listeners."""

import asyncio
import json
import secrets
import time
from collections import deque

from .routing.policy import decide
from .runtime import Apply, Cursor, Failure, Pools, Preview, Route, save


class Core:
    def __init__(self, root):
        self.path = root / "state.json"
        self.state = (
            json.loads(self.path.read_text())
            if self.path.exists()
            else {
                "version": 0,
                "pools": {"ai": 1, "general": 1, "standby": 1},
                "jobs": {},
            }
        )
        Pools.model_validate(self.state["pools"])
        self.epoch = secrets.token_hex(12)
        self.slots = self.reconcile({})
        self.sequence = 0
        self.events = deque(maxlen=256)
        self.pending = {}
        self.monitor_at = float("-inf")
        self.emit("core_started")

    def emit(self, kind, **fields):
        self.sequence += 1
        self.events.append(dict(seq=self.sequence, at=time.time(), kind=kind, **fields))

    def reconcile(self, previous):
        slots = {}
        for pool, count in self.state["pools"].items():
            for index in range(1, count + 1):
                key = f"{pool}-{index}"
                slots[key] = previous.get(key) or {
                    "id": key,
                    "generation": secrets.token_hex(12),
                    "pool": pool,
                    "state": "simulated",
                }
        return slots

    def dispatch(self, op, data):
        if op == "status":
            return {
                "mode": "simulation",
                "version": self.state["version"],
                "pools": self.state["pools"],
                "instances": list(self.slots.values()),
                "epoch": self.epoch,
                "seq": self.sequence,
                "monitor_recent": time.monotonic() - self.monitor_at < 3,
            }
        if op == "route":
            route = Route.model_validate(data)
            pool, reason = decide(route.host, route.process)
            self.emit("route_simulated", pool=pool, reason=reason)
            return {"pool": pool, "reason": reason}
        if op == "preview":
            spec = Preview.model_validate(data)
            if spec.version != self.state["version"]:
                raise Failure(409, "stale_version")
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            if len(self.pending) >= 128:
                raise Failure(429, "preview_limit")
            key = secrets.token_hex(16)
            self.pending[key] = (now + 300, spec)
            before, after = self.state["pools"], spec.pools.model_dump()
            return {
                "preview_id": key,
                "before": before,
                "after": after,
                "mode": "simulation",
                "peak": sum(max(n, after[k]) for k, n in before.items()),
            }
        if op == "apply":
            req = Apply.model_validate(data)
            old = self.state["jobs"].get(req.request_id)
            if old:
                if old["preview_id"] != req.preview_id:
                    raise Failure(409, "request_id_conflict")
                return old
            expires, spec = self.pending.get(req.preview_id, (0, None))
            if time.monotonic() >= expires:
                raise Failure(409, "preview_expired")
            if spec.version != self.state["version"]:
                raise Failure(409, "stale_version")
            job = {
                "id": req.request_id,
                "preview_id": req.preview_id,
                "version": spec.version + 1,
                "state": "simulated",
            }
            jobs = dict(list(self.state["jobs"].items())[-255:])
            jobs[req.request_id] = job
            updated = {
                "version": job["version"],
                "pools": spec.pools.model_dump(),
                "jobs": jobs,
            }
            try:
                save(self.path, updated)
            except OSError as exc:
                raise Failure(503, "state_not_saved") from exc
            self.state = updated
            self.slots = self.reconcile(self.slots)
            self.pending.pop(req.preview_id)
            self.emit("configuration_simulated", version=job["version"])
            return job
        if op == "job":
            job = self.state["jobs"].get(data["id"])
            if not job:
                raise Failure(404, "unknown_job")
            return job
        if op == "heartbeat":
            self.monitor_at = time.monotonic()
            return {}
        if op == "events":
            cur = Cursor.model_validate(data)
            reset = (
                cur.epoch != self.epoch
                or cur.after > self.sequence
                or cur.after < self.events[0]["seq"] - 1
            )
            rows = [e for e in self.events if reset or e["seq"] > cur.after][:64]
            return {
                "epoch": self.epoch,
                "reset": reset,
                "events": rows,
                "after": rows[-1]["seq"] if rows else cur.after,
            }
        raise Failure(400, "unknown_operation")

    async def handle(self, reader, writer):
        try:
            async with asyncio.timeout(2):
                try:
                    op, data = json.loads(await reader.readline())
                    if not isinstance(data, dict):
                        raise TypeError
                    reply = {"data": self.dispatch(op, data)}
                except Failure as exc:
                    reply = {"error": exc.code, "status": exc.status}
                except (TypeError, KeyError, ValueError, RecursionError):
                    reply = {"error": "invalid_message", "status": 400}
                writer.write(json.dumps(reply).encode() + b"\n")
                await writer.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()


async def run(root):
    core = Core(root)
    sock = root / "core.sock"
    if sock.is_socket():
        sock.unlink()
    async with await asyncio.start_unix_server(
        core.handle, str(sock), limit=8192
    ) as server:
        await server.serve_forever()
