"""Local metrics and conservative, evidence-based incident summaries."""

import asyncio
import json
import re
import sqlite3
import time
from contextlib import closing
from statistics import mean

DAY = 86400
FIELDS = (
    "gateway",
    "loss",
    "rtt",
    "retrans",
    "socks",
    "ai",
    "general",
    "rx",
    "tx",
    "flows",
    "chat",
    "control",
    "failed",
)


def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS samples(at INTEGER PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS trend(at INTEGER PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY, start INTEGER, end INTEGER,
        cause TEXT, confidence TEXT, evidence TEXT);
    """)


def aggregate(rows):
    values = {}
    for field in FIELDS:
        parts = [r[field] for r in rows if r.get(field) is not None]
        values[field] = (
            round(sum(parts) if field == "retrans" else mean(parts), 2)
            if parts
            else None
        )
    return values


def compact(db, now):
    # Roll up each closed bucket once, keeping raw samples for the short views.
    boundary = (now - 7 * DAY) // 300 * 300
    finished = now // 300 * 300
    with db:
        last = db.execute("SELECT max(at) FROM trend").fetchone()[0]
        start = last + 300 if last is not None else 0
        bucket = None
        rows = []

        def flush():
            if rows:
                db.execute(
                    "INSERT OR REPLACE INTO trend VALUES (?,?)",
                    (bucket, json.dumps(aggregate(rows))),
                )

        for at, raw in db.execute(
            "SELECT at,data FROM samples WHERE at>=? AND at<? ORDER BY at",
            (start, finished),
        ):
            stamp = at // 300 * 300
            if stamp != bucket:
                flush()
                rows = []
                bucket = stamp
            rows.append(json.loads(raw))
        flush()
        db.execute("DELETE FROM samples WHERE at<?", (boundary,))
        db.execute("DELETE FROM trend WHERE at<?", (now - 30 * DAY,))
        db.execute("DELETE FROM incidents WHERE end<?", (now - 90 * DAY,))
        db.execute("DELETE FROM gaps WHERE at<?", (now - 90 * DAY,))
        db.execute(
            "DELETE FROM events WHERE rowid IN (SELECT rowid FROM events WHERE json_extract(data,'$.at')<?)",
            (now - 90 * DAY,),
        )


async def command(*cmd):
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin:/sbin:/usr/sbin", "LC_ALL": "C"},
    )
    try:
        raw, _ = await asyncio.wait_for(proc.communicate(), 9)
        return raw.decode(errors="replace")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def gateway(iface):
    route = await command("/sbin/route", "-n", "get", "-ifscope", iface, "default")
    match = re.search(r"gateway:\s+([0-9.]+)", route)
    if not match:
        return {}
    out = await command(
        "/sbin/ping", "-n", "-b", iface, "-c", "2", "-i", "0.5", "-W", "800", match[1]
    )
    delays = [float(x) for x in re.findall(r"time[=<]([\d.]+)", out)]
    return {
        "gateway": round(mean(delays), 2) if delays else None,
        "loss": 100 - 50 * len(delays) if "transmitted" in out else None,
    }


async def site(port, url):
    out = await command(
        "/usr/bin/curl",
        "-q",
        "-sS",
        "--proxy",
        f"socks5h://127.0.0.1:{port}",
        "--noproxy",
        "",
        "--max-time",
        "6",
        "--head",
        "-o",
        "/dev/null",
        "-w",
        "%{http_code} %{time_starttransfer}",
        url,
    )
    try:
        code, t = out.split()
        return {
            "status": int(code),
            "ms": round(float(t) * 1000) if int(code) else None,
        }
    except ValueError:
        return {"status": None, "ms": None}


def diagnose(m):
    failed = m.get("failed", 0)
    issues = [
        l["id"]
        for l in m.get("links", [])
        if l["state"] in ("down", "degraded", "rebuilding")
    ]
    if (m.get("gateway") or 0) > 80 and (failed >= 2 or (m.get("socks") or 0) > 800):
        return "local", "medium", ["gateway", "socks", "failed"]
    if failed == 1 and m.get("healthy", 0) > 0:
        return "single", "high", issues
    if (
        failed >= 2
        and (m.get("retrans") or 0) > 0
        and m.get("gateway") is not None
        and m["gateway"] < 80
    ):
        return "shared", "medium", ["retrans", "failed", "gateway"]
    if failed >= 2:
        return "unknown", "low", issues
    if m.get("config_ok") is False or m.get("selected") is False:
        return "configuration", "high", ["config_ok", "selected"]
    if m.get("chat_status") is not None and m["chat_status"] >= 500:
        return "target_response", "high", ["chat_status", "control_status"]
    if m.get("chat_status") == 0 and m.get("control"):
        return "target_path", "medium", ["chat_status", "control"]
    if m.get("chat_status") == 0 or m.get("control_status") == 0:
        return "unknown", "low", ["chat_status", "control_status"]
    return None


def record(db, now, m):
    problem = diagnose(m)
    with db:
        db.execute("INSERT OR REPLACE INTO samples VALUES (?,?)", (now, json.dumps(m)))
        current = db.execute(
            "SELECT id,cause FROM incidents WHERE end IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if current and (not problem or current[1] != problem[0]):
            db.execute("UPDATE incidents SET end=? WHERE id=?", (now, current[0]))
        if problem and (not current or current[1] != problem[0]):
            db.execute(
                "INSERT INTO incidents(start,cause,confidence,evidence) VALUES (?,?,?,?)",
                (
                    now,
                    problem[0],
                    problem[1],
                    json.dumps({"keys": problem[2], "sample": m}),
                ),
            )


class Sampler:
    def __init__(self, root):
        self.root = root
        self.previous = {}
        self.legacy = None
        self.probes = {}
        self.next_site = 0
        self.next_trim = 0
        self.next_ping = 0
        self.profile = (
            json.loads((root / "launch.json").read_text())
            if (root / "launch.json").exists()
            else {}
        )

    async def probe(self, entry):
        while True:
            now = time.time()
            if now >= self.next_site:
                self.next_site = now + 60
                try:
                    chat, control = await asyncio.gather(
                        site(entry, "https://chatgpt.com/"),
                        site(entry, "https://www.gstatic.com/generate_204"),
                    )
                    self.probes.update(
                        chat=chat["ms"],
                        chat_status=chat["status"],
                        control=control["ms"],
                        control_status=control["status"],
                        site_at=time.time(),
                    )
                except (OSError, TimeoutError):
                    self.probes.update(
                        chat=None, control=None, chat_status=None, control_status=None
                    )
            try:
                self.probes.update(
                    {"gateway": None, "loss": None}
                    | await gateway(self.profile.get("interface", "en0"))
                )
            except (OSError, TimeoutError):
                self.probes.update(gateway=None, loss=None)
            await asyncio.sleep(5)

    def sample(self, status, now):
        rows = status["instances"]
        active = [l for l in rows if l["state"] != "draining"]

        def avg(vals):
            vals = [v for v in vals if v is not None]
            return round(mean(vals), 1) if vals else None

        current = {}
        retrans = []
        for l in rows:
            gen = l["generation"]
            try:
                raw = json.loads((self.root / "tcp" / gen).read_text())
                if now - raw["at"] > 8:
                    continue
                current[gen] = raw["retrans"]
                l["rtt"] = raw["rtt"]
                if gen in self.previous:
                    l["retrans"] = max(0, raw["retrans"] - self.previous[gen])
                    retrans.append(l["retrans"])
            except (OSError, ValueError, KeyError):
                continue
        self.previous = current
        return {
            **self.probes,
            "links": rows,
            "rtt": avg(l.get("rtt") for l in active),
            "retrans": sum(retrans) if retrans else None,
            "flows": sum(l["connections"] for l in rows),
            "rx": sum(l["rates"][0] for l in rows),
            "tx": sum(l["rates"][1] for l in rows),
            "socks": avg(l["ms"] for l in active if not l["failures"]),
            "failed": sum(
                l["state"] in ("down", "degraded", "rebuilding") for l in active
            ),
            "healthy": sum(l["state"] == "healthy" for l in active),
            **{
                p: avg(l["ms"] for l in active if l["pool"] == p and not l["failures"])
                for p in ("ai", "general")
            },
        }


def read_history(root, seconds, end, instance=None):
    start = end - seconds
    step = max(1, seconds // 480)
    groups = {}
    latest = None
    try:
        with closing(
            sqlite3.connect(
                (root / "monitor.sqlite").absolute().as_uri() + "?mode=ro",
                uri=True,
                timeout=0.25,
            )
        ) as db:
            tables = ["samples"]
            cutoff = start
            oldest = db.execute("SELECT min(at) FROM samples").fetchone()[0]
            if seconds >= 86400 or oldest is None or start < oldest:
                tables.insert(0, "trend")
                cutoff = end + 1
                if seconds >= 86400:
                    last = db.execute("SELECT max(at) FROM trend").fetchone()[0]
                    cutoff = max(start, (last + 300 if last is not None else 0))
                elif oldest is not None:
                    cutoff = max(start, oldest // 300 * 300)
            for table in tables:
                lo, hi = (
                    (start, min(cutoff - 1, end)) if table == "trend" else (cutoff, end)
                )
                for at, data in db.execute(
                    f"SELECT at,data FROM {table} WHERE at BETWEEN ? AND ? ORDER BY at",
                    (lo, hi),
                ):
                    row = json.loads(data)
                    if instance:
                        matched = next(
                            (
                                l
                                for l in row.get("links", [])
                                if l["generation"] == instance
                            ),
                            None,
                        )
                        if not matched:
                            continue
                        row = {
                            "socks": matched.get("ms")
                            if not matched["failures"]
                            else None,
                            "rtt": matched.get("rtt"),
                            "rx": matched["rates"][0],
                            "tx": matched["rates"][1],
                            "flows": matched["connections"],
                            "retrans": matched.get("retrans"),
                        }
                    latest = {"at": at, **row}
                    groups.setdefault(at // step * step, []).append(
                        {k: row.get(k) for k in FIELDS}
                    )
            full = db.execute(
                "SELECT at,data FROM samples WHERE at BETWEEN ? AND ? ORDER BY at DESC LIMIT 1",
                (start, end),
            ).fetchone()
            if full:
                latest = {"at": full[0], **json.loads(full[1])}
            incidents = [
                dict(
                    id=i, start=s, end=e, cause=c, confidence=k, evidence=json.loads(v)
                )
                for i, s, e, c, k, v in db.execute(
                    "SELECT * FROM incidents ORDER BY id DESC LIMIT 100"
                )
            ]
            events = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT data FROM events WHERE json_extract(data,'$.at')<=? ORDER BY rowid DESC LIMIT 250",
                    (end + 1,),
                )
            ]
        return {
            "latest": latest,
            "points": [{"at": k, **aggregate(v)} for k, v in sorted(groups.items())],
            "incidents": incidents,
            "events": events,
        }
    except sqlite3.Error:
        return {
            "latest": None,
            "points": [],
            "events": [],
            "incidents": [],
            "unavailable": True,
        }
