"""Fast failures redirect only. Destructive recovery needs separate evidence."""

from collections import deque
from dataclasses import dataclass, field


@dataclass
class Health:
    fail: int = 0
    good: int = 0
    last_fast: float = -100
    last_ok: float = -100
    last_seq: int = -1
    hard: int = 0
    ms: float | None = None
    stage: str = "starting"
    slow: deque = field(default_factory=lambda: deque(maxlen=3))

    def fast(self, ok, now):
        self.good = self.good + 1 if ok else 0
        self.fail = 0 if ok else self.fail + 1
        self.last_fast = now

    def result(self, seq, ms, stage, now):
        # Delayed completions must never overwrite newer evidence.
        if seq <= self.last_seq:
            return
        self.last_seq = seq
        self.ms, self.stage = ms, stage
        if ms is None:
            self.slow.clear()
            self.hard += 1
        else:
            self.last_ok, self.hard = now, 0
            self.slow.append(ms)

    def stable(self, now):
        if self.hard or now - self.last_ok >= 2.2:
            return False
        return (self.good >= 2 and now - self.last_fast < 1.9) or (
            len(self.slow) >= 2 and self.hard == 0 and now - self.last_ok < 2.2
        )

    def dead(self, now):
        return self.hard >= 3 and self.fail >= 3 and now - self.last_ok > 3.5


def choose(primary, other, now):
    if not other.stable(now):
        return None
    if (
        primary.fail >= 3
        and now - primary.last_ok >= 2.5
        and other.good >= 2
        and now - other.last_fast < 1.9
    ):
        return "fast_timeout"
    if primary.dead(now):
        return "degraded"
    a, b = primary.slow, other.slow
    if (
        len(a) == len(b) == 3
        and now - primary.last_ok < 2.2
        and all(x >= 1000 and x - y >= 300 and y <= x * 0.7 for x, y in zip(a, b))
    ):
        return "sustained_latency"
    return None


def rebuild_order(links, active, now, attempted):
    # Called only for a common failure. A flow with actual progress is protected.
    options = [
        i
        for i, x in enumerate(links)
        if x.health.dead(now) and (not x.flows or now - x.progress > 30)
    ]
    if not options:
        return None
    return min(
        options, key=lambda i: (i == attempted, len(links[i].flows), i == active)
    )
