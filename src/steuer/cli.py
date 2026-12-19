"""Command line: `uv run steuer <command>`. Every module adds its own commands in `register`."""

from __future__ import annotations

import argparse
import sys
from importlib import import_module

import httpx

MODULES = (
    "up", "wizard", "hardware", "doctor", "provision", "properties", "mail",
    "worker", "importer", "report", "workbook", "backup", "smoke", "startpage", "program", "update",
)  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="steuer", description="Lokaler Steuer-Assistent")
    commands = parser.add_subparsers(dest="command", required=True, metavar="BEFEHL")
    for name in MODULES:
        import_module(f"steuer.{name}").register(commands)
    args = parser.parse_args(argv)
    try:
        return args.run(args) or 0
    except RuntimeError as e:  # written for the user, in German
        print(e, file=sys.stderr)
    except httpx.TransportError:
        print("Ein Dienst antwortet nicht. Bitte start.cmd ausführen und noch einmal versuchen.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
