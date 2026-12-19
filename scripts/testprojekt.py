"""Isolated test installation: `uv run python scripts/testprojekt.py up|down [--name steuer-test] [--port 18410]`.

`up` prints only the path of the settings file. Use it as STEUER_ENV for tests and for `steuer` commands.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from steuer import settings
from steuer.paperless import Paperless

PREFIX = "steuer-test"
MARKER = ".steuer-testprojekt"
COMPOSE_FILES = (settings.ROOT / "compose.yaml", settings.ROOT / "tests" / "integration" / "compose.test.yaml")
FOLDERS = {
    "ARCHIVE_DIR": "archiv",
    "INBOX_DIR": "eingang",
    "REPORT_DIR": "berichte",
    "BACKUP_DIR": "sicherung",
    "EXCEL_DIR": "excel",
    "DATA_DIR": "data",
    "CONFIG_DIR": "config",
}
CONFIG_FILES = ("kategorien.yaml", "steuerwerte.yaml", "mailregeln.yaml")
SECRETS = (
    "ADMIN_PASSWORD", "DB_PASSWORD", "PAPERLESS_SECRET", "CHAT_SECRET", "KI_PASSWORD", "WORKER_PASSWORD",
    "CHAT_PASSWORD", "AI_JWT_SECRET", "BACKUP_PASSPHRASE", "START_KEY", "LESER_KEY",
)  # fmt: skip


def compose(env: Path, *args: str) -> None:
    command = ["docker", "compose", "--progress", "quiet", "--env-file", str(env)]
    command += [part for file in COMPOSE_FILES for part in ("-f", str(file))]
    # Output goes to stderr, because stdout carries only the path of the settings file.
    subprocess.run([*command, *args], check=True, stdout=sys.stderr)


def write_env(folder: Path, name: str, port: int) -> Path:
    env = folder / ".env"
    values = {key: (folder / sub).as_posix() for key, sub in FOLDERS.items()}
    values |= {key: secrets.token_urlsafe(24) for key in SECRETS}
    values |= {
        "COMPOSE_PROJECT_NAME": name,
        # `steuer` commands start Compose without -f and so keep the test mail server and the test intervals.
        "COMPOSE_FILE": ";".join(file.as_posix() for file in COMPOSE_FILES),
        "COMPOSE_PATH_SEPARATOR": ";",
        "ADMIN_USER": "steuer",
        "PORT_ARCHIV": str(port),
        "PORT_LESER": str(port + 1),
        "PORT_CHAT": str(port + 2),
        "TESTMAIL_SMTP_PORT": str(port + 3),
        "TESTMAIL_IMAP_PORT": str(port + 4),
        "PORT_START": str(port + 5),
        "READ_MODEL": "qwen3.5:9b",
        "TAX_MODEL": "qwen3.5:9b",
        "LESER_INTERVAL": "* * * * *",
        "WORKER_SECONDS": "30",
    }
    settings.save(values, env)
    return env


def up(folder: Path, name: str, port: int, apps: bool) -> Path:
    if folder.exists() and any(folder.iterdir()) and not (folder / MARKER).exists():
        raise SystemExit("The folder already has other content. Choose another one with --dir.")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MARKER).write_text(name + "\n", "utf-8")
    env = folder / ".env"
    if not env.exists():
        write_env(folder, name, port)
    # Docker would create missing folders itself, owned by root.
    for sub in (*FOLDERS.values(), "data/worker"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    (folder / "data" / "leser.env").touch()
    # Fresh on every start, so changed files are tested. ROOT/config/objekte.yaml belongs to a real installation.
    for name in CONFIG_FILES:
        shutil.copy(settings.ROOT / "config" / name, folder / "config" / name)
    shutil.copy(settings.ROOT / "tests" / "fixtures" / "objekte.yaml", folder / "config" / "objekte.yaml")

    os.environ["STEUER_ENV"] = str(env)
    if importlib.util.find_spec("steuer.backup"):
        from steuer import backup

        backup.prepare_dir(settings.load())
    compose(env, "up", "-d", "paperless", "testmail")
    loaded = settings.load()
    Paperless.token(loaded.paperless_url, loaded["ADMIN_USER"], loaded["ADMIN_PASSWORD"], wait=300)
    if importlib.util.find_spec("steuer.provision"):
        from steuer import provision

        provision.run(loaded)
    if apps:
        compose(env, "--profile", "apps", "up", "-d", "--build")
    return env


def down(folder: Path, name: str) -> None:
    if not (folder / MARKER).exists() or (folder / MARKER).read_text("utf-8").strip() != name:
        raise SystemExit("This folder does not belong to the test project. Nothing was removed.")
    compose(folder / ".env", "--profile", "apps", "down", "-v", "--remove-orphans")
    shutil.rmtree(folder)


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated test installation")
    parser.add_argument("action", choices=("up", "down"))
    parser.add_argument("--name", default=PREFIX, help=f"Compose project, must start with {PREFIX}")
    parser.add_argument("--port", type=int, default=18410, help="first of six ports in a row")
    parser.add_argument("--dir", type=Path, help="folder for everything, default: system temp directory/NAME")
    parser.add_argument("--apps", action="store_true", help="also start the services of the profile apps")
    args = parser.parse_args()
    if not re.fullmatch(rf"{PREFIX}[a-z0-9-]*", args.name):
        parser.error(f"--name must start with {PREFIX} and have only small letters, digits and hyphens")
    folder = (args.dir or Path(tempfile.gettempdir()) / args.name).resolve()
    if args.action == "down":
        down(folder, args.name)
    else:
        print(up(folder, args.name, args.port, args.apps))


if __name__ == "__main__":
    main()
