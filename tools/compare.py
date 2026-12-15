"""Bounded anonymous, interleaved HTTPS probes through two loopback SOCKS endpoints."""

import argparse
import asyncio
import json
import time
from math import ceil
from statistics import median


async def fetch(port, load=False):
    cmd = [
        "/usr/bin/curl",
        "-q",
        "--noproxy",
        "",
        "-sS",
        "--max-time",
        "9",
        "--proxy",
        f"socks5h://127.0.0.1:{port}",
        "-o",
        "/dev/null",
        "-w",
        "%{http_code} %{time_appconnect} %{time_starttransfer} %{size_download} %{speed_download}",
    ]
    if load:
        cmd += [
            "--max-filesize",
            "2097152",
            "https://speed.cloudflare.com/__down?bytes=1000000",
        ]
    else:
        cmd += ["-I", "https://chatgpt.com/"]
    started = time.monotonic()
    p = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    out, _ = await p.communicate()
    code, tls, first, size, speed = out.split()
    return dict(
        elapsed=round(1000 * (time.monotonic() - started)),
        code=int(code),
        tls=round(float(tls) * 1000),
        first=round(float(first) * 1000),
        size=int(float(size)),
        speed=int(float(speed)),
        exit=p.returncode,
    )


async def compare(args):
    for i in range(args.rounds):
        for load in [False, True]:
            for name in (
                ["baseline", "candidate"] if i % 2 == 0 else ["candidate", "baseline"]
            ):
                port = getattr(args, name)
                transfer = asyncio.create_task(fetch(port, True)) if load else None
                if load:
                    await asyncio.sleep(2)
                probe = await fetch(port)
                print(
                    json.dumps(
                        dict(
                            pair=i,
                            group=name,
                            load=load,
                            probe=probe,
                            transfer=await transfer if transfer else None,
                            offset=2000 if load else 0,
                        )
                    ),
                    flush=True,
                )
                await asyncio.sleep(1)


def report(rows):
    for load in [False, True]:
        for group in ["baseline", "candidate"]:
            cases = [r for r in rows if r["group"] == group and r["load"] == load]
            valid = [
                r["probe"]
                for r in cases
                if r["probe"]["exit"] == 0 and 200 <= r["probe"]["code"] < 400
            ]
            speeds = [
                r["transfer"]["speed"]
                for r in cases
                if r["transfer"] and r["transfer"]["size"] == 1000000
            ]
            fields = {}
            for key in ("tls", "first"):
                values = sorted(v[key] for v in valid)
                if values:
                    fields[key] = [median(values), values[ceil(len(values) * 0.95) - 1]]
            print(
                group,
                "load" if load else "idle",
                len(valid),
                "/",
                len(cases),
                fields,
                "downloads",
                len(speeds),
                median(speeds) if speeds else None,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=int)
    parser.add_argument("--candidate", type=int)
    parser.add_argument("--rounds", type=int, choices=range(1, 13), default=6)
    parser.add_argument("--report")
    args = parser.parse_args()
    if args.report:
        with open(args.report) as file:
            report([json.loads(line) for line in file])
    elif args.baseline and args.candidate:
        asyncio.run(compare(args))
    else:
        parser.error("specify two ports or a result file")
