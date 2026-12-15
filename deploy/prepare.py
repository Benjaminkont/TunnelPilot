"""Build a private launch profile from the user's existing pinned SSH transport."""

import argparse
import plistlib
import shlex
from pathlib import Path

from backend.runtime import private_dir, save

ROOT = Path(__file__).resolve().parents[1]


def prepare(runtime, template, helper=None):
    if (runtime / "launch.json").exists():
        raise FileExistsError("use an empty runtime")
    source = plistlib.loads(template.read_bytes())
    args = source["ProgramArguments"]
    index = next(i for i, s in enumerate(args) if s.startswith("ProxyCommand="))
    python, script = shlex.split(args[index].split("=", 1)[1])
    path = Path(script)
    text = path.read_text()
    marker = "conn.settimeout(None)"
    if (
        text.count(marker) != 1
        or "conn.getpeercert(binary_form=True)" not in text.partition(marker)[0]
    ):
        raise ValueError("unsupported TLS template")
    # Keep the original script's __file__ for certificate pin resolution.
    extra = (
        "\nimport runpy\nrunpy.run_path("
        + repr(str(ROOT / "native/macos/measure.py"))
        + ')["start"](conn)\n'
    )
    modified = text.replace(marker, marker + extra)
    copy = runtime / "tls-helper.py"
    copy.write_text(
        "__file__ = "
        + repr(str(path))
        + "\nexec(compile("
        + repr(modified)
        + ",__file__,'exec'))\n"
    )
    args[index] = "ProxyCommand=" + shlex.join([python, str(copy)])
    local = runtime / "transport.plist"
    local.write_bytes(plistlib.dumps({"ProgramArguments": args}))
    (runtime / "tcp").mkdir(mode=0o700, exist_ok=True)
    profile = dict(
        entry=0,
        alias=args[-1],
        template=str(local),
        metrics_dir=str(runtime / "tcp"),
        processes={},
        interface="en0",
        limit=12,
    )
    if helper:
        profile["network_helper"] = str(helper.resolve(strict=True))
    save(runtime / "launch.json", profile)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("runtime")
    parser.add_argument("template", type=Path)
    parser.add_argument("--network-helper", type=Path)
    args = parser.parse_args()
    with private_dir(args.runtime, "prepare") as root:
        prepare(root, args.template, args.network_helper)
