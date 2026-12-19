"""The start page: a small web server that only this PC can open. It runs on Windows, also while Docker does not.

This module decides who may ask and starts, renews and ends the page. What the page shows and changes is in `desk`,
`properties`, `mail` and `jobs`. The server listens on 127.0.0.1 only, but a container and every program on this PC can
reach that too and can fake the rest of a request. So everything except the empty page needs the key from .env.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx

from . import (
    backup,
    desk,
    doctor,
    importer,
    jobs,
    mail,
    model,
    pipeline,
    properties,
    provision,
    reader,
    report,
    update,
    wizard,
    workbook,
)
from . import settings as config
from .paperless import Paperless, PaperlessError
from .settings import ROOT, Settings

HOST = "127.0.0.1"
WEB = Path(__file__).parent / "web"
VERSION = version("steuer")  # of the program that runs, also when an update lies on the disk already
PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".svg": "image/svg+xml"}
KEY_HEADER = "X-Schluessel"
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; frame-src blob:; object-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
MAX_JSON = 64 * 1024
MAX_UPLOAD = 200 * 1000 * 1000
UPLOADS = "hochladen"  # below DATA_DIR
LOOK = 1.5  # seconds that an answer of /api/unterwegs is good for
POWERSHELL = str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32/WindowsPowerShell/v1.0/powershell.exe"))
TAKEN, BLOCKED = 10, 11  # exit codes of the server when it does not get the port
WINDOWS_ERRORS = {10048: TAKEN, 10013: BLOCKED}  # used by another program, reserved by Windows
AGAIN = "--neu"  # makes the desktop program set up once more, see desktop/src/main.rs
FAILED = "Das hat nicht geklappt. Bitte noch einmal versuchen. Hilft das nicht, bitte start.cmd ausführen."


# what can be asked -------------------------------------------------------------


class Refused(Exception):
    """An answer for the person that is not a failure of the program."""

    def __init__(self, status: int, message: str, **more: Any):
        super().__init__(message)
        self.status, self.body = status, {"error": message, **more}


@dataclass
class Call:
    """One request. Settings are read anew every time, because commands and start.cmd change them meanwhile."""

    page: Page
    settings: Settings
    parts: dict[str, str]
    query: dict[str, str]
    body: Body

    def json(self) -> dict[str, Any]:
        if self.body.left > MAX_JSON:
            raise Refused(413, "Das ist zu groß.")
        try:
            data = json.loads(self.body.read() or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise Refused(400, "Die Anfrage ist unvollständig.")
        return data


class Body:
    """The bytes of a request, never more than it announced."""

    def __init__(self, stream, length: int):
        self.stream, self.left = stream, length

    def save(self, path: Path) -> None:
        with path.open("wb") as file:
            while data := self.read(1024 * 1024):
                file.write(data)

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(self.left if size < 0 else min(size, self.left))
        self.left -= len(data)
        return data


@dataclass(frozen=True)
class Route:
    method: str
    path: str  # names in braces stand for one part of the address
    run: Callable[[Call], dict[str, Any] | tuple[str, bytes]]

    def match(self, method: str, path: str) -> re.Match | None:
        return re.fullmatch(re.sub(r"{(\w+)}", r"(?P<\1>[\\w-]+)", self.path), path) if method == self.method else None


def get_state(call: Call) -> dict[str, Any]:
    """Name and addresses for the side bar and the last result of the checks."""
    page, settings = call.page, call.settings
    try:
        last = backup.last_success(settings)
    except (OSError, RuntimeError, KeyError):
        last = None  # the drive is not there, and the checks say so
    return {
        "name": settings["APP_NAME"],
        "version": VERSION,
        "chat": f"http://localhost:{settings['PORT_CHAT']}",
        "archive": f"http://localhost:{settings['PORT_ARCHIV']}",
        "backup": last.astimezone().isoformat() if last else None,
        "reports": {str(year): _time(written) for year, written in report.written(settings).items()},
        "max_upload": MAX_UPLOAD,
        "import_dirs": bool(settings.import_dirs),
        "checks": page.checks.state(),
        "update": page.updates.state(),
    }


def post_state(call: Call) -> dict[str, Any]:
    call.page.checks.start()
    call.page.updates.start()
    return get_state(call)


def post_version(call: Call) -> dict[str, Any]:
    """Look for a newer version right now, not only once a day."""
    call.page.updates.start(now=True)
    return get_state(call)


def get_numbers(call: Call) -> dict[str, Any]:
    year = call.query.get("jahr", "")
    return desk.numbers(_archive(call), call.settings, int(year) if year.isdecimal() else None)


def get_pipeline(call: Call) -> dict[str, Any]:
    """Where every new document is. The page asks every few seconds, so several windows share one look."""
    page = call.page
    with page.looking:
        if time.monotonic() - page.looked > LOOK:
            archive = _archive(call, 10)
            # Asked before the look, so that nothing that happens meanwhile is missed.
            mark = None if page.pipeline.get("items", True) else pipeline.mark(archive, call.settings)
            if mark is None or mark != page.mark:
                page.pipeline = pipeline.look(archive, reader.of(call.settings), call.settings, page.woken)
            page.mark, page.looked = mark, time.monotonic()
        return page.pipeline


def _archive(call: Call, timeout: float = 60) -> Paperless:
    """A new client each time: it remembers the fields, so a kept one would not know a new property."""
    if not call.settings.values.get("WORKER_TOKEN"):
        raise Refused(503, "Die Einrichtung ist noch nicht fertig. Bitte start.cmd ausführen.", archive=False)
    return Paperless(call.settings.paperless_url, call.settings["WORKER_TOKEN"], timeout)


def post_document(call: Call) -> dict[str, Any]:
    """One dropped file. The archive may need minutes for it, so the answer is only the name it has there."""
    name = file_name(call.query.get("name", ""))
    if why := pipeline.refused(name):
        raise Refused(415, why)
    if not call.body.left:
        raise Refused(400, "Die Datei ist leer.")
    if call.body.left > MAX_UPLOAD:
        raise Refused(413, "Die Datei ist zu groß, möglich sind 200 MB.")
    paperless = _archive(call)
    folder = call.settings.data_dir / UPLOADS / secrets.token_hex(8)
    folder.mkdir(parents=True)
    try:
        call.body.save(folder / name)
        if call.body.left:
            raise Refused(400, "Die Datei ist nicht vollständig angekommen. Bitte noch einmal ablegen.")
        excel = paperless.by_name("tags/")[model.TAG_EXCEL]["id"]
        importer.send(paperless, folder / name, excel)
        return {"name": name}
    except PaperlessError as e:
        if e.status != 400:
            raise  # the archive has a problem, not this file
        raise Refused(415, pipeline.BROKEN) from None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def file_name(name: str) -> str:
    """The name without folders and without what Windows does not allow. The archive makes the title of it."""
    name = re.split(r"[\\/]", name)[-1]
    path = Path(re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip(" ."))
    stem = "Beleg" if path.stem.upper() in RESERVED else path.stem
    return stem[:120] + path.suffix


RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{name}{n}" for name in ("COM", "LPT") for n in range(1, 10))}


def get_open(call: Call) -> dict[str, Any]:
    return desk.open_documents(_archive(call), call.settings)


def post_decision(call: Call) -> dict[str, Any]:
    """Confirm a document, only file it, or take that back."""
    if call.page.jobs.judging():
        raise Refused(409, "Gerade wird noch einmal geprüft. Bitte einen Moment warten und dann noch einmal klicken.")
    data, texts = call.json(), {}
    for part in ("seen", "values"):
        given = data.get(part)
        if not isinstance(given, dict) or not all(isinstance(value, str) for value in given.values()):
            raise Refused(400, "Die Anfrage ist unvollständig.")
        texts[part] = {name: given.get(name, "") for name in (*desk.FIELDS, "type")}
    try:
        return desk.decide(
            _archive(call), call.settings, _number(call), texts["seen"], data.get("status"), texts["values"]
        )
    except desk.Invalid as e:
        raise Refused(422, "Bitte die markierten Felder ansehen.", fields=e.fields) from None
    except desk.Conflict as e:
        if e.document is None:
            raise Refused(409, "Diesen Beleg gibt es im Archiv nicht mehr.", document=None) from None
        status = e.document["values"]["status"] or "noch nicht geprüft"
        text = "Dieser Beleg wurde inzwischen woanders geändert. " + (
            "Hier stehen jetzt die neuen Angaben."
            if status == model.PRUEFEN
            else f"Er steht dort auf „{status}“, hier wurde nichts überschrieben."
        )
        raise Refused(409, text, document=e.document) from None


def _number(call: Call) -> int:
    if not call.parts["id"].isdecimal():
        raise Refused(404, "Diesen Beleg gibt es nicht.")
    return int(call.parts["id"])


def get_picture(call: Call) -> tuple[str, bytes]:
    try:
        found = desk.picture(_archive(call), _number(call), small="klein" in call.query)
    except PaperlessError as e:
        if e.status == 404:  # deleted in the archive while it stood on the list
            raise Refused(404, "Diesen Beleg gibt es im Archiv nicht mehr.") from None
        raise
    if not found:
        raise Refused(415, "Für diese Art von Datei gibt es keine Vorschau.")
    return found


def wording(text: str) -> str:
    """Messages name start.cmd. In the desktop program a button of this page does the same."""
    if "start.cmd" not in text or not config.desktop_program():
        return text
    command = r'(?:\\")?start\.cmd(?:\\")?(?: danach)?(?: noch einmal)? (?:ausführen|öffnen|doppelklicken)'
    text = re.sub(command, "unter „Verwaltung“ auf „Neu starten“ klicken", text)
    return text.replace("start.cmd", "„Neu starten“ unter „Verwaltung“")


def allow_in_front() -> None:
    """Let what opens next come to the front. Windows grants this only to the program with the last input, and this
    server has no window. Without it a folder opened behind the page, as if the button did nothing."""
    import ctypes

    no_movement = (ctypes.c_byte * 40)()  # the structure INPUT: a mouse that moves by nothing
    ctypes.windll.user32.SendInput(1, no_movement, len(no_movement))
    anybody = -1
    ctypes.windll.user32.AllowSetForegroundWindow(anybody)


def post_open(call: Call) -> dict[str, Any]:
    """Open something in Windows. Only what stands in this list, never a path from the request."""
    settings, data = call.settings, call.json()
    year = data.get("year") if isinstance(data.get("year"), int) else 0
    places = {
        "eingang": lambda: settings.dir("INBOX_DIR"),
        "berichte": lambda: settings.dir("REPORT_DIR"),
        "bericht": lambda: report.report_path(settings, year),
        "importliste": lambda: settings.data_dir / importer.PREVIEW,
        "importfehler": lambda: settings.data_dir / importer.FAILED,
        "zugangsdaten": lambda: settings.data_dir / "zugangsdaten.txt",
        "start": lambda: ROOT / "start.cmd",
    }
    what = data.get("what")
    if not isinstance(what, str) or what not in places:
        raise Refused(400, "Das lässt sich hier nicht öffnen.")
    if what == "start" and (program := config.desktop_program()):
        allow_in_front()
        os.startfile(program, arguments=AGAIN)
        return {}
    path = places[what]()
    if not path.exists():
        missing = f"Für {year} gibt es noch keinen geprüften Beleg." if what == "bericht" else "Das fehlt gerade."
        raise Refused(404, missing)
    allow_in_front()
    os.startfile(path)
    return {}


def get_errors(call: Call) -> dict[str, Any]:
    page = call.page
    return {"since": page.started, "count": page.error_count, "last": list(page.errors)}


# everyday tasks ----------------------------------------------------------------


def get_jobs(call: Call) -> dict[str, Any]:
    return call.page.jobs.state()


def post_job(call: Call) -> dict[str, Any]:
    data = call.json()
    name, folder = str(data.get("name")), ""
    if name not in jobs.STEPS:
        raise Refused(400, "Diese Aufgabe gibt es nicht.")
    if name in ("vorschau", "import") and data.get("folder"):
        try:
            folder = wizard.clean_path(str(data["folder"]))
        except ValueError as e:
            raise Refused(422, str(e)) from None
    try:
        call.page.jobs.start(name, folder)
    except jobs.Busy as e:
        raise Refused(409, f"Gerade läuft noch {jobs.NAMES[e.name]}. Bitte warten, bis es fertig ist.") from None
    return call.page.jobs.state()


def post_stop(call: Call) -> dict[str, Any]:
    if not call.page.jobs.stop():
        raise Refused(409, "Gerade läuft nichts, was sich anhalten lässt.")
    return call.page.jobs.state()


def get_properties(call: Call) -> dict[str, Any]:
    """The list, and how many documents each property has. Only this number is missing (None) without the archive."""
    own = model.properties()
    documents: dict[str, int] = {}
    with suppress(Refused, PaperlessError, httpx.TransportError):
        paperless = _archive(call)
        found = model.own_choices(own.remembered, paperless.options(model.OBJEKT))
        documents = {
            p.name: provision.documents_with(paperless, model.OBJEKT, found[p.name]) if p.name in found else 0
            for p in own.items
        }
    return {
        "own": own.own_addresses,
        "properties": [
            {
                "name": p.name,
                "addresses": p.addresses,
                "place": p.place,
                "numbers": p.references,
                "documents": documents.get(p.name),
            }
            for p in own.items
        ],
    }


# Names of the page for the parts of objekte.yaml.
LIST_FIELDS = {
    "name": "name",
    "adressen": "addresses",
    "ort": "place",
    "kennungen": "numbers",
    "eigene_adressen": "own",
}


def post_property(call: Call) -> dict[str, Any]:
    """A new property, or with `seen` everything about one that is there."""
    data = call.json()
    seen = None if data.get("seen") is None else _entry(data["seen"])
    entry = _entry(data.get("entry"))
    entry = {"name": entry["name"].strip(), "adressen": _parts(entry["adressen"]), "ort": entry["ort"].strip(),
             "kennungen": _parts(entry["kennungen"])}  # fmt: skip
    entry["adressen"] = entry["adressen"] or [entry["name"]]

    def save(known: dict[str, Any]) -> None:
        if seen:
            properties.find(seen, known)
        # What was there before may stay, so that it does not stop another change.
        added = [address for address in entry["adressen"] if not seen or address not in seen["adressen"]]
        _check(properties.problems(entry | {"adressen": added}, known, seen and seen["name"]))
        if properties.without_number(added) and not data.get("confirmed"):
            text = f"{properties.WITHOUT_NUMBER} Zum Übernehmen noch einmal auf Speichern klicken."
            _check({"adressen": text}, confirm=True)
        if not seen:
            properties.save(entry)
        elif entry["name"] == seen["name"]:
            properties.change(seen, entry)
        else:
            option = _choice(call, seen["name"], entry["name"])
            # First, because a second try changes nothing here. The other way round it would find no property to change.
            workbook.rename_property(call.settings, seen["name"], entry["name"])
            properties.change(seen, entry, option)

    return _save(call, save)


def _choice(call: Call, old: str, new: str) -> str | None:
    """The id in the archive that a property takes along to its new name. None if the archive never had it."""
    try:
        paperless = _archive(call)
        options = paperless.options(model.OBJEKT)
        own = model.own_choices(model.properties().remembered, options)
        other = options.get(new)
        # A deleted property with documents. Under one name nobody could tell the two apart.
        taken = other and other not in own.values() and provision.documents_with(paperless, model.OBJEKT, other)
    except (Refused, PaperlessError, httpx.TransportError):
        text = "Das Archiv antwortet gerade nicht. Der Name lässt sich erst danach ändern, alles andere sofort."
        _check({"name": text})
    if taken:
        text = (
            "Im Archiv gehören noch Belege zu einer gelöschten Immobilie mit diesem Namen. Bitte einen anderen nehmen."
        )
        _check({"name": text})
    return own.get(old)


def post_property_removed(call: Call) -> dict[str, Any]:
    seen = _entry(call.json().get("seen"))
    return _save(call, lambda known: properties.remove(seen))


def post_own_address(call: Call) -> dict[str, Any]:
    data = call.json()
    seen, own = _texts(data.get("seen")), _parts(_texts(data.get("own")))

    def save(known: dict[str, Any]) -> None:
        _check(properties.problems({"eigene_adressen": [address for address in own if address not in seen]}, known))
        properties.set_own(seen, own)

    return _save(call, save)


def post_refused(call: Call) -> dict[str, Any]:
    """An address on documents that is none of the person's houses. Documents that waited only for this are free now."""
    (address,) = _texts([call.json().get("address")])
    if not address.strip():
        raise Refused(400, "Die Anfrage ist unvollständig.")
    with call.page.saving:
        properties.reject(address.strip())
    call.page.jobs.apply()
    return {}


def _save(call: Call, save: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """Change the list, which `save` gets as it is now, and let everything else follow in the background."""
    try:
        with call.page.saving:
            save(properties.read(properties.file()))
    except properties.Conflict:
        text = "Diese Angaben wurden inzwischen woanders geändert. Hier stehen jetzt die neuen."
        raise Refused(409, text, **get_properties(call)) from None
    call.page.jobs.apply()
    return get_properties(call)


def _check(found: dict[str, str], **more: Any) -> None:
    if found:
        fields = {LIST_FIELDS[key]: text for key, text in found.items()}
        raise Refused(422, "Bitte die markierten Felder ansehen.", fields=fields, **more)


def _entry(given: Any) -> dict[str, Any]:
    """A property from the page, with the names of the file. Only a whole one, because what is missing would be lost."""
    if not isinstance(given, dict):
        raise Refused(400, "Die Anfrage ist unvollständig.")
    name, place = _texts([given.get("name"), given.get("place")])
    return {
        "name": name,
        "adressen": _texts(given.get("addresses")),
        "ort": place,
        "kennungen": _texts(given.get("numbers")),
    }


def _texts(given: Any) -> list[str]:
    if not isinstance(given, list) or not all(isinstance(text, str) for text in given):
        raise Refused(400, "Die Anfrage ist unvollständig.")
    return given


def _parts(texts: list[str]) -> list[str]:
    """Without empty and double ones. Several in one text are separated as in the dialog."""
    parts = (part.strip() for text in texts for part in re.split(r"[;\n]", text))
    return list(dict.fromkeys(part for part in parts if part))


def get_mailboxes(call: Call) -> dict[str, Any]:
    """Needs the account of the person, so the page asks only when somebody looks at the list."""
    return {
        "accounts": mail.accounts(provision.admin(call.settings, wait=20)),
        "providers": [{"name": p.name, "guide": p.guide, "own_server": not p.host} for p in mail.PROVIDERS],
    }


def post_mailbox(call: Call) -> dict[str, Any]:
    """The password goes to the archive and nowhere else: no answer, no error and no note repeats it."""
    data = call.json()
    given = {key: str(data.get(key) or "").strip() for key in ("provider", "address", "password", "host", "user")}
    provider = next((p for p in mail.PROVIDERS if p.name == given["provider"]), None)
    if not provider:
        raise Refused(400, "Diesen Anbieter gibt es nicht.")
    fields = {"address": "Bitte die E-Mail-Adresse eingeben.", "password": "Bitte das App-Passwort eingeben."}
    if not provider.host:
        fields["host"] = "Bitte den Server eingeben, zum Beispiel imap.ihre-domain.de."
    found = {key: text for key, text in fields.items() if not given[key]}
    port = str(data.get("port") or "993").strip()
    if not (port.isascii() and port.isdecimal() and 0 < int(port) < 65536):
        found["port"] = "Bitte eine Zahl eingeben, meistens 993."
    if found:
        raise Refused(422, "Bitte die markierten Felder ansehen.", fields=found)
    try:
        text = mail.attach(
            provision.admin(call.settings, wait=20),
            provider,
            given["address"],
            given["password"],
            provider.host or given["host"],
            993 if provider.host else int(port),
            given["user"] or given["address"],
        )
    except mail.LoginFailed as e:
        raise Refused(422, "Bitte die markierten Felder ansehen.", fields={"password": str(e)}) from None
    return {"message": text}


def post_mailbox_removed(call: Call) -> dict[str, Any]:
    """The list comes along, because each look at it needs a login, and the archive allows five in a minute."""
    address = call.json().get("address")
    if not isinstance(address, str) or not address:
        raise Refused(400, "Die Anfrage ist unvollständig.")
    paperless = provision.admin(call.settings, wait=20)
    gone = mail.disconnect(paperless, address)
    accounts = mail.accounts(paperless)
    if not gone:
        raise Refused(409, "Dieses Postfach ist nicht mehr verbunden.", accounts=accounts)
    return {"message": "Das Postfach ist getrennt. Ihre Belege bleiben.", "accounts": accounts}


def post_end(call: Call) -> dict[str, Any]:
    if call.page.jobs.current:
        raise Refused(409, "Es läuft noch eine Aufgabe.")
    call.page.end()
    return {"pid": os.getpid()}


ROUTES = [
    Route("GET", "/api/stand", get_state),
    Route("POST", "/api/stand", post_state),
    Route("POST", "/api/version", post_version),
    Route("GET", "/api/zahlen", get_numbers),
    Route("GET", "/api/unterwegs", get_pipeline),
    Route("POST", "/api/belege", post_document),
    Route("GET", "/api/belege/offen", get_open),
    Route("POST", "/api/belege/{id}", post_decision),
    Route("GET", "/api/belege/{id}/bild", get_picture),
    Route("GET", "/api/auftrag", get_jobs),
    Route("POST", "/api/auftrag", post_job),
    Route("POST", "/api/auftrag/anhalten", post_stop),
    Route("GET", "/api/immobilien", get_properties),
    Route("POST", "/api/immobilien", post_property),
    Route("POST", "/api/immobilien/loeschen", post_property_removed),
    Route("POST", "/api/eigene-adresse", post_own_address),
    Route("POST", "/api/vorschlaege/ablehnen", post_refused),
    Route("GET", "/api/postfaecher", get_mailboxes),
    Route("POST", "/api/postfaecher", post_mailbox),
    Route("POST", "/api/postfaecher/trennen", post_mailbox_removed),
    Route("POST", "/api/oeffnen", post_open),
    Route("GET", "/api/fehler", get_errors),
    Route("POST", "/api/beenden", post_end),
]


# the server --------------------------------------------------------------------


class Checks:
    """The last result of the checks. They run in the background, so the page never waits for Docker."""

    def __init__(self, page: Page):
        self.page = page
        self.lock = threading.Lock()
        self.running = False
        self.time: str | None = None
        self.lines: list[dict[str, Any]] = []

    def state(self) -> dict[str, Any]:
        with self.lock:
            return {"running": self.running, "time": self.time, "lines": self.lines}

    def start(self) -> None:
        with self.lock:
            if self.running:
                return
            self.running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            lines = list(doctor.lines(config.load()))
        except Exception as e:  # the page has to show something, whatever happened
            self.page.note("Prüfung", e)
            lines = [doctor.Line(False, f"Die Prüfung ist abgebrochen ({type(e).__name__}).", "pruefung")]
        with self.lock:
            self.running = False
            self.time = _now()
            self.lines = [asdict(line) for line in lines]


class Page:
    """What lives as long as the server: the files as they were at the start, the last checks and the errors."""

    def __init__(self, settings: Settings):
        self.port, self.key = int(settings["PORT_START"]), settings["START_KEY"]
        self.started = _now()
        # Read once, so that an update on disk never mixes with the running program.
        self.files = {
            "/": ("text/html; charset=utf-8", (WEB / "index.html").read_bytes()),
            "/app.js": ("text/javascript; charset=utf-8", (WEB / "app.js").read_bytes()),
            "/style.css": ("text/css; charset=utf-8", (WEB / "style.css").read_bytes()),
            "/logo": _logo(settings),
        }
        self.checks = Checks(self)
        self.updates = update.Updates(self.note)
        self.jobs = jobs.Jobs()
        self.saving = threading.Lock()
        self.looking, self.looked, self.pipeline, self.mark = threading.Lock(), float("-inf"), {}, None
        self.woken: set[Path] = set()
        self.errors: deque[dict[str, str]] = deque(maxlen=50)
        self.error_count = 0
        self.ending = False

    def note(self, route: str, error: BaseException) -> None:
        """Only time, route and type: messages may contain names of files or text of documents."""
        self.error_count += 1
        self.errors.append({"time": _now(), "route": route, "type": type(error).__name__})

    def end(self) -> None:
        self.ending = True

    def outdated(self) -> bool:
        """After a change of the port or the key nobody can find this server any more."""
        try:
            values = config.load()
        except OSError:
            return False  # the file is being replaced right now
        return values.get("START_KEY") != self.key or values.get("PORT_START") != str(self.port)


def _now() -> str:
    return _time(time.time())


def _time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).astimezone().isoformat()


def _logo(settings: Settings) -> tuple[str, bytes]:
    own = settings.get("APP_LOGO")
    kind = PICTURES.get(Path(own).suffix.lower()) if own else None
    if kind:
        try:
            return kind, Path(own).read_bytes()
        except OSError:
            pass  # moved or deleted
    return PICTURES[".png"], (WEB / "logo.png").read_bytes()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "Startseite", ""
    timeout = 60  # seconds without a byte, then the connection is given up
    server: Server

    def do_GET(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self._send(411, {"error": "Die Anfrage ist unvollständig."})
            return
        self.body = Body(self.rfile, length)
        self._answer()
        while self.body.left and self.body.read(64 * 1024):
            if self.body.left > MAX_UPLOAD:  # the browser sees an answer only after it has sent everything
                self.close_connection = True
                break

    do_POST = do_GET

    def _answer(self) -> None:
        page = self.server.page
        path, _, query = self.path.partition("?")
        host = self.headers.get("Host")
        if host != f"{HOST}:{page.port}":
            # Other web sites can point their own name at this PC, but the browser then sends that name.
            if host == f"localhost:{page.port}" and path == "/" and self.command == "GET":
                self._send(302, {}, {"Location": f"http://{HOST}:{page.port}/"})
            else:
                self._send(403, {"error": "Diese Adresse ist hier nicht erlaubt."})
            return
        values = {name: given[0] for name, given in parse_qs(query).items()}
        if self.command == "GET" and path in page.files:
            self._send(200, page.files[path])
        elif self.command == "GET" and path == "/ping" and 0 < len(values.get("n", "")) <= 100:
            self._send(200, ("text/plain", _proof(page.key, page.port, values["n"]).encode()))
        elif not path.startswith("/api/"):
            self._send(404, {"error": "Das gibt es hier nicht."})
        elif not hmac.compare_digest(self.headers.get(KEY_HEADER, "").encode(), page.key.encode()):
            self._send(401, {"error": "Diese Seite braucht ihren Schlüssel."})
        else:
            self._run(path, values)

    def _run(self, path: str, query: dict[str, str]) -> None:
        page, started = self.server.page, {"X-Gestartet": self.server.page.started}
        route, match = next(((r, m) for r in ROUTES if (m := r.match(self.command, path))), (None, None))
        if not route:
            self._send(404, {"error": "Das gibt es hier nicht."}, started)
            return
        status = 200
        try:
            result = route.run(Call(page, config.load(), match.groupdict(), query, self.body))
        except Refused as e:
            status, result = e.status, e.body
        except httpx.TransportError:
            status, result = 503, {"error": "Das Archiv antwortet gerade nicht.", "archive": False}
        except RuntimeError as e:  # written for the person, in German
            page.note(route.path, e)
            status, result = 500, {"error": str(e)}
        except (ConnectionError, TimeoutError):  # the browser is gone
            self.close_connection = True
            return
        except Exception as e:
            page.note(route.path, e)
            status, result = 500, {"error": FAILED}
        self._send(status, result, started)

    def _send(self, status: int, content: dict | tuple[str, bytes], more: dict[str, str] | None = None) -> None:
        if isinstance(content, dict):
            content = "application/json; charset=utf-8", wording(json.dumps(content, ensure_ascii=False)).encode()
        self.send_response(status)
        for name, value in (HEADERS | {"Content-Type": content[0]} | (more or {})).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content[1])))
        self.end_headers()
        self.wfile.write(content[1])

    def send_error(self, code, message=None, explain=None) -> None:
        """Called by Python for requests it cannot read and for other methods. Its own answer repeats the request."""
        self.close_connection = True
        self._send(code, {"error": "Diese Anfrage ist hier nicht erlaubt."})

    def log_message(self, format, *args) -> None:
        """Nothing is logged: addresses and errors would show names of files and titles."""


class Server(ThreadingHTTPServer):
    # With True, which is the default, a second server could listen on the same port of Windows.
    allow_reuse_address = False
    next_look = 0.0

    def __init__(self, page: Page):
        self.page = page
        super().__init__((HOST, page.port), Handler)

    def server_bind(self) -> None:
        """Without the search for a host name in the base class, which can take seconds."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = HOST, self.server_address[1]

    def service_actions(self) -> None:
        """Called twice a second while the server runs."""
        if not self.page.ending and time.monotonic() > self.next_look:
            self.next_look = time.monotonic() + 5
            # Its children would end with it, so a running task is finished first.
            self.page.ending = not self.page.jobs.current and self.page.outdated()
        if self.page.ending:
            threading.Thread(target=self.shutdown, daemon=True).start()  # would wait for itself in this thread

    def handle_error(self, request, client_address) -> None:
        error = sys.exception()
        if error and not isinstance(error, (ConnectionError, TimeoutError)):
            self.page.note("Verbindung", error)


def serve(settings: Settings) -> int:
    """The server itself. Its exit code is the only thing it can tell the command that started it."""
    try:
        server = Server(Page(settings))
    except OSError as e:
        return WINDOWS_ERRORS.get(getattr(e, "winerror", None), 1)
    shutil.rmtree(settings.data_dir / UPLOADS, ignore_errors=True)  # left over when the PC was switched off
    with server:
        server.serve_forever()
    return 0


# start, find and end -----------------------------------------------------------


def address(settings: Settings) -> str:
    """Never localhost: another program could answer there under the same port, and would get the key."""
    return f"http://{HOST}:{settings['PORT_START']}"


def address_with_key(settings: Settings) -> str:
    """Browsers do not send the part after #, so the key appears in no request."""
    return f"{address(settings)}/#schluessel={settings['START_KEY']}"


def _proof(key: str, port: int, random: str) -> str:
    """Shows that somebody knows the key without showing the key."""
    return hmac.new(key.encode(), f"{port}:{random}".encode(), hashlib.sha256).hexdigest()


def running(settings: Settings) -> bool:
    """Whether our own page answers on the port. The key is sent nowhere before this is true."""
    key, random = settings.values.get("START_KEY"), secrets.token_urlsafe(16)
    if not key:
        return False
    try:
        # Windows tries a closed port for two seconds.
        answer = httpx.get(
            f"{address(settings)}/ping", params={"n": random}, timeout=httpx.Timeout(5, connect=0.5), trust_env=False
        )
    except httpx.HTTPError:
        return False
    expected = _proof(key, int(settings["PORT_START"]), random)
    return answer.status_code == 200 and hmac.compare_digest(answer.content, expected.encode())


def _ask(settings: Settings, method: str, path: str) -> httpx.Response:
    """Call the own page. Only after `running`."""
    headers = {KEY_HEADER: settings["START_KEY"]}
    return httpx.request(method, address(settings) + path, headers=headers, timeout=10, trust_env=False)


def errors(settings: Settings) -> dict[str, Any]:
    return _ask(settings, "GET", "/api/fehler").json()


def start(settings: Settings) -> None:
    """Start the page if it does not run. It keeps running when this window closes."""
    if running(settings):
        return
    if not settings.values.get("START_KEY"):
        raise RuntimeError("Die Einrichtung ist noch nicht fertig. Bitte start.cmd ausführen.")
    nothing = subprocess.DEVNULL
    # With this flag the server owns a console that nobody sees, and the programs it calls use that one.
    child = subprocess.Popen(
        [sys.executable, "-m", "steuer.cli", "startseite", "--serve"],
        cwd=ROOT, stdin=nothing, stdout=nothing, stderr=nothing, creationflags=subprocess.CREATE_NO_WINDOW,
    )  # fmt: skip
    end = time.monotonic() + 30
    while time.monotonic() < end:
        code = child.poll()
        if running(settings):  # also when another start was faster, then this child has ended
            return
        if code is not None:
            break
        time.sleep(0.1)
    port = settings["PORT_START"]
    change = f"Bitte einen anderen eintragen: uv run steuer config set PORT_START {int(port) + 1}"
    if code == TAKEN:
        raise RuntimeError(f"Port {port} für die Startseite wird schon von einem anderen Programm benutzt. {change}")
    if code == BLOCKED:
        raise RuntimeError(f"Windows gibt Port {port} für die Startseite nicht frei. {change}")
    raise RuntimeError("Die Startseite ist nicht gestartet. Bitte start.cmd noch einmal ausführen.")


def stop(settings: Settings) -> bool:
    """End the page and wait until it is gone. False if it has to finish something first."""
    if not running(settings):
        return True
    answer = _ask(settings, "POST", "/api/beenden")
    if answer.status_code == 409:
        return False
    answer.raise_for_status()
    _wait_for_end(answer.json()["pid"])
    return True


def _wait_for_end(pid: int) -> None:
    """Until then Windows keeps the files of the process locked, and the port is taken."""
    import ctypes

    synchronize, milliseconds = 0x00100000, 15_000
    handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, pid)
    if handle:
        ctypes.windll.kernel32.WaitForSingleObject(handle, milliseconds)
        ctypes.windll.kernel32.CloseHandle(handle)


def renew(settings: Settings) -> None:
    """The page always runs the program that is on disk."""
    if stop(settings):
        start(settings)
    else:
        print("Auf der Startseite läuft gerade eine Aufgabe. Die Seite wird beim nächsten Start erneuert.")


def open_page(settings: Settings) -> None:
    """Show it in the browser. With the key, so only after the page has proven that it is ours."""
    start(settings)
    webbrowser.open(address_with_key(settings))


# shortcuts ---------------------------------------------------------------------


def shortcuts(settings: Settings) -> None:
    """Desktop and start with Windows, as the person has decided. Written again each time, so they follow an update."""
    if os.environ.get("STEUER_ENV") or not (wanted := settings.get("AUTOSTART")):
        return  # a test installation leaves no traces on the PC
    try:
        _write_shortcuts(settings, *_shell_folders(), wanted == "ja")
    except (OSError, subprocess.SubprocessError):
        print("Die Verknüpfung auf dem Desktop ließ sich nicht anlegen. Die Startseite öffnet auch start.cmd.")


def _shell_folders() -> tuple[Path, Path]:
    """Desktop and Startup of this user. Windows knows where they are, also when OneDrive has moved them."""
    import ctypes

    folders = []
    for number in (0x10, 0x07):  # CSIDL_DESKTOPDIRECTORY, CSIDL_STARTUP
        found = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, number, None, 0, found):
            raise OSError("no such folder")
        folders.append(Path(found.value))
    return folders[0], folders[1]


def _write_shortcuts(settings: Settings, desktop: Path, startup: Path, wanted: bool) -> None:
    name = re.sub(r'[<>:"/\\|?*]', " ", settings["APP_NAME"]).strip(" .") or "Startseite"
    paths = {desktop / f"{name}.lnk": ["-Open"], startup / f"{name}.lnk": []} if wanted else {}
    for folder in (desktop, startup):
        for old in folder.glob("*.lnk"):
            if old not in paths and _is_own(old):  # also the one with an earlier name
                old.unlink()
    for path, extra in paths.items():
        if path.exists() and not _is_own(path):
            print(f"Eine andere Verknüpfung heißt schon „{name}“. Sie bleibt, wie sie ist.")
            continue
        _write_shortcut(settings, path, extra)


def _is_own(shortcut: Path) -> bool:
    """Whether it starts this program, from whatever folder: after an update in a new folder the old one is replaced."""
    with suppress(OSError):
        return "\\src\\steuer\\starter.py".encode("utf-16-le") in shortcut.read_bytes()
    return False


def _write_shortcut(settings: Settings, path: Path, extra: list[str]) -> None:
    """Not the Python in .venv: its pythonw.exe opens a console window."""
    own = Path(settings.get("APP_LOGO") or WEB)
    neutral = WEB / "logo.png"
    for picture in (own, neutral) if own.is_file() and own.suffix.lower() != ".svg" else (neutral,):
        done = subprocess.run(
            [
                POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts" / "shortcut.ps1"),
                "-Shortcut", str(path), "-Python", str(Path(sys.base_prefix, "pythonw.exe")),
                "-Starter", str(Path(__file__).with_name("starter.py")), "-Picture", str(picture),
                "-Icon", str(settings.data_dir / "startseite.ico"), *extra,
            ],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        if done.returncode == 0:
            return
    raise OSError("no shortcut")


# command -----------------------------------------------------------------------


def _run(args) -> int:
    settings = config.load()
    if args.serve:
        return serve(settings)
    if args.stop:
        if not stop(settings):
            print("Auf der Startseite läuft gerade eine Aufgabe. Bitte später noch einmal versuchen.")
            return 1
        return 0
    if args.open:
        open_page(settings)
    else:
        start(settings)
    print(f"Die Startseite läuft: {address(settings)}")
    return 0


def register(commands) -> None:
    parser = commands.add_parser("startseite", help="die Startseite starten, öffnen oder beenden")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--open", action="store_true", help="auch im Browser öffnen")
    action.add_argument("--stop", action="store_true", help="beenden")
    action.add_argument("--serve", action="store_true", help="der Server selbst, startet von allein")
    parser.set_defaults(run=_run)
