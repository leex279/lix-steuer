"""A newer version of the installed program: look for it, load it and let its setup file do the rest.

Only a program from a setup file knows the address where its releases are announced and the public key of whoever makes
them (`settings.brand`). What comes from that address is data of a stranger until the signature fits:
a file that this program loads runs without the warning Windows shows for downloads of a browser.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import httpx

from .settings import ROOT, brand, load

UV = ROOT.parent / "uv.exe"
FOLDER = "update"  # below DATA_DIR
DAY, HOUR = 24 * 3600, 3600
MAX_ANNOUNCEMENT = 64 * 1024
PATIENCE = 120  # seconds for the start of the program to finish
EXPONENT = 65537
SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")  # says in a signature which checksum follows
NO_LOOK = "Das Nachsehen hat nicht geklappt. Besteht eine Verbindung zum Internet?"
NO_ANSWER = "Die neue Version ließ sich nicht laden. Besteht eine Verbindung zum Internet?"
NOT_STARTED = (
    "Die neue Version ließ sich nicht speichern oder öffnen. Ist noch Platz frei? "
    "Vielleicht hat auch ein Virenschutz die Datei entfernt."
)
NOT_OURS = "Die Ankündigung der neuen Version ist nicht echt oder beschädigt. Es wurde nichts installiert."
DAMAGED = "Die geladene Datei ist nicht die angekündigte. Sie wurde gelöscht, es wurde nichts installiert."


@dataclass(frozen=True)
class Release:
    version: str
    setup: str  # address of the setup file
    size: int
    sha256: str
    notes: str  # address of the page that says what is new


def genuine(data: bytes, signature: bytes, key: int) -> bool:
    """RSA as in PKCS #1 v1.5 with SHA-256. Only the one block that belongs to the data counts, nothing is parsed."""
    size = (key.bit_length() + 7) // 8
    tail = b"\0" + SHA256 + hashlib.sha256(data).digest()
    block = b"\0\1" + b"\xff" * (size - len(tail) - 2) + tail
    return len(signature) == size and pow(int.from_bytes(signature), EXPONENT, key).to_bytes(size) == block


def announced(text: bytes, key: int) -> Release:
    """The release in the first line, if the second line is its signature."""
    data, _, signature = text.partition(b"\n")
    try:
        if genuine(data, bytes.fromhex(signature.decode("ascii")), key):
            given = json.loads(data)
            release = Release(**{name: kind(given[name]) for name, kind in FIELDS.items()})
            numbers(release.version)
            return release
    except (ValueError, KeyError, TypeError):
        pass
    raise RuntimeError(NOT_OURS)


FIELDS = {"version": str, "setup": str, "size": int, "sha256": str, "notes": str}


def numbers(text: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", text, re.ASCII):
        raise ValueError("no version")
    return tuple(int(part) for part in text.split("."))


def look(where: dict[str, str]) -> Release | None:
    """The newest release, if it is newer than this program. An old announcement can never bring an old version back."""
    with httpx.stream("GET", where["address"], follow_redirects=True, timeout=15) as answer:
        answer.raise_for_status()
        text = b""
        for part in answer.iter_bytes():
            text += part
            if len(text) > MAX_ANNOUNCEMENT:
                raise RuntimeError(NOT_OURS)
    release = announced(text, int(where["key"], 16))
    return release if numbers(release.version) > numbers(version("steuer")) else None


class Updates:
    """What the start page knows about a newer version. It looks in the background, by itself once a day."""

    def __init__(self, note: Callable[[str, BaseException], None]):
        self.source, self.note = brand().get("updates"), note
        self.lock = threading.Lock()
        self.running, self.failed = False, ""
        self.time: str | None = None
        self.next = float("-inf")
        self.release: Release | None = None

    def state(self) -> dict[str, Any] | None:
        if not self.source:
            return None
        with self.lock:
            newer = self.release and {"version": self.release.version, "notes": self.release.notes}
            return {"running": self.running, "failed": self.failed, "time": self.time, "newer": newer}

    def start(self, now: bool = False) -> None:
        with self.lock:
            if not self.source or self.running or not (now or time.monotonic() > self.next):
                return
            self.running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        release, failed = self.release, ""  # what the page says if the look did not work
        try:
            release = look(self.source)
        except RuntimeError as e:
            failed = str(e)
        except httpx.HTTPError:
            failed = NO_LOOK
        except Exception as e:
            self.note("Version", e)
            failed = NO_LOOK
        with self.lock:
            self.running, self.failed, self.release = False, failed, release
            self.next = time.monotonic() + (HOUR if failed else DAY)
            if not failed:
                self.time = datetime.now().astimezone().isoformat()


# the task ----------------------------------------------------------------------


def fetch(release: Release, target: Path) -> None:
    """Load the setup file. It only stays if it is exactly the announced one."""
    checksum, size, whole = hashlib.sha256(), 0, max(1, round(release.size / 1e6))
    with target.open("wb") as file, httpx.stream("GET", release.setup, follow_redirects=True, timeout=60) as answer:
        answer.raise_for_status()
        for part in answer.iter_bytes(1_000_000):
            size += len(part)
            if size > release.size:
                break
            file.write(part)
            checksum.update(part)
            print(f"\r{min(whole, round(size / 1e6))} von {whole} MB", end="", flush=True)
    print()
    if size != release.size or checksum.hexdigest() != release.sha256:
        target.unlink()
        raise RuntimeError(DAMAGED)


def wait_for_uv() -> None:
    """The window starts everything with uv.exe, which can take a minute after it was opened. Until then Windows does
    not let the setup file replace it, and that would end in a question nobody can answer."""
    end = time.monotonic() + PATIENCE
    while UV.exists():
        try:
            with UV.open("r+b"):
                return
        except PermissionError:
            if time.monotonic() > end:
                raise RuntimeError(
                    "Das Programm startet gerade noch. Bitte in einigen Minuten noch einmal versuchen."
                ) from None
            time.sleep(1)


def run(args) -> None:
    from .startpage import allow_in_front  # which needs this module itself

    where = brand().get("updates")
    if not where:
        raise RuntimeError("Dieses Programm wurde nicht mit einer Setup-Datei installiert, die neue Versionen findet.")
    folder = load().data_dir / FOLDER
    shutil.rmtree(folder, ignore_errors=True)  # the setup file of the last time
    try:
        release = look(where)
        if not release:
            print("Es gibt keine neuere Version.")
            return
        folder.mkdir(parents=True)
        fetch(release, folder / "Setup.exe")
        wait_for_uv()
        allow_in_front()
        # As with a double click: it ends window and start page, replaces the files and opens the program again.
        os.startfile(folder / "Setup.exe")
    except httpx.HTTPError:
        raise RuntimeError(NO_ANSWER) from None
    except OSError:
        raise RuntimeError(NOT_STARTED) from None
    print(f"Version {release.version} wird installiert.")


def register(commands) -> None:
    parser = commands.add_parser("update", help="die neueste Version laden und installieren")
    parser.set_defaults(run=run)
