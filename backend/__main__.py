import argparse
import asyncio
from importlib import import_module

from .runtime import private_dir


def main():
    parser = argparse.ArgumentParser(description="TunnelPilot isolated simulation")
    parser.add_argument("role", choices=("core", "api", "monitor"))
    parser.add_argument("--runtime", required=True)
    args = parser.parse_args()
    with private_dir(args.runtime, args.role) as root:
        try:
            asyncio.run(import_module("backend." + args.role).run(root))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
