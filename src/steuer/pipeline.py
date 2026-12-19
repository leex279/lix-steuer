"""Where every new document is on its way: Eingang, Archiv, KI liest, Prüfung, Fertig.

Nothing is stored. `look` asks the drop folder, the archive and the reader, and `stations` decides from that alone. One
document can be seen as a file, as a task and as a document at the same moment, and is still one item.
"""

from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from . import desk, doctor, importer, model, records, wizard, worker
from .paperless import Paperless, PaperlessError
from .reader import Reader, State
from .settings import Settings

EINGANG, ARCHIV, KI, PRUEFUNG, FERTIG = STATIONS = ("eingang", "archiv", "ki", "pruefung", "fertig")
WAIT, WORK, STUCK, DONE = "wait", "work", "stuck", "done"
# What the person can do about it. The page knows the button that belongs to each.
RESTART, OPEN_FOLDER, OPEN_DOCUMENT, CLOSE = "neustart", "eingang", "beleg", "schliessen"

LONG = timedelta(minutes=2)  # from then on the text says how long it has been working
NO_PROGRESS = timedelta(minutes=10)
STILL_COPIED = timedelta(minutes=1)  # an empty file may just have begun
TAKEN_BY_THEN = timedelta(seconds=30)  # normally: a look every two seconds, then ten without a change
OVERLOOKED = timedelta(minutes=1)  # the archive misses a file now and then and looks for those every five minutes
FRESH = timedelta(minutes=10)  # how long a finished document is shown
DAY = timedelta(days=1)
MOST, MOST_DONE, MOST_LISTED = 60, 5, 8  # items in one answer, newest finished ones, of one station on the page
MANY = 100  # documents waiting for the reader that are looked at, their number is complete all the same
ALL = 1000
SLACK = timedelta(seconds=5)  # between the questions of one look, and between the clocks of Windows and Docker

NO_ARCHIVE = "Das Archiv antwortet nicht."
BROKEN = "Das Archiv kann diese Datei nicht lesen. Ist sie beschädigt?"
# Paperless leaves these alone, see PAPERLESS_CONSUMER_IGNORE_PATTERNS in compose.yaml. They become a file soon.
UNFINISHED = (".tmp", ".part", ".crdownload")


@dataclass(frozen=True)
class File:
    name: str
    size: int
    since: datetime
    path: Path = Path()


@dataclass(frozen=True)
class Task:
    """What the archive does with one file. Its messages are not read, they contain names and text."""

    name: str
    status: str
    created: datetime
    started: datetime | None = None
    done: datetime | None = None
    from_folder: bool = False
    document: int | None = None  # the new one
    duplicate: bool = False
    in_trash: bool = False
    id: str = ""  # of the task, for a failure that a person closes


@dataclass(frozen=True)
class Document:
    id: int
    name: str  # of the file
    changed: datetime
    sender: str = ""
    tagged: bool = False  # the reader still has to do it
    table: bool = False
    record: records.Record | None = None  # only with a state


@dataclass(frozen=True)
class Item:
    key: str
    name: str
    station: str
    state: str
    text: str
    action: str | None = None
    amount: str | None = None
    goes: dict[str, Any] = field(default_factory=dict)
    document: int | None = None
    when: datetime | None = None  # only for the order of the finished ones, does not leave this module


def refused(name: str) -> str | None:
    """Why the archive does not take this kind of file, for a file in the drop folder and for one on the page."""
    suffix = Path(name).suffix.lower()
    if suffix == ".zip":
        return "Bitte erst entpacken und die Dateien einzeln ablegen."
    if suffix in importer.MAILS:
        return "Bitte die E-Mail öffnen und den Anhang hier ablegen."
    return None if suffix in importer.KINDS else "Diese Art von Datei nimmt das Archiv nicht an."


# what there is -----------------------------------------------------------------


def look(paperless: Paperless, reader: Reader, settings: Settings, woken: set[Path]) -> dict[str, Any]:
    """`woken`: the files that `_wake` has touched, kept by the caller from one look to the next."""
    now = datetime.now().astimezone()
    files = list(_files(settings.dir("INBOX_DIR")))
    try:
        # Tasks last: a document that arrives meanwhile is then known as the result of its task.
        documents, waiting = _documents(paperless, settings, now)
        tasks = _tasks(paperless, now)
    except (httpx.TransportError, PaperlessError) as e:
        if isinstance(e, PaperlessError) and e.status < 500:
            raise
        items = [
            item if item.action == OPEN_FOLDER else replace(item, state=STUCK, text=NO_ARCHIVE, action=RESTART)
            for item in _items(files, [], [], None, now)
        ]
        return _answer(items, 0) | {"archive": False}
    _wake(files, tasks, now, woken)
    state = reader.status() if any(d.tagged for d in documents) else None
    return stations(files, tasks, documents, waiting, state, now) | {"archive": True}


def mark(paperless: Paperless, settings: Settings) -> tuple | None:
    """Different as soon as something is on its way. Two short questions instead of eight for the hours when nothing
    happens. None: nobody knows."""
    try:
        documents = paperless.get("documents/", ordering="-modified", page_size=1, fields="id,modified")
        tasks = paperless.get("tasks/", task_type="consume_file", ordering="-date_created", page_size=1)
    except (httpx.TransportError, PaperlessError):
        return None
    newest = [(task["task_id"], task["status"]) for task in tasks["results"]]
    return documents["count"], documents["results"], newest, [f.name for f in _files(settings.dir("INBOX_DIR"))]


def _wake(files: list[File], tasks: list[Task], now: datetime, woken: set[Path]) -> None:
    """Bring a file back that the archive has overlooked, instead of waiting up to five minutes.

    After every change the archive starts its watch anew and misses what comes in that moment (its issue 13011). A new
    date of change is something it sees. Only once for each file, because it waits ten more seconds after every change.
    """
    woken &= {file.path for file in files}
    for file in _pair(files, tasks, now)[1]:
        waits = file.size and not refused(file.name) and TAKEN_BY_THEN < now - file.since < NO_PROGRESS
        if not waits or file.path in woken:
            continue
        woken.add(file.path)
        with suppress(OSError):  # taken meanwhile, or still open in another program
            stat = file.path.stat()
            os.utime(file.path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))


def _files(folder: Path):
    for path in folder.rglob("*"):
        name = path.name.lower()
        if name in wizard.WINDOWS_FILES or name.startswith((importer.LOCK_FILE, ".")) or name.endswith(UNFINISHED):
            continue
        try:
            if path.is_file():
                yield File(path.name, path.stat().st_size, _at(doctor.arrived(path)), path)
        except OSError:
            continue  # the archive has just taken it


def _tasks(paperless: Paperless, now: datetime) -> list[Task]:
    def ask(**params: Any) -> list[dict]:
        return paperless.get("tasks/", task_type="consume_file", **params)["results"]

    rows = ask(status=["pending", "started"], page_size=ALL)
    rows += ask(is_complete="true", ordering="-date_done", page_size=MANY)
    # A task can finish between the two questions.
    tasks = {row["task_id"]: _task(row) for row in rows}
    return [t for t in tasks.values() if t.done is None or now - t.done < DAY]


def _task(row: dict) -> Task:
    result = row["result_data"] or {}
    return Task(
        name=(row["input_data"] or {}).get("filename") or "Beleg",
        status=str(row["status"]).lower(),
        created=_time(row["date_created"]),
        started=_time(row["date_started"]),
        done=_time(row["date_done"]),
        from_folder=row["trigger_source"] == "folder_consume",
        document=result.get("document_id"),
        duplicate="duplicate_of" in result,
        in_trash=bool(result.get("duplicate_in_trash")),
        id=row["task_id"],
    )


def _documents(paperless: Paperless, settings: Settings, now: datetime) -> tuple[list[Document], int]:
    """The documents on their way and those just finished, and how many wait for the reader altogether."""
    tags = paperless.by_name("tags/")
    read, excel = tags[model.TAG_READ]["id"], tags[model.TAG_EXCEL]["id"]

    def ask(size: int, **params: Any) -> dict:
        fields = f"{records.DOCUMENT_FIELDS},modified,tags,original_file_name"
        return paperless.get("documents/", fields=fields, page_size=size, ordering="id", **params)

    # In this order a document that moves on between two questions is seen twice, never missed. The later answer counts.
    fresh = {"modified__gt": (now - FRESH).isoformat(), "added__gt": (now - DAY).isoformat()}
    queue = ask(MANY, tags__id__all=read, custom_field_query=worker.no_state())
    ready = ask(ALL, tags__id__none=f"{read},{excel}", custom_field_query=worker.no_state())
    judged = ask(ALL, custom_field_query=json.dumps([model.STATUS, "isnull", False]), **fresh)
    tables = ask(ALL, tags__id__all=excel, **fresh)
    rows = {row["id"]: row for answer in (queue, ready, judged, tables) for row in answer["results"]}

    people = {str(row["correspondent"]) for row in rows.values() if row["correspondent"]}
    senders = records.names(paperless, "correspondents/", id__in=",".join(sorted(people))) if people else {}
    types = records.names(paperless, "document_types/") if rows else {}

    def document(row: dict) -> Document:
        values = paperless.values(row)
        return Document(
            id=row["id"],
            name=row["original_file_name"] or row["title"],
            changed=_time(row["modified"]),
            sender=senders.get(row["correspondent"], ""),
            tagged=read in row["tags"],
            table=excel in row["tags"] or worker.is_table(row),
            record=records.of(row, values, senders, types, settings) if values[model.STATUS] else None,
        )

    return [document(row) for row in rows.values()], queue["count"]


def _at(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds).astimezone()


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


# where it is -------------------------------------------------------------------


def stations(
    files: list[File],
    tasks: list[Task],
    documents: list[Document],
    waiting: int,
    reader: State | None,
    now: datetime,
) -> dict[str, Any]:
    """`waiting`: how many documents wait for the reader, also those that are not in `documents`."""
    seen = sum(d.tagged and d.record is None for d in documents)
    return _answer(_items(files, tasks, documents, reader, now), max(0, waiting - seen))


def _items(
    files: list[File], tasks: list[Task], documents: list[Document], reader: State | None, now: datetime
) -> list[Item]:
    tasks = sorted(tasks, key=lambda t: t.created)
    numbers: Counter[str] = Counter()
    keys: dict[int, str] = {}  # by place in `tasks`
    for place, task in enumerate(tasks):
        numbers[task.name] += 1
        keys[place] = f"{task.name}#{numbers[task.name]}"
    owners, alone = _pair(files, tasks, now)

    items = []
    by_document = {task.document: keys[place] for place, task in enumerate(tasks) if task.document}
    documents = sorted(documents, key=lambda d: d.id)
    queue = [d for d in documents if d.tagged and not d.table and d.record is None]
    before = {d.id: place for place, d in enumerate(queue)}
    for d in documents:
        if item := _document(d, reader, before.get(d.id, 0), now):
            items.append(replace(item, key=by_document.get(d.id, f"#{d.id}")))
    shown = {d.id for d in documents}
    nothing_started = not any(t.status == "started" for t in tasks)
    for place, task in enumerate(tasks):
        if task.document in shown:
            continue
        if item := _task_item(task, place in owners, nothing_started, now):
            items.append(replace(item, key=keys[place]))
    for file in alone:
        numbers[file.name] += 1
        items.append(replace(_file(file, now), key=f"{file.name}#{numbers[file.name]}"))
    return items


def _pair(files: list[File], tasks: list[Task], now: datetime) -> tuple[set[int], list[File]]:
    """Which tasks have their file still in the folder, and the files without a task.

    The name alone is not enough, scanners call every file "Scan.pdf". The archive deletes a file it has taken or found
    again, so one of that name is new then, and so is a file that is younger than the end of the task.
    """
    owners: set[int] = set()
    alone = []
    open_tasks: dict[str, list[int]] = defaultdict(list)
    for place, task in enumerate(tasks):
        if not task.from_folder:
            continue
        gone = task.done and now - task.done > SLACK and (task.status == "success" or task.duplicate)
        if not gone:
            open_tasks[task.name].append(place)
    for file in sorted(files, key=lambda f: f.since, reverse=True):
        places = open_tasks[file.name]
        found = next((p for p in reversed(places) if tasks[p].done is None or file.since <= tasks[p].done), None)
        if found is None:
            alone.append(file)
        else:
            places.remove(found)
            owners.add(found)
    return owners, sorted(alone, key=lambda f: f.since)


def _file(file: File, now: datetime) -> Item:
    def item(state: str, text: str, action: str | None = None) -> Item:
        return Item("", file.name, EINGANG, state, text, action)

    age = now - file.since
    if why := refused(file.name):
        return item(STUCK, why, OPEN_FOLDER)
    if not file.size and age > STILL_COPIED:
        return item(STUCK, "Die Datei ist leer.", OPEN_FOLDER)
    if age > NO_PROGRESS:
        return item(STUCK, "Das Archiv hat diese Datei noch nicht geholt.", RESTART)
    if age > OVERLOOKED:
        return item(WAIT, "liegt noch im Eingang, das Archiv holt sie in höchstens fünf Minuten")
    return item(WAIT, "liegt im Eingang und wird gleich übernommen")


def _task_item(task: Task, has_file: bool, nothing_started: bool, now: datetime) -> Item | None:
    def item(station: str, state: str, text: str, action: str | None = None) -> Item:
        return Item("", task.name, station, state, text, action, when=task.done)

    if task.status == "started":
        return item(ARCHIV, WORK, f"Text wird erkannt{_since(task.started, now)}")
    if task.status == "pending":
        if nothing_started and now - task.created > NO_PROGRESS:
            return item(ARCHIV, STUCK, "Das Archiv kommt gerade nicht voran.", RESTART)
        return item(ARCHIV, WAIT, "wartet im Archiv")
    if task.status == "success":
        # Finished after the documents were looked up. Otherwise the document has long gone its way.
        waits = task.document and now - task.done < SLACK
        return replace(item(KI, WAIT, "wartet auf die KI"), document=task.document) if waits else None
    if task.status != "failure":
        return None
    if task.duplicate:
        text = "liegt im Papierkorb des Archivs und bleibt dort" if task.in_trash else "war schon im Archiv"
        return item(FERTIG, DONE, text) if now - task.done < FRESH else None
    if has_file:
        return item(ARCHIV, STUCK, BROKEN, OPEN_FOLDER)
    if task.from_folder:
        return None  # the person has taken the file away
    return replace(item(ARCHIV, STUCK, BROKEN, CLOSE), goes={"task": task.id}) if now - task.done < DAY else None


def _document(d: Document, reader: State | None, before: int, now: datetime) -> Item | None:
    name = d.name if d.tagged else d.sender or d.name

    def item(station: str, state: str, text: str, action: str | None = None, **more: Any) -> Item:
        return Item("", name, station, state, text, action, document=d.id, when=d.changed, **more)

    if d.record:
        return _finished(d.record, item) if now - d.changed < FRESH else None
    if d.table:
        return item(FERTIG, DONE, "liegt im Archiv") if now - d.changed < FRESH else None
    if not d.tagged:
        if now - d.changed > NO_PROGRESS:
            return item(PRUEFUNG, STUCK, "Die Prüfung kommt nicht voran.", RESTART)
        return item(PRUEFUNG, WORK, "wird geprüft")
    if reader is None:
        return item(KI, STUCK, "Der Belegleser antwortet nicht.", RESTART)
    if reader.document == d.id:
        return item(KI, WORK, f"wird von der KI gelesen{_since(reader.since, now)}")
    if reader.paused_until:
        again = f"{reader.paused_until.astimezone():%H:%M}"
        return item(KI, STUCK, f"Das Sprachmodell antwortet nicht. Nächster Versuch um {again} Uhr.", RESTART)
    ahead = {0: "", 1: ", ein Beleg ist davor"}.get(before, f", {before} Belege sind davor")
    return item(KI, WAIT, f"wartet auf die KI{ahead}")


def _finished(record: records.Record, item) -> Item:
    if record.status == model.PRUEFEN:
        return item(FERTIG, DONE, "braucht Ihren Blick", OPEN_DOCUMENT, goes={"document": record.id})
    if not record.counted:
        paper = record.document_type not in model.INVOICE_TYPES
        return item(FERTIG, DONE, f"ist abgelegt{', keine Rechnung' if paper else ''}")
    if record.direction == "neutral":
        return item(FERTIG, DONE, "ist geprüft und zählt in keine Summe")
    # The place where `desk.numbers` counts it: outside the rental the property makes no difference.
    place = (record.property or None) if model.categories()[record.category].rental else None
    return item(
        FERTIG,
        DONE,
        f"zählt mit bei {place or record.category}",
        amount=desk.text(records.signed(record)),
        goes={"property": place, "category": record.category, "year": record.year},
    )


def _since(start: datetime | None, now: datetime) -> str:
    return f", seit {int((now - start).total_seconds() // 60)} Minuten" if start and now - start > LONG else ""


# the answer --------------------------------------------------------------------


def _answer(items: list[Item], more: int) -> dict[str, Any]:
    """Complete numbers, one entry per reason, but only so many items that the page stays quick.

    `more` documents wait for the reader without an item of their own. They share the fate of the others there.
    """
    reasons: dict[tuple, list[Item]] = defaultdict(list)
    for item in items:
        if item.state == STUCK:
            reasons[item.station, item.text, item.action].append(item)
    numbers = Counter(item.station for item in items)
    numbers[KI] += more
    stuck = []
    for (station, text, action), found in reasons.items():
        count = len(found) + (more if station == KI else 0)
        entry = {"station": station, "text": text, "action": action, "name": found[0].name, "count": count}
        # What a person has closed, only their browser knows. So it gets every one.
        closable = [[item.goes["task"], item.name] for item in found] if action == CLOSE else None
        stuck.append(entry | ({"items": closable} if closable else {}))

    done = sorted((item for item in items if item.state == DONE), key=lambda item: item.when, reverse=True)
    first = [*done[:MOST_DONE], *(found[0] for found in reasons.values())]
    first += [item for item in items if item.state == WORK]
    first += [item for station in STATIONS for item in [i for i in items if i.station == station][:MOST_LISTED]]
    chosen = {item.key: item for item in (*first, *items)}  # a dict keeps the first place of each key
    return {
        "items": [{k: v for k, v in vars(item).items() if k != "when"} for item in list(chosen.values())[:MOST]],
        "stations": {station: numbers[station] for station in STATIONS},
        "stuck": stuck,
    }
