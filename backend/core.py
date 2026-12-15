"""Single configuration writer. Live transport requires a private launch profile."""

import asyncio
import json
import secrets
import signal
import time
from collections import deque

from .engine import SSH, Engine
from .routing.policy import decide
from .runtime import (
    Action,
    Apply,
    Cursor,
    Failure,
    Pools,
    Preview,
    Route,
    Settings,
    save,
)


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
        self.engine = None
        self.active = None
        self.root = root
        self.entry = None
        self.profile = {}
        self.state.setdefault("settings", Settings().model_dump())
        self.state.setdefault("history", [])
        self.settings = Settings.model_validate(self.state["settings"])
        for job in self.state["jobs"].values():
            if job["state"] == "staging":
                job.update(state="rolled_back", error="restart")
                save(self.path, self.state)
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

    @property
    def mode(self):
        return "managed" if self.engine else "simulation"

    def attach(self, engine):
        self.engine = engine
        engine.rules = [r.rule() for r in self.settings.rules if r.enabled]
        engine.weights = self.settings.weights

    def config(self):
        return {k: self.state[k] for k in ("version", "pools", "settings")}

    def remember(self, job):
        jobs = dict(list(self.state["jobs"].items())[-255:])
        jobs[job["id"]] = job
        return jobs

    def commit(self, job, spec):
        updated = {
            "version": job["version"],
            "pools": spec.pools.model_dump(),
            "settings": (spec.settings or self.settings).model_dump(),
            "history": (self.state["history"] + [self.config()])[-10:],
            "jobs": self.remember(job),
        }
        try:
            save(self.path, updated)
        except OSError as exc:
            raise Failure(503, "state_not_saved") from exc
        self.state = updated
        self.settings = Settings.model_validate(updated["settings"])
        if self.engine:
            self.attach(self.engine)
        self.slots = self.reconcile(self.slots)
        self.pending.pop(job["preview_id"], None)
        self.emit("configuration_" + job["state"], version=job["version"])

    async def stage(self, job, spec):
        try:
            await self.engine.resize(
                spec.pools.model_dump(),
                lambda: self.commit({**job, "state": "applied"}, spec),
            )
        except Exception as exc:
            job.update(state="rolled_back", error=getattr(exc, "code", "stage_failed"))
            self.emit("configuration_rollback", reason=job["error"])
            try:
                save(self.path, self.state)
            except OSError:
                self.emit("persistence_error")
        finally:
            self.active = None

    def dispatch(self, op, data):
        if op == "handoff":
            raise Failure(400, "async_only")
        if op == "history":
            return self.state["history"]
        if op == "flows":
            return [
                dict(f, instance=l.id)
                for l in (self.engine.links if self.engine else [])
                for f in l.flows.values()
            ][:1000]
        if op == "action":
            a = Action.model_validate(data)
            if (
                not self.engine
                or not a.confirm
                or self.active
                or self.engine.lock.locked()
            ):
                raise Failure(409, "unavailable")
            l = next(
                (
                    x
                    for x in self.engine.links
                    if x.id == a.id and x.generation == a.generation
                ),
                None,
            )
            if not l or len(l.flows) != a.count:
                raise Failure(409, "instance_changed")
            if a.action == "rebuild" and not l.draining:
                self.engine.schedule(self.engine.rebuild(l, True))
            elif a.action == "force" and l.draining:
                for task in list(l.flows):
                    task.cancel()
                self.emit("forced", instance=l.id, count=a.count)
            else:
                raise Failure(409, "invalid_action")
            return {"accepted": True}
        if op == "status":
            return {
                "mode": self.mode,
                "version": self.state["version"],
                "pools": self.state["pools"],
                "instances": [l.info(self.engine.weights) for l in self.engine.links]
                if self.engine
                else list(self.slots.values()),
                "settings": self.state["settings"],
                "entry": self.entry,
                "processes": list(self.profile.get("processes", {})),
                "latest": next(reversed(self.state["jobs"].values()), None),
                "epoch": self.epoch,
                "seq": self.sequence,
                "monitor_recent": time.monotonic() - self.monitor_at < 3,
            }
        if op == "route":
            route = Route.model_validate(data)
            pool, reason = decide(
                route.host,
                route.process,
                [
                    r.rule()
                    for r in (
                        route.rules if route.rules is not None else self.settings.rules
                    )
                    if r.enabled
                ],
            )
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
                "mode": self.mode,
                "peak": sum(max(n, after[k]) for k, n in before.items())
                + sum(l.draining for l in (self.engine.links if self.engine else [])),
                "version": spec.version,
                "before_settings": self.state["settings"],
                "after_settings": (spec.settings or self.settings).model_dump(),
                "connections": sum(
                    len(l.flows)
                    for l in (self.engine.links if self.engine else [])
                    if before[l.role] > after[l.role]
                ),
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
            if self.active:
                raise Failure(409, "busy")
            if self.engine:
                if sum(spec.pools.model_dump().values()) > self.profile.get(
                    "limit", 12
                ):
                    raise Failure(422, "capacity_limit")
                job["state"] = "staging"
                updated = {**self.state, "jobs": self.remember(job)}
                try:
                    save(self.path, updated)
                except OSError as exc:
                    raise Failure(503, "state_not_saved") from exc
                self.state = updated
                self.active = self.engine.schedule(self.stage(job, spec))
            else:
                self.commit(job, spec)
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

    async def handoff(self):
        # Only accessible on the owner-only Unix socket, never the Web API.
        port = self.profile.get("handoff")
        if not self.engine or not port or self.entry == port:
            raise Failure(409, "unavailable")
        old = self.engine.servers.pop(None)
        try:
            await self.engine.bind(port)
        except OSError as exc:
            self.engine.servers[None] = old
            raise Failure(409, "port_busy") from exc
        old.close()
        self.entry = port
        self.emit("handoff", port=port)
        return {"entry": port}

    async def handle(self, reader, writer):
        try:
            async with asyncio.timeout(2):
                try:
                    op, data = json.loads(await reader.readline())
                    if not isinstance(data, dict):
                        raise TypeError
                    reply = {
                        "data": await self.handoff()
                        if op == "handoff"
                        else self.dispatch(op, data)
                    }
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
    profile = root / "launch.json"
    if profile.exists():
        core.profile = cfg = json.loads(profile.read_text())
        engine = Engine(core.emit, SSH(cfg))
        core.attach(engine)
    sock = root / "core.sock"
    if sock.is_socket():
        sock.unlink()
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        if core.engine:
            await engine.bootstrap(core.state["pools"])
            core.entry = await engine.bind(cfg.get("entry", 0))
            for process, port in cfg.get("processes", {}).items():
                await engine.bind(port, process)
            if cfg.get("network_helper"):
                engine.schedule(engine.listen_network(cfg["network_helper"]))
        async with await asyncio.start_unix_server(
            core.handle, str(sock), limit=262144
        ) as server:
            await server.serve_forever()
    except asyncio.CancelledError:
        pass
    finally:
        if core.engine:
            await core.engine.close()
        loop.remove_signal_handler(signal.SIGTERM)
