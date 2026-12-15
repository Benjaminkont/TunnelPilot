"""Install an owner-local macOS launcher without embedding an API credential."""

import json
import shlex
import subprocess
import sys
from pathlib import Path


def install(root, app):
    if app.exists():
        raise FileExistsError(app)
    directory = Path(__file__).resolve().parents[1]
    command = (
        "cd "
        + shlex.quote(str(directory))
        + " && "
        + shlex.join([sys.executable, "-m", "tools.open_console", str(root)])
    )
    subprocess.run(
        [
            "/usr/bin/osacompile",
            "-o",
            str(app),
            "-e",
            "do shell script " + json.dumps(command, ensure_ascii=False),
        ],
        check=True,
    )


if __name__ == "__main__":
    install(
        Path(sys.argv[1]).resolve(strict=True),
        Path.home() / "Applications/TunnelPilot.app",
    )
