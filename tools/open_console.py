"""Exchange the local secret for a short-lived, single-use browser ticket."""

import json
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


def launch(root):
    cfg = json.loads((root / "api.json").read_text())
    if (
        not cfg["url"].startswith("http://127.0.0.1:")
        or not cfg["url"].split(":")[-1].isdigit()
    ):
        raise ValueError("not a local service")
    req = Request(
        cfg["url"] + "/api/v1/ticket",
        data=b"",
        headers={"Authorization": "Bearer " + cfg["token"]},
    )
    with build_opener(ProxyHandler({})).open(req, timeout=3) as response:
        ticket = json.load(response)["ticket"]
    url = cfg["url"] + "/#" + ticket
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", url], check=True)
    else:
        webbrowser.open(url)


if __name__ == "__main__":
    for attempt in range(30):
        try:
            launch(Path(sys.argv[1]))
            break
        except OSError:
            if attempt == 29:
                raise
            time.sleep(0.2)
