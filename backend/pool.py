"""Single-writer allocation policy. Slot ownership is independent of live flows."""

import math
import secrets
from collections import deque
from dataclasses import dataclass, field
from statistics import pstdev
from time import monotonic

BUSINESS = ("ai", "general")
DEFAULT_WEIGHTS = {"ai": [35, 20, 25, 10, 10], "general": [15, 10, 20, 25, 30]}


@dataclass(eq=False)
class Link:
    id: str
    role: str
    port: int = 0
    generation: str = field(default_factory=lambda: secrets.token_hex(10))
    proc: object = None
    flows: dict = field(default_factory=dict)
    history: deque = field(default_factory=lambda: deque(maxlen=20))
    latency: deque = field(default_factory=lambda: deque(maxlen=5))
    missed: int = 0
    failures: int = 0
    slow: int = 0
    consecutive: int = 0
    confirmed: bool = False
    sequence: int = -1
    created: float = field(default_factory=monotonic)
    progress: float = field(default_factory=monotonic)
    failed_since: float | None = None
    draining: bool = False
    rebuilding: bool = False
    rx: int = 0
    tx: int = 0
    rates: list = field(default_factory=lambda: [0, 0])
    last: tuple = field(default_factory=lambda: (monotonic(), 0, 0))
    selected: int = 0
    transport: dict = field(default_factory=dict)

    @property
    def state(self):
        if self.draining:
            return "draining"
        if self.rebuilding:
            return "rebuilding"
        if self.failures >= 3 or self.missed >= 5:
            return "down"
        if not self.confirmed:
            return "warming"
        if self.slow >= 3 or self.missed >= 3:
            return "degraded"
        return "healthy"

    def sample(self, seq, ms, now):
        if seq <= self.sequence:
            return
        self.sequence = seq
        self.history.append(ms is not None)
        if ms is None:
            self.failures += 1
            self.consecutive = 0
            if self.failures >= 3:
                self.confirmed = False
                if self.failed_since is None:
                    self.failed_since = now
            return
        self.failed_since = None
        self.failures = 0
        self.consecutive += 1
        self.confirmed |= self.consecutive >= 2
        self.slow = self.slow + 1 if ms >= 1000 else 0
        self.latency.append(ms)

    def rates_at(self, now):
        start, rx, tx = self.last
        duration = max(now - start, 0.01)
        self.rates = [
            round((self.rx - rx) / duration),
            round((self.tx - tx) / duration),
        ]
        self.last = (now, self.rx, self.tx)

    @property
    def ms(self):
        return round(sum(self.latency) / len(self.latency), 1) if self.latency else None

    @property
    def jitter(self):
        return round(pstdev(self.latency), 1) if len(self.latency) > 1 else None

    def score(self, weights):
        # Fixed saturating cost scales keep a busy outlier from shifting every peer.
        costs = [
            (self.ms or 0) / 1000 if self.latency else 0.5,
            self.jitter / 400 if self.jitter is not None else 0.5,
            self.history.count(False) / len(self.history) if self.history else 0.5,
            len(self.flows) / 32,
            sum(self.rates) / (8 * 1024**2),
        ]
        return round(
            100 - sum(w * min(1, x) for w, x in zip(weights, costs, strict=True)), 2
        )

    def info(self, weights):
        return {
            "id": self.id,
            "generation": self.generation,
            "pool": self.role,
            "port": self.port,
            "pid": self.proc.pid if self.proc else None,
            "state": self.state,
            "ms": self.ms,
            "jitter": self.jitter,
            "failures": self.failures,
            "failureRate": self.history.count(False) / len(self.history)
            if self.history
            else 0.5,
            "connections": len(self.flows),
            "serving": sorted({f["pool"] for f in self.flows.values()}),
            "rx": self.rx,
            "tx": self.tx,
            "rates": self.rates,
            "scores": {p: self.score(weights[p]) for p in BUSINESS},
            "age": round(monotonic() - self.created),
            "transport": self.transport,
        }


class Allocator:
    def __init__(self, emit):
        self.links = []
        self.emit = emit
        self.weights = DEFAULT_WEIGHTS
        self.counter = 0
        self.borrow = {}
        self.strategy = "score"

    def balance(self):
        # Swap roles, not sockets. A recovered link becomes the new standby.
        for quality in ("healthy", "degraded"):
            while True:
                reserves = [
                    l for l in self.links if l.role == "standby" and l.state == quality
                ]
                if not reserves:
                    break

                def priority(p):
                    owned = [l for l in self.links if l.role == p]
                    return (
                        sum(l.state == "healthy" for l in owned),
                        sum(l.state in ("healthy", "degraded") for l in owned),
                        -sum(len(l.flows) for l in owned),
                    )

                best = max(reserves, key=lambda l: l.score(self.weights["ai"]))
                candidates = []
                for role in sorted(BUSINESS, key=priority):
                    for l in self.links:
                        if l.role != role:
                            continue
                        if l.state == "down" or (
                            l.state == "warming" and l.failures > 0
                        ):
                            candidates.append(l)
                        elif (
                            l.state == "degraded"
                            and quality == "healthy"
                            and (
                                l.missed >= 3
                                or (
                                    l.ms
                                    and best.ms is not None
                                    and best.ms <= min(l.ms * 0.7, l.ms - 300)
                                )
                            )
                        ):
                            candidates.append(l)
                    if candidates:
                        break
                if not candidates:
                    break
                old = min(candidates, key=lambda l: l.state != "down")
                best.role, old.role = old.role, best.role
                self.emit(
                    "takeover",
                    pool=best.role,
                    previous=old.id,
                    instance=best.id,
                    quality=quality,
                )

    def choose(self, pool, exclude=()):
        links = [l for l in self.links if l not in exclude]
        for quality in ("healthy", "degraded"):
            valid = [l for l in links if l.state == quality]
            own = [l for l in valid if l.role == pool]
            standby = [l for l in valid if l.role == "standby"]
            choices = own or standby or valid
            if choices:
                break
        else:
            return None
        if self.strategy == "score":
            weights = self.weights[pool]
            scores = {l: l.score(weights) for l in choices}
            top = max(scores.values())
            choices = [l for l in choices if scores[l] >= top - 0.5]
        link = min(choices, key=lambda l: l.selected)
        self.counter += 1
        link.selected = self.counter
        borrowed = link.role if link.role != pool else None
        if self.borrow.get(pool) != borrowed:
            self.borrow[pool] = borrowed
            self.emit(
                "borrow" if borrowed else "independent", pool=pool, instance=link.id
            )
        return link


def repairable(link, now, grace=30):
    if link.draining or link.rebuilding:
        return False
    if link.proc and link.proc.returncode is not None:
        return True
    return (
        link.failures >= 3
        and link.failed_since is not None
        and (not link.flows or now - max(link.failed_since, link.progress) >= grace)
        and now - link.created >= 12
        and math.isfinite(now)
    )
