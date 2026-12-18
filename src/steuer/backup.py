"""Backup into BACKUP_DIR and restore from it. The export itself runs in scripts/sicherung.sh inside Docker."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from getpass import getpass
from pathlib import Path

import httpx

from . import settings as config
from .paperless import Paperless, PaperlessError
from .settings import ROOT, Settings

# Layout of BACKUP_DIR: these two files, excel/ and the exports stand-a/ and stand-b/, which take turns.
MARKER, SUCCESS = "steuer-sicherung.txt", "letzte-sicherung.txt"
MARKER_TEXT = """\
Dieser Ordner gehört dem Steuer-Assistenten. Bitte hier nichts ändern und keine eigenen Dateien ablegen.

stand-a, stand-b     die letzten beiden Sicherungen, sie wechseln sich ab
  archiv/originals   alle Belege als normale Dateien, nach Jahr und Kategorie
  archiv             dazu alle Angaben aus dem Archiv
  einstellungen      Kategorien, Objekte und verbundene Excel-Listen
excel                Kopien Ihrer Excel-Listen vor jeder Änderung
letzte-sicherung     Zeitpunkt und Ordner der letzten vollständigen Sicherung

Zurückholen auf einem PC mit leerem Archiv:  uv run steuer restore "Pfad zu diesem Ordner"
"""
EXCEL_TEXT = "Hier liegen Kopien Ihrer Excel-Listen vor jeder Änderung. Bitte diese Datei nicht löschen.\n"


class BackupError(RuntimeError):
    """The message is in German and meant for the user."""


def prepare_dir(settings: Settings) -> None:
    """Take over an empty or new folder. A folder with foreign files stays as it is."""
    folder = settings.dir("BACKUP_DIR")
    try:
        if not (folder / MARKER).exists():
            # Windows puts these two into folders that look empty.
            if folder.exists() and any(x.name.lower() not in ("desktop.ini", "thumbs.db") for x in folder.iterdir()):
                raise BackupError(
                    "Der Sicherungsordner enthält schon andere Dateien. Es wurde nichts geändert. "
                    "Bitte einen neuen oder leeren Ordner einstellen."
                )
            folder.mkdir(parents=True, exist_ok=True)
            (folder / MARKER).write_text(MARKER_TEXT, "utf-8")
        (folder / "excel").mkdir(exist_ok=True)
        # The worker sees only this folder. Without the drive, Docker would show it an empty one of its own.
        (folder / "excel" / MARKER).write_text(EXCEL_TEXT, "utf-8")
    except OSError as e:
        raise BackupError(
            "Der Sicherungsordner ist nicht erreichbar oder schreibgeschützt. Bitte das Laufwerk anschließen."
        ) from e


def last_success(settings: Settings) -> datetime | None:
    """Time of the last complete backup, with time zone."""
    marker = settings.dir("BACKUP_DIR") / SUCCESS
    return read_success(marker)[0] if marker.exists() else None


def read_success(marker: Path) -> tuple[datetime, str, Path]:
    """Written by sicherung.sh: time, id of the installation the backup belongs to, and the folder that is complete."""
    try:
        time, installation, name = marker.read_text("utf-8").split()
        return datetime.fromisoformat(time), installation, marker.with_name(name)
    except ValueError as e:
        raise BackupError(
            f"Die Datei {SUCCESS} im Sicherungsordner ist beschädigt. "
            "Bitte einen neuen, leeren Sicherungsordner einstellen und den alten aufheben."
        ) from e


def backup(settings: Settings) -> datetime:
    prepare_dir(settings)
    before = last_success(settings)
    result = _compose("run", "--rm", "--no-deps", "-T", "sicherung", "jetzt")
    if result.returncode == 3:  # sicherung.sh explains the reason
        raise BackupError(result.stdout.strip())
    if result.returncode:
        raise BackupError("Die Sicherung konnte nicht starten. Bitte start.cmd ausführen und es noch einmal versuchen.")
    after = last_success(settings)
    if after is None or after == before:
        raise BackupError(
            "Die Sicherung ist nicht im eingestellten Ordner angekommen. "
            "Bitte das Laufwerk prüfen, start.cmd ausführen und es noch einmal versuchen."
        )
    return after


def _compose(*args: str, stdin: str | None = None, **env: str) -> subprocess.CompletedProcess:
    """Secrets travel in `env` and never in `args`, which every process on the PC can see."""
    # Compose prefers variables of Windows over .env, so those with the same name must not reach it.
    own = {*config.load().values, *config.DEFAULTS, *config.SECRET_KEYS, *config.REQUIRED_DIRS}
    inherited = {key: value for key, value in os.environ.items() if key not in own}
    command = ["docker", "compose", "--progress", "quiet", "--env-file", str(config.env_path()), "--profile", "apps"]
    try:
        return subprocess.run(
            [*command, *args],
            cwd=ROOT,
            env=inherited | env,
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as e:
        raise BackupError("Docker wurde nicht gefunden. Bitte start.cmd ausführen.") from e


# restore -----------------------------------------------------------------------

SERVICES = ("leser", "worker", "chat", "sicherung", "paperless")
NOT_EMPTY, WRONG_PASSPHRASE = 10, 11

# Runs inside the Paperless image. It prints only counts and kinds of errors, never names or texts.
IN_PAPERLESS = f"""
import contextlib, io, json, os, sys, tempfile
from pathlib import Path

import django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
django.setup()
from cryptography.fernet import InvalidToken
from django.contrib.auth.models import User
from django.core.management import call_command
from documents.management.commands.document_importer import iter_manifest_records
from documents.management.commands.mixins import CryptMixin
from documents.models import Document

SOURCE, PASSPHRASE = Path("/quelle"), os.environ["RESTORE_PASSPHRASE"]


def check():
    if Document.global_objects.exists():  # also counts the trash
        sys.exit({NOT_EMPTY})
    crypt = CryptMixin()
    crypt.load_crypt_params(json.loads((SOURCE / "metadata.json").read_text("utf-8")))
    crypt.setup_crypto(passphrase=PASSPHRASE, salt=crypt.salt)
    count = 0
    for record in iter_manifest_records(SOURCE / "manifest.json"):
        if record["model"] == "documents.document":  # without the trash and older versions of a file
            count += record["fields"]["deleted_at"] is None and record["fields"]["root_document"] is None
        for field in crypt.CRYPT_FIELDS_BY_MODEL.get(record["model"], ()):
            if value := record["fields"].get(field):
                try:
                    crypt.decrypt_string(value=value)
                except InvalidToken:
                    sys.exit({WRONG_PASSPHRASE})
    return count


def restore():
    # The importer writes a readable copy of the mail passwords next to its source, so it gets a folder of links
    # inside this container, which is removed afterwards.
    links = Path(tempfile.mkdtemp())
    for entry in SOURCE.iterdir():
        (links / entry.name).symlink_to(entry)
    # The setup has already created accounts, fields and tags. Their numbers would collide with those in the backup.
    call_command("flush", interactive=False, verbosity=0)
    try:
        call_command("document_importer", str(links), passphrase=PASSPHRASE, no_progress_bar=True)
    except BaseException:
        call_command("flush", interactive=False, verbosity=0)
        raise
    # The backup has the old password and maybe another user name. What is in .env now must work.
    name = os.environ["PAPERLESS_ADMIN_USER"]
    person = User.objects.filter(username=name).first() or User.objects.filter(is_superuser=True).earliest("pk")
    person.username, person.is_superuser, person.is_staff, person.is_active = name, True, True, True
    person.set_password(os.environ["PAPERLESS_ADMIN_PASSWORD"])
    person.save()
    if os.environ["RESTORE_ID"]:
        Path("/usr/src/paperless/data/steuer-sicherung.id").write_text(os.environ["RESTORE_ID"] + "\\n")


try:
    count = check()
    if os.environ["RESTORE_STEP"] == "restore":
        with contextlib.redirect_stdout(io.StringIO()):
            restore()
    print(count)
except Exception as error:
    print(type(error).__name__)
    sys.exit(1)
"""


def restore(settings: Settings, source: Path) -> int:
    """Asks for everything it needs. Returns the number of documents."""
    from .wizard import yes

    source = source.resolve()
    if not (source / SUCCESS).exists():
        raise BackupError(
            f"In diesem Ordner liegt keine vollständige Sicherung. Es muss der Ordner sein, in dem {SUCCESS} liegt."
        )
    saved, installation, export = read_success(source / SUCCESS)
    if not (export / "archiv" / "manifest.json").exists():
        raise BackupError(
            f"In dieser Sicherung fehlt der Ordner {export.name} oder ein Teil davon. Es wurde nichts geändert."
        )
    if _compose("up", "-d", "--wait", "db", "broker").returncode:
        raise BackupError("Das Archiv konnte nicht starten. Bitte zuerst start.cmd ausführen.")

    passphrase = settings.get("BACKUP_PASSPHRASE")
    result = _in_paperless(export, "check", passphrase)
    while result.returncode == WRONG_PASSPHRASE:
        passphrase = getpass("Kennwort dieser Sicherung (die Eingabe bleibt unsichtbar, leer bricht ab): ").strip()
        if not passphrase:
            raise BackupError("Abgebrochen. Es wurde nichts geändert.")
        result = _in_paperless(export, "check", passphrase)
        if result.returncode == WRONG_PASSPHRASE:
            print("Das Kennwort passt nicht zu dieser Sicherung.")
    if result.returncode == NOT_EMPTY:
        raise BackupError(
            "In diesem Archiv sind schon Belege, vielleicht im Papierkorb. Zurückholen geht nur in ein leeres Archiv, "
            "damit nichts überschrieben wird. Es wurde nichts geändert."
        )
    if result.returncode:
        raise BackupError("Die Sicherung konnte nicht gelesen werden. Es wurde nichts geändert." + _kind(result))

    count = int(result.stdout)
    print(f"Sicherung vom {saved.astimezone():%d.%m.%Y, %H:%M} Uhr mit {count} Belegen.")
    print("Konten, Mail-Zugänge und Regeln kommen ebenfalls aus der Sicherung und ersetzen die jetzigen.")
    if not yes("Jetzt zurückholen?"):
        raise BackupError("Abgebrochen. Es wurde nichts geändert.")

    if _compose("stop", *SERVICES).returncode:
        raise BackupError("Das Archiv ließ sich nicht anhalten. Es wurde nichts geändert.")
    try:
        _set_old_files_aside(settings)
        # Later backups may only continue in this folder when it belongs to the restored archive.
        same_folder = source == settings.dir("BACKUP_DIR").resolve()
        result = _in_paperless(export, "restore", passphrase, RESTORE_ID=installation if same_folder else "")
        if result.returncode:
            raise BackupError(
                "Das Zurückholen hat nicht geklappt. Das Archiv ist wieder leer, die Sicherung ist unverändert. "
                "Bitte prüfen, ob genug Platz frei ist, und es noch einmal versuchen. "
                "Ohne Sicherung weiterarbeiten: start.cmd richtet das leere Archiv neu ein." + _kind(result)
            )
        _restore_settings(settings, export / "einstellungen")
    finally:
        _compose("up", "-d", "paperless")
    url = settings.paperless_url
    try:
        paperless = Paperless(url, Paperless.token(url, settings["ADMIN_USER"], settings["ADMIN_PASSWORD"], wait=300))
        return paperless.get("documents/", page_size=1)["count"]
    except (httpx.TransportError, PaperlessError) as e:
        raise BackupError("Die Belege sind zurück, aber das Archiv antwortet nicht. Bitte start.cmd ausführen.") from e


def _in_paperless(export: Path, step: str, passphrase: str, RESTORE_ID: str = "") -> subprocess.CompletedProcess:
    names = ("RESTORE_STEP", "RESTORE_PASSPHRASE", "RESTORE_ID")
    return _compose(
        *("run", "--rm", "--no-deps", "-T", "-v", f"{(export / 'archiv').as_posix()}:/quelle:ro"),
        *(part for name in names for part in ("-e", name)),
        *("--entrypoint", "gosu", "paperless", "paperless", "python3", "-"),
        stdin=IN_PAPERLESS,
        RESTORE_STEP=step,
        RESTORE_PASSPHRASE=passphrase,
        RESTORE_ID=RESTORE_ID,
    )


def _kind(result: subprocess.CompletedProcess) -> str:
    return f" (Art: {result.stdout.strip() or 'unbekannt'})"


def _set_old_files_aside(settings: Settings) -> None:
    """Files the empty archive does not know, for example after the Docker data was lost. Nothing is deleted."""
    documents = settings.dir("ARCHIVE_DIR") / "documents"
    if not any(p.is_file() for p in documents.rglob("*")):
        return
    try:
        documents.rename(documents.with_name(f"documents-vorher-{datetime.now():%Y%m%d-%H%M%S}"))
    except OSError as e:
        raise BackupError(
            "Im Archivordner liegen Dateien von früher, die noch geöffnet sind. Es wurde nichts geändert. "
            "Bitte alle Fenster mit diesen Dateien schließen und es noch einmal versuchen."
        ) from e
    print(
        "Im Archivordner lagen noch Dateien von früher. Sie liegen jetzt daneben im Ordner documents-vorher-…. "
        "Belege, die nach der Sicherung dazukamen, können Sie von dort in den Eingang kopieren."
    )


def _restore_settings(settings: Settings, source: Path) -> None:
    """Asks before it replaces a file and keeps the old version in DATA_DIR."""
    from .wizard import yes
    from .workbook import connections_file

    connections = connections_file(settings)
    folder = config.config_dir()
    for saved in sorted(p for p in source.glob("*") if p.is_file() and ".example." not in p.name):
        current = connections if saved.name == connections.name else folder / saved.name
        if current.exists():
            if current.read_bytes() == saved.read_bytes():
                continue
            if not yes(f"{saved.name} ist in der Sicherung anders als jetzt. Aus der Sicherung nehmen?"):
                continue
            before = settings.data_dir / "einstellungen-vorher" / saved.name
            before.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(current, before)
        current.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved, current)


# commands ----------------------------------------------------------------------


def register(commands) -> None:
    parser = commands.add_parser("backup", help="Jetzt sichern")
    parser.set_defaults(run=lambda args: _run(_backup_command, args))
    parser = commands.add_parser("restore", help="Eine Sicherung in ein leeres Archiv zurückholen")
    parser.add_argument("folder", type=Path, metavar="ORDNER", help="der Sicherungsordner")
    parser.set_defaults(run=lambda args: _run(_restore_command, args))


def _run(command, args) -> int:
    try:
        command(args)
    except BackupError as e:
        print(e, file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen.", file=sys.stderr)
        return 1
    return 0


def _backup_command(args) -> None:
    print("Die Sicherung läuft. Beim ersten Mal kann das einige Minuten dauern.", flush=True)
    time = backup(config.load())
    print(f"Fertig. Letzte Sicherung: {time.astimezone():%d.%m.%Y, %H:%M} Uhr.")


def _restore_command(args) -> None:
    count = restore(config.load(), args.folder)
    print(f"{count} Belege sind wieder da. Bitte jetzt start.cmd ausführen, damit alle Teile wieder laufen.")
