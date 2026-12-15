"""Read bounded event batches; SQLite failures never block the core."""

import asyncio
import json
import sqlite3
import time

from .runtime import Failure, call


async def collect(root, db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS events (
        epoch TEXT, seq INTEGER, data TEXT NOT NULL, PRIMARY KEY(epoch,seq)
    );
    CREATE TABLE IF NOT EXISTS gaps (at REAL, epoch TEXT, first_seq INTEGER);
    CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY, epoch TEXT, seq INTEGER);
    """)
    epoch, after = db.execute("SELECT epoch,seq FROM cursor WHERE id=1").fetchone() or (
        "",
        0,
    )
    while True:
        batch = await call(root, "events", epoch=epoch, after=after)
        with db:
            if batch["reset"] and (epoch or batch["events"][0]["seq"] > 1):
                db.execute(
                    "INSERT INTO gaps VALUES (?,?,?)",
                    (time.time(), batch["epoch"], batch["events"][0]["seq"]),
                )
            for event in batch["events"]:
                db.execute(
                    "INSERT OR IGNORE INTO events VALUES (?,?,?)",
                    (batch["epoch"], event["seq"], json.dumps(event)),
                )
            if batch["events"]:
                db.execute(
                    "INSERT OR REPLACE INTO cursor VALUES(1,?,?)",
                    (batch["epoch"], batch["after"]),
                )
        epoch, after = batch["epoch"], batch["after"]
        await call(root, "heartbeat")
        await asyncio.sleep(0 if len(batch["events"]) == 64 else 0.4)


async def run(root):
    while True:
        try:
            db = sqlite3.connect(root / "monitor.sqlite", timeout=0.3)
            try:
                await collect(root, db)
            finally:
                db.close()
        except (Failure, sqlite3.Error) as exc:
            print("monitor retry:", type(exc).__name__, flush=True)
            await asyncio.sleep(0.5)
