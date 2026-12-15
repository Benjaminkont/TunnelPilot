"""Private, bounded IPC shared by three independently started services."""

import asyncio
import fcntl
import json
import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Pools(Model):
    ai: int = Field(ge=1, le=32)
    general: int = Field(ge=1, le=32)
    standby: int = Field(ge=1, le=32)


class Preview(Model):
    version: int = Field(ge=0)
    pools: Pools


class Apply(Model):
    preview_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class Route(Model):
    host: str = Field(min_length=1, max_length=253)
    process: str | None = Field(default=None, min_length=1, max_length=128)


class Cursor(Model):
    epoch: str = Field(default="", max_length=64)
    after: int = Field(default=0, ge=0)


class Failure(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


@contextmanager
def private_dir(directory, role):
    os.umask(0o077)
    root = Path(directory).absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError(
            "runtime directory must be private and owned by this user"
        )
    if len(os.fsencode(root / "core.sock")) >= 104:
        raise ValueError("choose a shorter private runtime path")
    with (root / f"{role}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root


def save(path, data):
    tmp = path.with_name("." + secrets.token_hex(12))
    try:
        with tmp.open("x") as file:
            json.dump(data, file, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


async def call(root, op, **args):
    try:
        async with asyncio.timeout(2):
            reader, writer = await asyncio.open_unix_connection(str(root / "core.sock"))
            try:
                writer.write(json.dumps([op, args]).encode() + b"\n")
                await writer.drain()
                reply = json.loads(await reader.readline())
            finally:
                writer.close()
            if "error" in reply:
                raise Failure(reply["status"], reply["error"])
            return reply["data"]
    except (OSError, TimeoutError, ValueError) as exc:
        raise Failure(503, "core_unavailable") from exc
