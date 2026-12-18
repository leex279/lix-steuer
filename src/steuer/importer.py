"""Copies of existing folders into the archive, and the workbooks of EXCEL_DIR kept current there.

Source files are only ever opened for reading. The archive recognises files by their SHA-256, so every import can be
interrupted and repeated: what is already there is found again and at most gets its missing note.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx

from . import model, records
from . import settings as config
from .paperless import Paperless, PaperlessError
from .settings import Settings

TYPES = {
    "PDF": (".pdf",),
    "Bilder": (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".heic", ".gif", ".bmp"),
    "Office-Dokumente": (".docx", ".doc", ".odt", ".rtf", ".pptx", ".ppt", ".odp"),
    "Tabellen": model.SPREADSHEETS,
}
KINDS = {suffix: kind for kind, suffixes in TYPES.items() for suffix in suffixes}
OWN_DIRS = ("ARCHIVE_DIR", "INBOX_DIR", "REPORT_DIR", "BACKUP_DIR", "DATA_DIR")
# Paperless would archive only the text of the mail and drop the invoice attached to it.
MAILS = (".eml", ".msg")
MAIL_HINT = "E-Mail-Dateien: bitte öffnen und den Anhang in den Eingang legen"
LOCK_FILE = "~$"  # Excel and Word create these while a file is open
PREVIEW, FAILED = "import-vorschau.txt", "import-fehler.txt"
ORIGINAL, WORKBOOK = "Original: ", "Excel-Ordner: "  # notes at the document

IN_FLIGHT = 10  # uploads the archive may work on at the same time
PATIENCE = 30 * 60  # seconds for one file; a long scan on a slow PC takes many minutes
TABLE_STATE = "tabellen.json"
TABLE_PATIENCE = 120


def register(commands) -> None:
    parser = commands.add_parser("import", help="vorhandene Ordner ins Archiv kopieren (zuerst nur eine Vorschau)")
    parser.add_argument("ordner", nargs="?", type=Path, help="ohne Angabe: die Ordner aus der Einrichtung")
    parser.add_argument("--year", type=int, metavar="JAHR", help="nur Dateien aus diesem Jahr")
    parser.add_argument("--go", action="store_true", help="wirklich kopieren")
    parser.set_defaults(run=run)


def run(args) -> int:
    settings = config.load()
    folders = [args.ordner.resolve()] if args.ordner else settings.import_dirs
    if not folders:
        print("Es ist kein Ordner angegeben. So geht es: uv run steuer import ORDNER")
        return 1
    if any(not folder.is_dir() for folder in folders):
        print("Mindestens ein Ordner ist nicht erreichbar. Ist das Laufwerk angeschlossen und der Name richtig?")
        return 1
    own = [settings.dir(key) for key in OWN_DIRS if settings.get(key)]
    plan = find(folders, own, args.year, settings.dir("EXCEL_DIR") if settings.get("EXCEL_DIR") else None)
    write_preview(settings.data_dir / PREVIEW, plan)
    print(summary(plan, args.year))
    print(f"Die vollständige Liste steht in {settings.data_dir / PREVIEW}")
    if not args.go:
        print("\nDas war nur eine Vorschau. Zum Kopieren denselben Befehl mit --go am Ende ausführen.")
        return 0
    if not settings.get("WORKER_TOKEN"):
        print("Die Einrichtung ist noch nicht fertig. Bitte start.cmd ausführen.")
        return 1
    try:
        done, failed = upload_all(Paperless(settings.paperless_url, settings["WORKER_TOKEN"]), plan.files)
    except KeyboardInterrupt:
        print("\nAbgebrochen. Derselbe Befehl macht später dort weiter.")
        return 1
    except (httpx.TransportError, PaperlessError):
        print("\nDas Archiv antwortet nicht richtig. Läuft Docker Desktop? Danach macht derselbe Befehl dort weiter.")
        return 1
    print(f"\nFertig: {done['neu']} Dateien übernommen, {done['vorhanden']} waren schon im Archiv.")
    if done["papierkorb"]:
        print(f"{done['papierkorb']} Dateien liegen im Papierkorb des Archivs und wurden nicht noch einmal übernommen.")
    if done["offen"]:
        print(
            f"{done['offen']} Dateien verarbeitet das Archiv noch. Bitte denselben Befehl später noch einmal ausführen."
        )
    if failed:
        path = settings.data_dir / FAILED
        path.write_text("\n".join(map(str, failed)) + "\n", "utf-8")
        print(f"{len(failed)} Dateien konnten nicht übernommen werden, zum Beispiel weil sie beschädigt sind oder ein")
        print(f"Passwort haben. Sie stehen in {path}")
    return 1 if failed else 0


# what would be imported ------------------------------------------------------


@dataclass
class Plan:
    files: list[Path] = field(default_factory=list)
    skipped: dict[Path, str] = field(default_factory=dict)  # with the reason
    other_years: list[Path] = field(default_factory=list)
    synced: list[Path] = field(default_factory=list)  # workbooks that `sync_workbooks` takes care of
    rules: Counter = field(default_factory=Counter)  # how the year of the files was found
    unreadable: int = 0  # folders
    own_folders: bool = False  # the archive itself was among them


def find(folders: Iterable[Path], own: Iterable[Path], year: int | None, workbooks: Path | None = None) -> Plan:
    """`own`: folders of this program, never imported. `workbooks`: EXCEL_DIR, which may lie among the folders."""
    plan, own, seen = Plan(), {p.resolve() for p in own}, set()
    workbooks = workbooks.resolve() if workbooks else None

    def unreadable(_: OSError) -> None:
        plan.unreadable += 1

    for top in folders:
        if own & {top.resolve(), *top.resolve().parents}:
            plan.own_folders = True
            continue
        for folder, subfolders, names in os.walk(top, onerror=unreadable):
            ours = {s for s in subfolders if (Path(folder) / s).resolve() in own}
            plan.own_folders |= bool(ours)
            subfolders[:] = sorted(set(subfolders) - ours)
            synced = workbooks is not None and Path(folder).resolve().is_relative_to(workbooks)
            for name in sorted(names):
                path = Path(folder) / name
                if path not in seen:  # chosen folders may contain each other
                    seen.add(path)
                    _sort_in(plan, path, year, synced)
    return plan


def _sort_in(plan: Plan, path: Path, year: int | None, synced: bool) -> None:
    if path.name.startswith(LOCK_FILE):
        plan.skipped[path] = "Sperrdatei von Office"
        return
    if path.suffix.lower() in MAILS:
        plan.skipped[path] = MAIL_HINT
        return
    if path.suffix.lower() not in KINDS:
        plan.skipped[path] = path.suffix.lower() or "ohne Endung"
        return
    try:
        info = path.stat()
    except OSError:
        plan.skipped[path] = "nicht lesbar"
        return
    if info.st_size == 0:
        plan.skipped[path] = "leere Datei"
        return
    if synced and path.suffix.lower() in model.SPREADSHEETS:
        plan.synced.append(path)
        return
    if year is not None:
        years, rule = years_of(path), "Name"
        if not years:
            years, rule = {datetime.fromtimestamp(info.st_mtime).year}, "Datum"
        if year not in years:
            plan.other_years.append(path)
            return
        plan.rules[rule] += 1
    plan.files.append(path)


def years_of(path: Path) -> set[int]:
    """Years in the path, also as part of 20250314. The file name counts first, then the closest folder."""
    for part in (path.stem, *reversed(path.parts[:-1])):
        found = {int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d\d)(?=(?:[01]\d[0-3]\d)?(?!\d))", part)}
        if found := {y for y in found if 1990 <= y <= date.today().year + 1}:
            return found
    return set()


def summary(plan: Plan, year: int | None) -> str:
    """Counts only. The names are in the preview file."""
    lines = [f"Gefunden: {len(plan.files)} Dateien" + (f" für das Jahr {year}" if year is not None else "")]
    lines += _counts(KINDS[p.suffix.lower()] for p in plan.files)
    if year is not None:
        lines.append(
            f"Jahr erkannt: {plan.rules['Name']} am Datei- oder Ordnernamen, {plan.rules['Datum']} am Dateidatum."
        )
        lines.append(f"Andere Jahre: {len(plan.other_years)} Dateien, sie bleiben außen vor.")
    if plan.synced:
        lines.append(f"Tabellen: {len(plan.synced)} Dateien werden schon über den Excel-Ordner übernommen.")
    if plan.skipped:
        lines.append(f"Übersprungen: {len(plan.skipped)} Dateien")
        lines += _counts(plan.skipped.values())
    if plan.own_folders:
        lines.append("Die Ordner, die dieses Programm selbst benutzt, sind ausgenommen.")
    if plan.unreadable:
        lines.append(f"Achtung: {plan.unreadable} Unterordner ließen sich nicht öffnen und fehlen hier.")
    return "\n".join(lines)


def _counts(kinds: Iterable[str]) -> list[str]:
    return [f"  {n:6} {kind}" for kind, n in Counter(kinds).most_common()]


def write_preview(path: Path, plan: Plan) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# Wird kopiert: {len(plan.files)}", *map(str, plan.files)]
    lines += ["", f"# Übersprungen: {len(plan.skipped)}", *(f"{p}\t({why})" for p, why in plan.skipped.items())]
    lines += ["", f"# Andere Jahre: {len(plan.other_years)}", *map(str, plan.other_years)]
    lines += ["", f"# Schon über den Excel-Ordner: {len(plan.synced)}", *map(str, plan.synced)]
    path.write_text("\n".join(lines) + "\n", "utf-8", errors="replace")


# upload ----------------------------------------------------------------------


def upload_all(paperless: Paperless, files: list[Path]) -> tuple[Counter, list[Path]]:
    """Returns the number of files per outcome, and the files that failed."""
    excel = paperless.by_name("tags/")[model.TAG_EXCEL]["id"]
    done, failed, running = Counter(), [], deque()

    def finish() -> None:
        path, task = running.popleft()
        try:
            result, document = outcome(paperless, paperless.wait_task(task, PATIENCE))
        except TimeoutError:
            result, document = "offen", None
        done[result] += 1
        if result == "fehler":
            failed.append(path)
        elif document:
            _note(paperless, document, f"{ORIGINAL}{path}")

    for number, path in enumerate(files, 1):
        try:
            known = paperless.get("documents/", checksum__iexact=checksum(path), fields="id")["results"]
            if known:
                done["vorhanden"] += 1
                _note(paperless, known[0]["id"], f"{ORIGINAL}{path}")
            else:
                running.append((path, send(paperless, path, excel)))
        except (OSError, PaperlessError) as e:
            if isinstance(e, PaperlessError) and e.status != 400:
                raise  # the archive has a problem, not this file
            done["fehler"] += 1
            failed.append(path)
        if len(running) >= IN_FLIGHT:
            finish()
        print(f"\r{number - len(running)} von {len(files)} Dateien", end="", flush=True)
    while running:
        finish()
        print(f"\r{len(files) - len(running)} von {len(files)} Dateien", end="", flush=True)
    return done, failed


def checksum(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def send(paperless: Paperless, path: Path, excel: int) -> str:
    """Upload one file and return its task. `excel` is the tag that keeps the reader away from spreadsheets."""
    tags = {"tags": excel} if path.suffix.lower() in model.SPREADSHEETS else {}
    return paperless.upload(path, **tags)


def outcome(paperless: Paperless, task: dict) -> tuple[str, int | None]:
    """What became of a finished upload: neu, vorhanden, papierkorb or fehler, and the id of the document."""
    result = task["result_data"] or {}
    if "duplicate_of" in result:  # the archive reports this as a failure
        if result.get("duplicate_in_trash"):
            return "papierkorb", None
        # The twin may be an older version; notes belong to the document itself.
        return "vorhanden", paperless.get(f"documents/{result['duplicate_of']}/root/")["root_id"]
    if str(task["status"]).upper() != "SUCCESS" or "document_id" not in result:
        return "fehler", None
    return "neu", result["document_id"]


def _note(paperless: Paperless, document_id: int, text: str) -> None:
    path = f"documents/{document_id}/notes/"
    if all(note["note"] != text for note in paperless.get(path)):
        paperless.post(path, {"note": text})


# workbooks -------------------------------------------------------------------


def sync_workbooks(paperless: Paperless, settings: Settings) -> dict[str, int]:
    """Every workbook in EXCEL_DIR is one document, and a changed workbook becomes its next version.

    The note with the path and the checksums in the archive tell what is current. The state file holds only what the
    archive cannot know: uploads it has not finished, and files it has refused. An older state of a workbook that comes
    back byte for byte is refused as well; the archive then keeps the last version until the workbook is saved again.
    """
    if not settings.get("EXCEL_DIR"):
        return {}
    folder, state_path = settings.dir("EXCEL_DIR"), records.state_dir(settings) / TABLE_STATE
    state = _load(state_path)
    counts: Counter = Counter()
    _settle(paperless, state, counts)

    excel = paperless.by_name("tags/")[model.TAG_EXCEL]["id"]
    by_path, by_sum = {}, {}
    for document in paperless.all("documents/", tags__id__all=excel, fields="id,notes,versions", ordering="id"):
        document["checksums"] = [v["checksum"] for v in document["versions"]]  # newest first
        by_sum[document["checksums"][0]] = document
        for note in document["notes"]:
            if note["note"].startswith(WORKBOOK):
                by_path[note["note"].removeprefix(WORKBOOK)] = document
    files = {path.relative_to(folder).as_posix(): path for path in _workbooks(folder)}
    users = Counter(by_path[name]["id"] for name in files if name in by_path)

    for name, path in files.items():
        if name in state["offen"]:
            continue
        try:
            digest = checksum(path)
            if state["abgelehnt"].get(name) == digest:
                continue
            state["abgelehnt"].pop(name, None)
            document = by_path.get(name)
            if document and document["checksums"][0] == digest:
                continue
            if document is None and digest in by_sum:  # imported before, or renamed
                _note(paperless, by_sum[digest]["id"], WORKBOOK + name)
                continue
            # Two equal files share one document until one of them changes.
            if document and users[document["id"]] == 1:
                with path.open("rb") as f:
                    url = f"documents/{document['id']}/update_version/"
                    task = paperless.request("POST", url, files={"document": (path.name, f)})
                state["offen"][name] = {"aufgabe": task, "summe": digest, "neu": False}
            else:
                title = Path(name).with_suffix("").as_posix().replace("/", " - ")[:128]
                task = paperless.upload(path, tags=excel, title=title)
                state["offen"][name] = {"aufgabe": task, "summe": digest, "neu": True}
        except OSError:
            counts["gesperrt"] += 1  # open in another program; the next round tries again
        except PaperlessError as e:
            if e.status != 400:
                raise
            state["abgelehnt"][name] = digest
        _save(state_path, state)
    _settle(paperless, state, counts)
    state["abgelehnt"] = {name: digest for name, digest in state["abgelehnt"].items() if name in files}
    _save(state_path, state)
    return {**counts, "abgelehnt": len(state["abgelehnt"]), "offen": len(state["offen"])}


def _workbooks(folder: Path) -> list[Path]:
    if not folder.is_dir():
        raise FileNotFoundError("EXCEL_DIR")
    return sorted(
        path
        for path in folder.rglob("*")
        if path.suffix.lower() in model.SPREADSHEETS and not path.name.startswith(LOCK_FILE) and path.stat().st_size
    )


def _settle(paperless: Paperless, state: dict[str, Any], counts: Counter) -> None:
    """Take note of finished uploads. During a large import the archive may need hours, so do not upload twice."""
    for name, item in list(state["offen"].items()):
        try:
            result, document = outcome(paperless, paperless.wait_task(item["aufgabe"], TABLE_PATIENCE))
        except TimeoutError:
            if paperless.get("tasks/", task_id=item["aufgabe"])["count"]:
                return  # the others were uploaded later
            del state["offen"][name]  # forgotten by the archive, for example after a restore
            continue
        if result == "neu":
            counts["neu" if item["neu"] else "aktualisiert"] += 1
        elif result != "vorhanden" or not item["neu"] or _current(paperless, document) != item["summe"]:
            state["abgelehnt"][name] = item["summe"]
            document = None
        if item["neu"] and document:
            _note(paperless, document, WORKBOOK + name)
        del state["offen"][name]


def _current(paperless: Paperless, document_id: int) -> str:
    return paperless.get(f"documents/{document_id}/", fields="versions")["versions"][0]["checksum"]


def _load(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"offen": {}, "abgelehnt": {}}


def _save(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    records.replace_file(path, json.dumps(state, ensure_ascii=False, indent=1).encode())
