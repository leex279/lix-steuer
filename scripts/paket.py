"""Build the setup file: `uv run python scripts/paket.py --out FOLDER [--brand FOLDER] [--ref COMMIT]`

Everything comes from a commit, never from the working folder: that one holds passwords, addresses and loan numbers of
a real installation, and the setup file is made to be given away. Needs pnpm and Rust (rustup).

A brand folder has `marke.json` with {"name": "...", "identifier": "..."} and `logo.png`. It lies outside this
repository, where the program has a neutral name. Windows knows an installed program by `name`, so it never changes:
a setup file with another one would put a second program beside the first. What people see is `title`, if there is one.
With {"updates": {"address": "...", "key": "..."}} the program finds new versions by itself: `scripts/ankuendigung.py`
makes the key and writes what has to lie at that address.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TAURI = "@tauri-apps/cli@2.13.1"
UV = "https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip"
UV_SHA256 = "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"
NOT_NEEDED = ("desktop", "tests", ".claude")  # to run the assistant
PRIVATE = (".env", "data", ".venv", "config/objekte.yaml")
ICON_SIZES = [(size, size) for size in (16, 20, 24, 32, 48, 64, 256)]


def export(ref: str, folder: Path, without: tuple[str, ...] = ()) -> list[str]:
    """The files of a commit. Stops if one of them belongs to an installation."""
    command = ["git", "archive", "--format=tar", ref, "--", ".", *(f":(exclude){name}" for name in without)]
    done = subprocess.run(command, cwd=ROOT, check=True, capture_output=True)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        names = [member.name for member in archive if member.isfile()]
        if found := [name for name in names for bad in PRIVATE if name == bad or name.startswith(f"{bad}/")]:
            raise SystemExit(f"Private files in {ref}: {', '.join(found)}")
        archive.extractall(folder, filter="data")
    return names


def fetch_uv(target: Path) -> None:
    with urllib.request.urlopen(UV, timeout=60) as answer:
        data = answer.read()
    if hashlib.sha256(data).hexdigest() != UV_SHA256:
        raise SystemExit("uv has another checksum than expected.")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        target.write_bytes(archive.read("uv.exe"))


def brand(folder: Path, work: Path) -> dict[str, Any]:
    """Name and icon of a release. The assistant takes over name and logo during the setup."""
    from PIL import Image

    logo = work / "logo.png"
    shutil.copy(folder / "logo.png", logo)
    with Image.open(logo) as image:
        square = image.convert("RGBA").resize((256, 256), Image.Resampling.LANCZOS)
    square.save(work / "source/desktop/icons/icon.png")
    square.save(work / "source/desktop/icons/icon.ico", sizes=ICON_SIZES)
    return json.loads((folder / "marke.json").read_text("utf-8"))


def build(ref: str, brand_folder: Path | None, out: Path, work: Path) -> Path:
    source, app = work / "source", work / "app"
    export(ref, source)
    names = export(ref, app, NOT_NEEDED)
    fetch_uv(work / "uv.exe")
    version = tomllib.loads((source / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    resources = {"../../app/": "app/", "../../uv.exe": "uv.exe"}
    settings = {"version": version, "bundle": {"resources": resources}}
    name = json.loads((source / "desktop/tauri.conf.json").read_text("utf-8"))["productName"]
    if brand_folder:
        chosen = brand(brand_folder, work)
        name = chosen["name"]
        settings |= {"productName": name, "mainBinaryName": name, "identifier": chosen["identifier"]}
        settings["bundle"]["publisher"] = name  # otherwise Windows shows a part of the identifier
        resources["../../logo.png"] = "logo.png"
        title = chosen.get("title", name)
        settings["app"] = {"windows": [{"label": "main", "create": False, "title": title}]}  # main.rs makes the window
        hooks = source / "desktop/installer.nsh"
        hooks.write_text(f'\ufeff!define SHOWN_NAME "{title}"\n' + hooks.read_text("utf-8-sig"), "utf-8")
        own = {"title": title} | {key: chosen[key] for key in ("updates",) if key in chosen}
        (work / "marke.json").write_text(json.dumps(own), "utf-8")
        resources["../../marke.json"] = "marke.json"
    config = work / "paket.json"
    config.write_text(json.dumps(settings), "utf-8")
    target = Path(os.environ.get("CARGO_TARGET_DIR") or work / "target")
    pnpm = shutil.which("pnpm") or sys.exit("pnpm is missing.")
    subprocess.run(
        [pnpm, "dlx", TAURI, "build", "--ci", "--config", str(config)],
        cwd=source / "desktop", env=os.environ | {"CARGO_TARGET_DIR": str(target)}, check=True,
    )  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    setup = out / f"{name}-Setup.exe"
    shutil.copy(target / "release/bundle/nsis" / f"{name}_{version}_x64-setup.exe", setup)
    print(f"{len(names)} files of {ref} in {setup}")
    print(f"{setup.stat().st_size} bytes, SHA-256 {hashlib.sha256(setup.read_bytes()).hexdigest()}")
    return setup


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the setup file from a commit")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--brand", type=Path)
    parser.add_argument("--ref", default="HEAD")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="paket-", ignore_cleanup_errors=True) as work:
        build(args.ref, args.brand and args.brand.resolve(), args.out.resolve(), Path(work))


if __name__ == "__main__":
    main()
