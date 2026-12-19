"""Settings from .env. This module is the only reader and writer of that file."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The worker image sets STEUER_ROOT, because the installed package lies outside the project folder there.
ROOT = Path(os.environ.get("STEUER_ROOT") or Path(__file__).resolve().parents[2])
BRAND = ROOT.parent / "marke.json"  # scripts/paket.py puts it into the setup file
SECRET_KEYS = frozenset(
    [
        "ADMIN_PASSWORD",
        "DB_PASSWORD",
        "PAPERLESS_SECRET",
        "CHAT_SECRET",
        "KI_PASSWORD",
        "WORKER_PASSWORD",
        "CHAT_PASSWORD",
        "KI_TOKEN",
        "WORKER_TOKEN",
        "CHAT_TOKEN",
        "AI_JWT_SECRET",
        "BACKUP_PASSPHRASE",
        "START_KEY",
        "LESER_KEY",
    ]
)
DEFAULTS = {
    "COMPOSE_PROJECT_NAME": "steuer",
    "DATA_DIR": "./data",
    "APP_NAME": "Steuer-Assistent",
    "APP_LOGO": "",
    "OLLAMA_URL": "http://host.docker.internal:11434",
    "READ_MODEL": "qwen3.5:9b",
    "TAX_MODEL": "",
    "TAX_CONTEXT": "8192",
    "PORT_ARCHIV": "8010",
    "PORT_START": "8020",
    "PORT_LESER": "8030",
    "PORT_CHAT": "8040",
    "ADMIN_USER": "steuer",
    "EXCEL_DIR": "",
    "IMPORT_DIRS": "",
    "AUTOSTART": "",
}
REQUIRED_DIRS = ("ARCHIVE_DIR", "INBOX_DIR", "REPORT_DIR", "BACKUP_DIR")


def brand() -> dict[str, Any]:
    """What a release brings along: `title`, the name that people see, and `updates`. Empty without a setup file."""
    try:
        return json.loads(BRAND.read_text("utf-8"))
    except FileNotFoundError:
        return {}


def desktop_program() -> Path | None:
    """The program with the window, if that has started this process. It hands itself over like this."""
    return Path(path) if (path := os.environ.get("STEUER_PROGRAMM")) else None


def env_path() -> Path:
    """Tests and second installations point STEUER_ENV at their own file."""
    return Path(os.environ.get("STEUER_ENV") or ROOT / ".env")


def parse(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"\s*([A-Z][A-Z0-9_]*)\s*=\s*(.*?)\s*$", line)
        if not match:
            continue
        key, value = match.groups()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def save(changes: dict[str, str], path: Path | None = None) -> None:
    """Change or add values and keep every other line. Values are single-quoted, so Compose reads them literally."""
    path = path or env_path()
    for key, value in changes.items():
        if "'" in value or "\n" in value:
            raise ValueError(f"{key}: Anführungszeichen (') und Zeilenumbrüche sind nicht erlaubt.")
    lines = path.read_text("utf-8").splitlines() if path.exists() else []
    todo = dict(changes)
    for i, line in enumerate(lines):
        match = re.match(r"\s*([A-Z][A-Z0-9_]*)\s*=", line)
        if match and match[1] in todo:
            lines[i] = f"{match[1]}='{todo.pop(match[1])}'"
    lines += [f"{key}='{value}'" for key, value in todo.items()]
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text("\n".join(lines) + "\n", "utf-8", newline="\n")
    temp.replace(path)


@dataclass(frozen=True)
class Settings:
    values: dict[str, str] = field(repr=False)

    def __getitem__(self, key: str) -> str:
        value = self.values.get(key, DEFAULTS.get(key, ""))
        if not value and key not in DEFAULTS:
            raise KeyError(f"{key} fehlt in den Einstellungen.")
        return value

    def get(self, key: str, default: str = "") -> str:
        return self.values.get(key) or DEFAULTS.get(key) or default

    def dir(self, key: str) -> Path:
        path = Path(self[key])
        return path if path.is_absolute() else (ROOT / path).resolve()

    @property
    def data_dir(self) -> Path:
        return self.dir("DATA_DIR")

    @property
    def import_dirs(self) -> list[Path]:
        return [Path(p) for p in self.get("IMPORT_DIRS").split(";") if p.strip()]

    @property
    def paperless_url(self) -> str:
        return self.get("PAPERLESS_URL") or f"http://127.0.0.1:{self['PORT_ARCHIV']}"

    @property
    def ollama_host_url(self) -> str:
        """The same Ollama as seen from this process: containers and Windows use different names for the PC."""
        url = self["OLLAMA_URL"]
        return url if in_container() else url.replace("host.docker.internal", "127.0.0.1")


def in_container() -> bool:
    return os.environ.get("STEUER_IM_CONTAINER") == "1"


def load(path: Path | None = None) -> Settings:
    """On the PC the .env file counts; inside the worker container only its environment does."""
    if in_container():
        return Settings(dict(os.environ))
    path = path or env_path()
    return Settings(parse(path.read_text("utf-8")) if path.exists() else {})


def config_dir() -> Path:
    """A test installation has its own copy, so that made-up properties never mix with the real ones."""
    own = load().get("CONFIG_DIR")
    return Path(own) if own else ROOT / "config"
