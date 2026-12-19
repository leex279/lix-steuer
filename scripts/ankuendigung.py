"""Announce a release to the programs that are already installed. They believe only what is signed with this key.

`uv run python scripts/ankuendigung.py --new-key FILE` makes a key, once, and prints its public part for `marke.json`.
`uv run python scripts/ankuendigung.py --key FILE --setup FILE --version 1.2.3 --address URL --notes URL --out FILE`
writes the announcement. It belongs at the address in `marke.json`, after the setup file can be loaded.

Whoever has the key can install programs on every PC with this assistant, so it never goes into a repository. Without
it nobody can announce anything any more, so a copy belongs on another drive. Needs openssl, which comes with Git.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

BITS = 3072


def openssl(*args: str, data: bytes | None = None) -> bytes:
    program = shutil.which("openssl") or sys.exit("openssl is missing.")
    return subprocess.run([program, *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def public(key: Path) -> str:
    return openssl("rsa", "-in", str(key), "-noout", "-modulus").decode().strip().partition("=")[2].lower()


def announcement(key: Path, setup: Path, version: str, address: str, notes: str) -> bytes:
    """One line of JSON and one with its signature. Installed programs read both, so their form can only grow."""
    from steuer import update

    content = setup.read_bytes()
    given = {"version": version, "setup": address, "size": len(content), "notes": notes}
    data = json.dumps(given | {"sha256": hashlib.sha256(content).hexdigest()}).encode()
    text = data + b"\n" + openssl("dgst", "-sha256", "-sign", str(key), data=data).hex().encode() + b"\n"
    update.announced(text, int(public(key), 16))  # as the programs will do it
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description="Announce a release to installed programs")
    parser.add_argument("--new-key", type=Path)
    for name in ("--key", "--setup", "--out"):
        parser.add_argument(name, type=Path)
    for name in ("--version", "--address", "--notes"):
        parser.add_argument(name)
    args = parser.parse_args()
    if args.new_key:
        if args.new_key.exists():
            raise SystemExit("There is a key already. A new one would cut off every installed program.")
        openssl("genrsa", "-out", str(args.new_key), str(BITS))
        print(public(args.new_key))
    else:
        args.out.write_bytes(announcement(args.key, args.setup, args.version, args.address, args.notes))


if __name__ == "__main__":
    main()
