"""The recurring work: judge what the reader has read, keep workbooks in the archive current, write the Excel files.

The reader (Paperless-AI) removes the tag `ki-lesen` in the same request that writes its values. So a document without
this tag is ready. If reading fails, the tag stays forever and nobody is told; `_waiting` finds those documents.
"""

from __future__ import annotations

import json
import re
import signal
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any

import httpx

from . import checks, model, records
from . import settings as config
from .paperless import Paperless, PaperlessError
from .settings import Settings

STATE_FILE = "worker.json"
NOTE = "Bitte prüfen: "  # also marks a document that the worker, not a person, put on the list
NO_TEXT = "Im Dokument ist kein lesbarer Text. Bitte die Werte von Hand eintragen."
NOT_READ = "Das Dokument konnte nicht automatisch gelesen werden. Bitte die Werte von Hand eintragen."

# How long a document may wait for the reader, counted only while the worker runs. The reader takes documents in the
# order they arrived: if it already did a later one, it failed on this one. The first in line may just have to wait
# for Ollama.
OVERTAKEN, FIRST_IN_LINE = timedelta(hours=2).total_seconds(), timedelta(hours=24).total_seconds()
JUST_ADDED = timedelta(hours=1)
MIN_TEXT = 10  # the reader skips documents with fewer characters

LOCK_FILE = "laeuft"
BEAT, DEAD = 10.0, 60.0  # seconds: how often the owner of the lock shows a sign of life, and how long it may be missing

STOP = threading.Event()


def register(commands) -> None:
    parser = commands.add_parser("worker", help="Belege prüfen und Excel-Dateien schreiben (läuft sonst von selbst)")
    parser.add_argument("--once", action="store_true", help="nur einmal, dann beenden")
    parser.set_defaults(run=run)
    again = commands.add_parser("pruefen", help="neue Belege sofort prüfen")
    again.add_argument(
        "--nochmal", action="store_true", help="auch die, bei denen das Programm schon „prüfen“ gesetzt hat"
    )
    again.set_defaults(run=run_check)


def run(args) -> int:
    settings = config.load()
    paperless = connect(settings)
    if paperless is None:
        return 1
    if args.once:
        return 1 if cycle(paperless, settings)["fehler"] else 0
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: STOP.set())
    while not STOP.is_set():
        if _wait_until_ready(paperless):
            with suppress(KeyboardInterrupt):  # stopped while another run was still busy
                cycle(paperless, settings)
        STOP.wait(_interval(settings))
    log("Beendet.")
    return 0


def run_check(args) -> int:
    settings = config.load()
    paperless = connect(settings)
    if paperless is None:
        return 1
    with alone(settings):
        if args.nochmal:
            judge_again(paperless)
        state = _load(settings)
        counts, failed = judge_documents(paperless, settings, state)
        _save(settings, state)
    print(_summary(counts, state["wartend"]))
    if failed:
        print(f"{failed} Belege konnten nicht geprüft werden. Bitte später noch einmal versuchen.")
    return 1 if failed else 0


def connect(settings: Settings) -> Paperless | None:
    if not settings.get("WORKER_TOKEN"):
        print("Die Einrichtung ist noch nicht fertig. Bitte start.cmd ausführen.", flush=True)
        return None
    return Paperless(settings.paperless_url, settings["WORKER_TOKEN"])


def log(text: str) -> None:
    print(f"{datetime.now():%d.%m. %H:%M} {text}", flush=True)


@contextmanager
def alone(settings: Settings) -> Iterator[None]:
    """Let the container and a command on the PC work one after the other. Both see the same folder.

    Together they would write notes twice and upload a new workbook twice. It is a file, because locks of the system do
    not reach across the border of the container. The clocks of both sides may differ, so a crashed owner is recognised
    by a file that no longer changes.
    """
    path = records.state_dir(settings) / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    seen, since, owner = None, time.monotonic(), False
    while not (owner or STOP.is_set()):
        try:
            path.touch(exist_ok=False)
            owner = True
        except OSError:  # also "access denied", while Windows is still deleting the file
            mark = None
            with suppress(OSError):
                mark = path.read_text("utf-8")
            if seen is None and mark is not None:
                log("Es läuft schon eine Prüfung. Ich warte, bis sie fertig ist.")
            if mark != seen:
                seen, since = mark, time.monotonic()
            elif time.monotonic() - since > DEAD:
                if mark is None:
                    raise  # the folder itself is the problem
                _release(path)
            STOP.wait(min(1.0, BEAT))

    if not owner:
        raise KeyboardInterrupt  # stopped while waiting: the work inside belongs to somebody else

    done = threading.Event()

    def beat() -> None:
        count = 0
        while not done.wait(BEAT):
            count += 1
            with suppress(OSError):  # the next beat tries again
                path.write_text(str(count), "utf-8")

    heart = threading.Thread(target=beat, daemon=True)
    heart.start()
    try:
        yield
    finally:
        done.set()
        heart.join()
        _release(path)


def _release(path: Path) -> None:
    """Windows refuses while the other side is just looking at the file. If it stays, it is taken over after DEAD."""
    for _ in range(20):
        with suppress(OSError):
            path.unlink(missing_ok=True)
            return
        time.sleep(0.05)


def _interval(settings: Settings) -> int:
    return int(settings.get("WORKER_SECONDS", "900"))


def _wait_until_ready(paperless: Paperless) -> bool:
    """False if the worker was stopped meanwhile."""
    said = ""
    while not STOP.is_set():
        try:
            paperless.get("documents/", page_size=1, fields="id")
            return True
        except httpx.TransportError:
            message = "Das Archiv ist noch nicht bereit. Ich warte."
        except PaperlessError as e:
            message = "Das Archiv ist noch nicht bereit. Ich warte."
            if e.status in (401, 403):
                message = "Der Zugang zum Archiv gilt nicht mehr. Bitte start.cmd ausführen."
        if message != said:
            log(message)
            said = message
        STOP.wait(15)
    return False


# one round -------------------------------------------------------------------


def cycle(paperless: Paperless, settings: Settings) -> dict[str, Any]:
    """Everything once. A step that fails does not stop the others. Returns the state that was saved."""
    with alone(settings):
        return _cycle(paperless, settings)


def _cycle(paperless: Paperless, settings: Settings) -> dict[str, Any]:
    state = _load(settings)
    failed: list[str] = []
    outcome: dict[str, Any] = {}

    def judge() -> Counter:
        counts, errors = judge_documents(paperless, settings, state)
        if errors:
            failed.append("Belege")
            log(f"{errors} Belege konnten nicht geprüft werden. Der nächste Durchgang versucht es wieder.")
        return counts

    # Imported here, so that a broken module stops only its own step.
    steps: dict[str, Callable[[], Any]] = {
        "Belege": judge,
        "Tabellen": lambda: _module("importer").sync_workbooks(paperless, settings),
        "Übersicht": lambda: _module("report").write_reports(paperless, settings),
        "Verbundene Excel-Dateien": lambda: _module("workbook").sync_rows(paperless, settings),
    }
    for name, step in steps.items():
        if STOP.is_set():
            break
        try:
            outcome[name] = step()
        except Exception as e:  # the next steps and the next round must go on; the state file shows it
            failed.append(name)
            log(f"Schritt „{name}“ ist fehlgeschlagen: {describe(e)}")
    state |= {
        "zeit": datetime.now().astimezone().isoformat(timespec="seconds"),
        "belege": dict(outcome.get("Belege") or {}),
        "tabellen": outcome.get("Tabellen") or {},
        "fehler": list(dict.fromkeys(failed)),
    }
    _save(settings, state)
    log(_summary(state["belege"], state["wartend"]))
    return state


def _module(name: str):
    return import_module(f"steuer.{name}")


def describe(error: Exception) -> str:
    """Messages of other errors may contain paths or document text."""
    return str(error) if isinstance(error, PaperlessError) else type(error).__name__


def _summary(counts: dict[str, int], waiting: int) -> str:
    done = ", ".join(f"{n} {status}" for status, n in sorted(counts.items())) or "nichts Neues"
    return f"Belege: {done}" + (f" ({waiting} warten noch auf das Lesen)" if waiting else "")


def _load(settings: Settings) -> dict[str, Any]:
    """`geduld`: seconds that stuck documents have waited. `gelesen_bis`: highest id the reader has done."""
    path = records.state_dir(settings) / STATE_FILE
    empty = {"zeit": None, "wartend": 0, "geduld": {}, "gelesen_bis": 0}
    try:
        return empty | json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return empty


def _save(settings: Settings, state: dict[str, Any]) -> None:
    path = records.state_dir(settings) / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    records.replace_file(path, json.dumps(state, ensure_ascii=False, indent=1).encode())


# documents -------------------------------------------------------------------


def judge_documents(paperless: Paperless, settings: Settings, state: dict[str, Any]) -> tuple[Counter, int]:
    """Give every document that has been read its state. Returns the number per state and the number of failures."""
    paperless.refresh()  # categories and properties may have changed since the last round
    model.categories.cache_clear()
    if missing := [name for name in model.FIELDS if name not in paperless.fields]:
        raise RuntimeError(f"{len(missing)} Felder fehlen im Archiv")
    tags = paperless.by_name("tags/")
    read, excel = tags[model.TAG_READ]["id"], tags[model.TAG_EXCEL]["id"]
    types = {t["id"]: t["name"] for t in paperless.all("document_types/")}
    properties = model.properties()

    counts: Counter = Counter()
    given_up, failed = _waiting(paperless, read, excel, state, _interval(settings))

    def judge(row: dict) -> None:
        if _is_table(row):
            _set_tags(paperless, row, add=excel)
        elif status := _judge_one(paperless, row, types, properties, row["id"] in given_up, state):
            counts[status] += 1

    # Without `content`, and as a list first: judging takes documents out of this very query.
    ready = list(
        paperless.all(
            "documents/",
            custom_field_query=_no_state(),
            tags__id__none=f"{read},{excel}",
            fields="id,added,tags,original_file_name",
            ordering="id",
        )
    )
    return counts, failed + _each(ready, judge)


def _each(rows: list[dict], handle: Callable[[dict], None]) -> int:
    """Handle every document. One that fails must not hold up the others. Returns the number of failures."""
    failed = 0
    for row in rows:
        if STOP.is_set():
            break
        try:
            handle(row)
        except httpx.TransportError:
            raise  # the archive is gone; the others would fail as well
        except Exception as e:
            failed += 1
            log(f"Dokument {row['id']}: {describe(e)}")
    return failed


def _no_state() -> str:
    # An emptied field stays at the document without a value, so both cases count.
    return json.dumps(["OR", [[model.STATUS, "exists", False], [model.STATUS, "isnull", True]]])


def _is_table(row: dict) -> bool:
    return (row["original_file_name"] or "").lower().endswith(model.SPREADSHEETS)


def _set_tags(paperless: Paperless, row: dict, add: int | None = None, remove: int | None = None) -> None:
    wanted = ({*row["tags"]} | {add}) - {remove, None}
    paperless.patch(f"documents/{row['id']}/", {"tags": sorted(wanted)})


def _judge_one(
    paperless: Paperless,
    row: dict,
    types: dict[int, str],
    properties: model.Properties,
    given_up: bool,
    state: dict[str, Any],
) -> str | None:
    document = paperless.get(f"documents/{row['id']}/")
    values = paperless.values(document)
    if values[model.STATUS]:
        return None  # a person was faster
    document["document_type"] = types.get(document["document_type"])
    verdict = checks.judge(document, values, properties, date.today())
    reasons, place = list(verdict.reasons), verdict.property

    if _untouched(document, values):
        # Never tagged, untagged by hand, or the reader found nothing at all.
        if not given_up and datetime.now().astimezone() - datetime.fromisoformat(row["added"]) < JUST_ADDED:
            return None
        reasons = [NO_TEXT if len((document["content"] or "").strip()) < MIN_TEXT else NOT_READ]
    else:
        state["gelesen_bis"] = max(state["gelesen_bis"], document["id"])
    if document["document_type"] in model.INVOICE_TYPES and (twin := find_twin(paperless, document, values, types)):
        reasons.append(f"Sieht aus wie Dokument {twin}: gleiche Rechnungsnummer und gleicher Betrag.")
    if place and place not in paperless.options(model.OBJEKT):
        reasons.append("Die Immobilie ist im Archiv noch nicht bekannt. Bitte start.cmd ausführen.")
        place = None

    status = model.PRUEFEN if reasons else verdict.status
    changes: dict[str, Any] = {model.STATUS: status}
    if values[model.JAHR] is None and verdict.year:
        changes[model.JAHR] = verdict.year
    if values[model.OBJEKT] is None and place:
        changes[model.OBJEKT] = place
    if reasons:  # first, so that no document is on the list without a reason
        add_note(paperless, document, NOTE + " ".join(reasons))
    return status if paperless.set_values(document["id"], changes, expected={model.STATUS: None}) else None


def _untouched(document: dict, values: dict) -> bool:
    return document["document_type"] is None and all(
        values[name] is None for name in (model.KATEGORIE, model.BRUTTO, model.NUMMER)
    )


def add_note(paperless: Paperless, document: dict, text: str) -> None:
    """Once, even if the same work is repeated after an interruption."""
    if all(note["note"] != text for note in document["notes"]):
        paperless.post(f"documents/{document['id']}/notes/", {"note": text})


def find_twin(paperless: Paperless, document: dict, values: dict, types: dict[int, str]) -> int | None:
    """Another invoice with the same number and amount, so that nothing is counted twice.

    The same sender is often read in two spellings, so the same date is enough as well. The later document is the one
    to look at, unless the other one already counts.
    """
    number, gross = _plain(values[model.NUMMER]), values[model.BRUTTO]
    if not number or gross is None:
        return None
    query = json.dumps([model.BRUTTO, "in", [str(gross), str(-gross)]])
    rows = paperless.all(
        "documents/",
        custom_field_query=query,
        fields="id,correspondent,created,document_type,custom_fields",
        ordering="id",
    )
    for other in rows:
        if other["id"] == document["id"] or types.get(other["document_type"]) not in model.INVOICE_TYPES:
            continue
        if other["correspondent"] != document["correspondent"] and other["created"] != document["created"]:
            continue
        theirs = paperless.values(other)
        earlier = other["id"] < document["id"]
        if _plain(theirs[model.NUMMER]) == number and (earlier or theirs[model.STATUS] in model.COUNTED):
            return other["id"]
    return None


def _plain(number: str | None) -> str:
    return re.sub(r"[\W_]", "", number or "").casefold()


# documents the reader does not finish ----------------------------------------


def _waiting(paperless: Paperless, read: int, excel: int, state: dict[str, Any], interval: int) -> tuple[set[int], int]:
    """Tidy up the documents that still have the tag of the reader.

    Returns the ids the reader has failed on, and the number of documents that could not be handled.
    """
    rows = list(
        paperless.all(
            "documents/", tags__id__all=read, fields="id,tags,original_file_name,custom_fields", ordering="id"
        )
    )
    queue: list[dict] = []

    def sort_out(row: dict) -> None:
        if excel in row["tags"] or _is_table(row):
            _set_tags(paperless, row, add=excel, remove=read)
        elif paperless.values(row)[model.STATUS]:
            # A person has finished it. The reader would still overwrite their values.
            _set_tags(paperless, row, remove=read)
        else:
            queue.append(row)

    now = datetime.now().astimezone()
    # While the PC was off, the reader could not work either.
    last = datetime.fromisoformat(state["zeit"]) if state["zeit"] else now
    passed = min((now - last).total_seconds(), 2 * interval)
    patience: dict[str, float] = {}
    given_up: set[int] = set()

    def lose_patience(row: dict) -> None:
        key, limit = str(row["id"]), OVERTAKEN if row["id"] < state["gelesen_bis"] else FIRST_IN_LINE
        waited = state["geduld"][key] + passed if key in state["geduld"] else 0
        text = paperless.get(f"documents/{row['id']}/", fields="content")["content"] or ""
        if waited < limit and len(text.strip()) >= MIN_TEXT:
            patience[key] = waited
            return
        # Without the tag the reader cannot come back later and overwrite what the person has typed in.
        _set_tags(paperless, row, remove=read)
        given_up.add(row["id"])

    failed = _each(rows, sort_out)
    overtaken = [row for row in queue if row["id"] < state["gelesen_bis"]]
    # Behind the first in line there is just a queue. After a large import it may take days.
    failed += _each(overtaken + queue[len(overtaken) :][:1], lose_patience)
    state |= {"geduld": patience, "wartend": len(queue) - len(given_up), "zeit": now.isoformat(timespec="seconds")}
    return given_up, failed


def judge_again(paperless: Paperless) -> int:
    """Clear the state of documents the worker put on the list. What a person has decided stays."""
    read = paperless.by_name("tags/")[model.TAG_READ]["id"]
    still_open = {model.STATUS: paperless.options(model.STATUS)[model.PRUEFEN]}
    cleared = 0
    for row in records.open_rows(paperless):
        if not any(note["note"].startswith(NOTE) for note in row["notes"]):
            continue
        if not paperless.set_values(row["id"], {model.STATUS: None}, expected=still_open):
            continue  # decided since the list was read
        cleared += 1
        if _untouched(row, paperless.values(row)):
            _set_tags(paperless, row, add=read)  # nothing to judge yet: the reader gets another try
    return cleared
